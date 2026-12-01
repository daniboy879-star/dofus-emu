#!/usr/bin/env python3
"""Ingest a live capture session bundle into a normalized measured dataset.

Input contract (recon/sessions/<session_id>/):
  meta.json
  frames.jsonl        session_header + connection_boundary records, then
                      {"seq","connection_id","dir":"in|out","t_recv","raw","type"}
                      (seq is 0..n-1 per connection; a reconnect restarts at 0)
  decisions.jsonl     measured_logger records; frame_range [a,b]
  map_complementary/<map_id>.json
  fights/<fight_id>.jsonl
  session.local.json  gitignored, full ticket / access_token

Output (default: <session_dir>/measured/):
  manifest.json
  frames.jsonl            scrubbed frame copy (raw kept, ticket/token redacted)
  decisions.jsonl         normalized decisions
  fights/<fight_id>.jsonl copied (scrubbed)
  map_complementary/*.json copied
  dataset.jsonl           flat rows for measured training/verify

Scrubbing: ticket and access_token are redacted in measured/ outputs only.
Ingest asserts the full ticket is absent from measured/frames.jsonl.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parent.parent
TICKET_RE = re.compile(r'("ticket"\s*:\s*")([^"]+)(")')
ACCESS_TOKEN_RE = re.compile(r'("access_token"\s*:\s*")([^"]+)(")')


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    rows = []
    for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError as e:
            raise ValueError(f"{path}:{i}: {e}") from e
    return rows


def write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")


def sha256_text(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def redact_meta(meta: dict[str, Any]) -> dict[str, Any]:
    out = dict(meta)
    if "ticket" in out and "ticket_redacted" not in out:
        t = str(out.pop("ticket"))
        out["ticket_redacted"] = f"{t[:6]}...({len(t)})"
    out.pop("ticket", None)
    out.pop("access_token", None)
    return out


def _scrub_query_tokens(url: str) -> str:
    try:
        parts = urlsplit(url)
    except Exception:
        return url
    if not parts.query:
        return url
    q = []
    changed = False
    for k, v in parse_qsl(parts.query, keep_blank_values=True):
        lk = k.lower()
        if lk in {"ticket", "access_token", "token", "sessionid", "sid"} or "token" in lk:
            q.append((k, f"<redacted:{len(v)}>"))
            changed = True
        else:
            q.append((k, v))
    if not changed:
        return url
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(q), parts.fragment))


def _secret_variants(secret: str) -> list[str]:
    # raw, url-encoded, json-escaped, double-url-encoded common forms
    variants = {secret, quote(secret, safe=""), quote(secret, safe=""), json.dumps(secret)[1:-1]}
    variants.add(quote(quote(secret, safe=""), safe=""))
    # also backslash-escaped slashes common in JSON-in-JSON
    variants.add(secret.replace("/", "\\/"))
    return [v for v in variants if v]


def scrub_text(text: str, ticket: str | None, access_token: str | None = None) -> str:
    if ticket:
        repl = f"<ticket:{ticket[:6]}:{len(ticket)}>" if len(ticket) > 6 else f"<ticket:redacted:{len(ticket)}>"
        for v in _secret_variants(ticket):
            if v in text:
                text = text.replace(v, repl)
        text = TICKET_RE.sub(lambda m: m.group(1) + f"<ticket:{len(m.group(2))}>" + m.group(3), text)
    if access_token:
        repl_at = "<access_token:redacted>"
        for v in _secret_variants(access_token):
            if v in text:
                text = text.replace(v, repl_at)
        text = ACCESS_TOKEN_RE.sub(lambda m: m.group(1) + "<access_token:redacted>" + m.group(3), text)
    def repl_url(m: re.Match[str]) -> str:
        return _scrub_query_tokens(m.group(0))
    text = re.sub(r'https?://[^\s"\'<>]+', repl_url, text)
    return text


def scrub_obj(obj: Any, ticket: str | None, access_token: str | None) -> Any:
    if isinstance(obj, str):
        return scrub_text(obj, ticket, access_token)
    if isinstance(obj, list):
        return [scrub_obj(x, ticket, access_token) for x in obj]
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            lk = k.lower()
            if lk == "ticket" and isinstance(v, str) and ticket and v == ticket:
                out[k] = f"<ticket:{ticket[:6]}:{len(ticket)}>"
            elif lk in {"access_token", "refreshtoken", "refresh_token"} and isinstance(v, str) and v:
                out[k] = "<access_token:redacted>" if (access_token and v == access_token) else f"<redacted:{len(v)}>"
            else:
                out[k] = scrub_obj(v, ticket, access_token)
        return out
    return obj


def assert_scrubbed(path: Path, ticket: str | None, access_token: str | None) -> None:
    txt = path.read_text(encoding="utf-8", errors="replace")
    # Allow the redaction form itself in meta/manifest.
    if path.name in {"meta.json", "manifest.json"}:
        if ticket and len(ticket) > 6:
            txt = txt.replace(f"<ticket:{ticket[:6]}:{len(ticket)}>", "")
        elif ticket:
            txt = txt.replace(f"<ticket:redacted:{len(ticket)}>", "")
    for secret, label in ((ticket, "ticket"), (access_token, "access_token")):
        if not secret:
            continue
        for v in _secret_variants(secret):
            if v and v in txt:
                raise AssertionError(f"full {label} still present in {path} (variant match)")


def resolve_window(frames: list[dict[str, Any]], frame_range: list[int] | None, connection_id: str | None = None) -> dict[str, Any]:
    if not frame_range:
        return {"frame_range": None, "connection_id": connection_id, "frame_count": 0, "missing_seq": [], "types": []}
    a, b = frame_range
    scoped = [f for f in frames if (connection_id is None or f.get("connection_id", "c1") == connection_id)]
    by_seq = {int(f["seq"]): f for f in scoped if "seq" in f}
    slice_rows = [by_seq[s] for s in range(a, b + 1) if s in by_seq]
    return {
        "frame_range": [a, b],
        "connection_id": connection_id or (scoped[0].get("connection_id", "c1") if scoped else "c1"),
        "frame_count": len(slice_rows),
        "missing_seq": [s for s in range(a, b + 1) if s not in by_seq],
        "types": [r.get("type") for r in slice_rows],
    }


def load_secrets(session_dir: Path, meta: dict[str, Any]) -> tuple[str | None, str | None]:
    ticket = None
    access_token = None
    local = session_dir / "session.local.json"
    if local.exists():
        try:
            obj = json.loads(local.read_text(encoding="utf-8"))
            ticket = obj.get("ticket") or ticket
            access_token = obj.get("access_token") or access_token
        except Exception:
            pass
    # meta should not have full ticket, but check defensively
    if isinstance(meta.get("ticket"), str):
        ticket = ticket or meta["ticket"]
    return ticket, access_token


def ingest(session_dir: Path, out_dir: Path) -> dict[str, Any]:
    meta_path = session_dir / "meta.json"
    frames_path = session_dir / "frames.jsonl"
    decisions_path = session_dir / "decisions.jsonl"
    for p in (meta_path, frames_path, decisions_path):
        if not p.exists():
            raise FileNotFoundError(f"missing required file: {p}")

    raw_meta = json.loads(meta_path.read_text(encoding="utf-8"))
    ticket, access_token = load_secrets(session_dir, raw_meta)
    meta = redact_meta(raw_meta)
    frames = load_jsonl(frames_path)
    decisions = load_jsonl(decisions_path)

    # frames.jsonl is header + boundaries + frames, and seq restarts per connection.
    by_conn: dict[str, list[dict[str, Any]]] = {}
    header = None
    for r in frames:
        kind = r.get("kind")
        if kind == "session_header":
            header = r
        elif kind == "connection_boundary":
            continue
        else:
            by_conn.setdefault(r.get("connection_id", "c1"), []).append(r)
    if not by_conn:
        raise ValueError("frames.jsonl has no frame records")
    for cid, rows_ in by_conn.items():
        seqs = [f.get("seq") for f in rows_]
        if seqs != list(range(len(rows_))):
            raise ValueError(f"{cid}: frames seq not contiguous 0..{len(rows_) - 1}: "
                             f"first10={seqs[:10]}")
    if header is not None and not header.get("t0_wall"):
        raise ValueError("session_header has no t0_wall")

    # Assert presence first: if we know a secret, it must appear somewhere in source.
    source_blob = "\n".join([
        frames_path.read_text(encoding="utf-8", errors="replace"),
        decisions_path.read_text(encoding="utf-8", errors="replace"),
        meta_path.read_text(encoding="utf-8", errors="replace"),
    ])
    for extra_dir in ("fights", "map_complementary"):
        pdir = session_dir / extra_dir
        if pdir.exists():
            for p in pdir.rglob("*"):
                if p.is_file():
                    source_blob += "\n" + p.read_text(encoding="utf-8", errors="replace")
    local = session_dir / "session.local.json"
    if local.exists():
        source_blob += "\n" + local.read_text(encoding="utf-8", errors="replace")
    for secret, label in ((ticket, "ticket"), (access_token, "access_token")):
        if secret and not any(v in source_blob for v in _secret_variants(secret)):
            raise AssertionError(f"known {label} not found in source bundle; refusing to pass scrub silently")

    tmp_dir = out_dir.with_name(out_dir.name + ".tmp")
    if tmp_dir.exists():
        for root, dirs, files in os.walk(tmp_dir):
            for d in dirs:
                try: os.chmod(os.path.join(root, d), 0o755)
                except OSError: pass
            for f in files:
                try: os.chmod(os.path.join(root, f), 0o644)
                except OSError: pass
        shutil.rmtree(tmp_dir)
    (tmp_dir / "fights").mkdir(parents=True, exist_ok=True)
    (tmp_dir / "map_complementary").mkdir(parents=True, exist_ok=True)

    scrubbed_frames = [scrub_obj(f, ticket, access_token) for f in frames]
    scrubbed_decisions = [scrub_obj(d, ticket, access_token) for d in decisions]
    write_jsonl(tmp_dir / "frames.jsonl", scrubbed_frames)
    write_jsonl(tmp_dir / "decisions.jsonl", scrubbed_decisions)
    assert_scrubbed(tmp_dir / "frames.jsonl", ticket, access_token)
    assert_scrubbed(tmp_dir / "decisions.jsonl", ticket, access_token)

    dataset_rows = []
    for d in scrubbed_decisions:
        frng = d.get("frame_range")
        conn_id = d.get("connection_id") or d.get("window", {}).get("connection_id")
        win = resolve_window(scrubbed_frames, frng if isinstance(frng, list) else None, connection_id=conn_id)
        if win.get("missing_seq"):
            raise ValueError(f"decision {d.get('decision_id')} has missing_seq in window: {win['missing_seq'][:10]}")
        verdict = d.get("verdict") if isinstance(d.get("verdict"), dict) else {}
        # normalize verdict to required nested shape
        verdict_out = {
            "label": verdict.get("label", d.get("label")),
            "delta": verdict.get("delta", d.get("delta", {})),
            "failure_class": verdict.get("failure_class", d.get("failure_class")),
            "verifier": verdict.get("verifier", d.get("verifier")),
            "verifier_build": verdict.get("verifier_build", d.get("verifier_build")),
        }
        decision_out = {
            "decision_id": d.get("decision_id"),
            "t_dispatch": d.get("t_dispatch"),
            "tool": d.get("tool"),
            "args": d.get("args", {}),
            "executed": d.get("executed"),
            "source": d.get("source"),
        }
        obs = d.get("obs") if isinstance(d.get("obs"), dict) else None
        candidates = d.get("candidates") if isinstance(d.get("candidates"), list) else []
        dataset_rows.append({
            "schema": "measured-decision-v1",
            "session_id": session_dir.name,
            "meta": {
                "build": meta.get("build"),
                "assetsVersion": meta.get("assetsVersion"),
                "staticDataVersion": meta.get("staticDataVersion"),
                "clientBuildVersion": meta.get("clientBuildVersion"),
                "proxy_host": meta.get("proxy_host"),
                "connect_mode": meta.get("connect_mode"),
            },
            "decision": decision_out,
            "obs": obs,
            "candidates": candidates,
            "verdict": verdict_out,
            "window": win,
        })
    write_jsonl(tmp_dir / "dataset.jsonl", dataset_rows)
    assert_scrubbed(tmp_dir / "dataset.jsonl", ticket, access_token)

    fight_files = []
    fights_dir = session_dir / "fights"
    if fights_dir.exists():
        for p in sorted(fights_dir.glob("*.jsonl")):
            rows = [scrub_obj(r, ticket, access_token) for r in load_jsonl(p)]
            dst = tmp_dir / "fights" / p.name
            write_jsonl(dst, rows)
            assert_scrubbed(dst, ticket, access_token)
            fight_files.append({"name": p.name, "sha256": sha256_text(dst), "rows": len(rows)})

    map_files = []
    map_dir = session_dir / "map_complementary"
    if map_dir.exists():
        for p in sorted(map_dir.glob("*.json")):
            obj = scrub_obj(json.loads(p.read_text(encoding="utf-8")), ticket, access_token)
            dst = tmp_dir / "map_complementary" / p.name
            dst.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            assert_scrubbed(dst, ticket, access_token)
            map_files.append({"name": p.name, "sha256": sha256_text(dst), "bytes": dst.stat().st_size, "top_level_keys": list(obj.keys())[:20] if isinstance(obj, dict) else None})

    # The farm-control outcome is a measurement, not a bundle-only artifact: carry it
    # into measured/ so verify_corpus can require it instead of trusting that a run
    # that found nothing looked the same as a run that never checked.
    farm_check = None
    farm_src = session_dir / "farm_control_check.json"
    if farm_src.exists():
        farm_check = json.loads(farm_src.read_text(encoding="utf-8"))
        (tmp_dir / "farm_control_check.json").write_text(
            json.dumps(farm_check, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    ticket_form = (f"<ticket:{ticket[:6]}:{len(ticket)}>" if ticket and len(ticket) > 6 else (f"<ticket:redacted:{len(ticket)}>" if ticket else None))
    manifest = {
        "schema": "measured-session-ingest-v1",
        "session_id": session_dir.name,
        "source_dir": str(session_dir),
        "meta": meta,
        "counts": {
            "frames": len(scrubbed_frames),
            "decisions": len(scrubbed_decisions),
            "fights": len(fight_files),
            "map_complementary": len(map_files),
        },
        "files": {
            "frames": "frames.jsonl",
            "decisions": "decisions.jsonl",
            "dataset": "dataset.jsonl",
            "fights": fight_files,
            "map_complementary": map_files,
        },
        "farm_control": farm_check,
        "redaction": {
            "ticket_redacted": meta.get("ticket_redacted"),
            "redaction_form": ticket_form,
            "session_local_present": (session_dir / "session.local.json").exists(),
            "full_ticket_copied": False,
            "scrubbed": True,
        },
    }
    # measured meta.json (redacted) for provenance
    meta_out = dict(meta)
    meta_out["redaction_form"] = ticket_form
    meta_out["clock_source"] = meta_out.get("clock_source")
    meta_out["t0_wall"] = meta_out.get("t0_wall")
    (tmp_dir / "meta.json").write_text(json.dumps(meta_out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    (tmp_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    # chmod 0444 measured copy after all scrub asserts pass
    for root, dirs, files in os.walk(tmp_dir):
        for d in dirs:
            try:
                os.chmod(os.path.join(root, d), 0o555)
            except OSError:
                pass
        for f in files:
            try:
                os.chmod(os.path.join(root, f), 0o444)
            except OSError:
                pass
    # atomic swap
    if out_dir.exists():
        for root, dirs, files in os.walk(out_dir):
            for d in dirs:
                try: os.chmod(os.path.join(root, d), 0o755)
                except OSError: pass
            for f in files:
                try: os.chmod(os.path.join(root, f), 0o644)
                except OSError: pass
        shutil.rmtree(out_dir)
    tmp_dir.replace(out_dir)
    for root, dirs, files in os.walk(out_dir):
        for d in dirs:
            try:
                os.chmod(os.path.join(root, d), 0o555)
            except OSError:
                pass
        for f in files:
            try:
                os.chmod(os.path.join(root, f), 0o444)
            except OSError:
                pass
    return manifest


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("session_dir", type=Path, help="recon/sessions/<session_id>")
    ap.add_argument("--out", type=Path, default=None, help="output dir (default: <session_dir>/measured)")
    args = ap.parse_args()
    session_dir = args.session_dir.resolve()
    out_dir = (args.out or (session_dir / "measured")).resolve()
    if not session_dir.is_dir():
        print(f"FAIL: not a directory: {session_dir}", file=sys.stderr)
        return 1
    try:
        manifest = ingest(session_dir, out_dir)
    except Exception as e:
        print(f"FAIL: {e}", file=sys.stderr)
        return 1
    c = manifest["counts"]
    print(f"OK: {manifest['session_id']} -> {out_dir} frames={c['frames']} decisions={c['decisions']} fights={c['fights']} maps={c['map_complementary']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
