#!/usr/bin/env python3
"""Ingest a live capture session bundle into a normalized measured dataset.

Input contract (recon/sessions/<session_id>/):
  meta.json
  frames.jsonl        {"seq","dir":"in|out","t_recv","raw","type"}
  decisions.jsonl     measured_logger records; frame_range [a,b]
  map_complementary/<map_id>.json
  fights/<fight_id>.jsonl
  session.local.json  gitignored, full ticket

Output (default: <session_dir>/measured/):
  manifest.json           session metadata + file inventory + redaction status
  frames.jsonl            normalized frame copy (raw untouched)
  decisions.jsonl         normalized decisions (frame_range validated)
  decision_windows.jsonl  one row per decision with resolved frame slice metadata
  fights/<fight_id>.jsonl copied/normalized fight bundles
  map_complementary/*.json copied
  dataset.jsonl           flat rows for build_measured_dataset.py ingestion

Redaction: ticket_redacted kept, full ticket never written outside session.local.json.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path
from typing import Any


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
    # Never leak full ticket in measured outputs.
    if "ticket" in out and "ticket_redacted" not in out:
        t = str(out.pop("ticket"))
        out["ticket_redacted"] = f"{t[:6]}...({len(t)})"
    out.pop("ticket", None)
    return out


def resolve_window(frames: list[dict[str, Any]], frame_range: list[int] | None) -> dict[str, Any]:
    if not frame_range:
        return {"frame_range": None, "frame_count": 0, "types": [], "seq_start": None, "seq_end": None}
    a, b = frame_range
    # frames are 1-indexed by seq in contract; build index
    by_seq = {int(f["seq"]): f for f in frames if "seq" in f}
    slice_rows = [by_seq[s] for s in range(a, b + 1) if s in by_seq]
    return {
        "frame_range": [a, b],
        "frame_count": len(slice_rows),
        "missing_seq": [s for s in range(a, b + 1) if s not in by_seq],
        "types": [r.get("type") for r in slice_rows],
        "dirs": [r.get("dir") for r in slice_rows],
        "t_recv_start": slice_rows[0].get("t_recv") if slice_rows else None,
        "t_recv_end": slice_rows[-1].get("t_recv") if slice_rows else None,
        "seq_start": a,
        "seq_end": b,
    }


def ingest(session_dir: Path, out_dir: Path) -> dict[str, Any]:
    meta_path = session_dir / "meta.json"
    frames_path = session_dir / "frames.jsonl"
    decisions_path = session_dir / "decisions.jsonl"
    for p in (meta_path, frames_path, decisions_path):
        if not p.exists():
            raise FileNotFoundError(f"missing required file: {p}")

    meta = redact_meta(json.loads(meta_path.read_text(encoding="utf-8")))
    frames = load_jsonl(frames_path)
    decisions = load_jsonl(decisions_path)

    # basic contract checks (non-exhaustive; check_session_bundle.py is authoritative)
    seqs = [f.get("seq") for f in frames]
    if seqs != list(range(1, len(frames) + 1)):
        raise ValueError(f"frames seq not monotonic 1..n: first10={seqs[:10]}")
    for d in decisions:
        fr = d.get("frame_range")
        if fr is not None:
            if not (isinstance(fr, list) and len(fr) == 2 and fr[0] <= fr[1]):
                raise ValueError(f"invalid frame_range: {fr!r}")
            if d.get("tool") == "quest.advance" and not fr and d.get("socket_live") is not False:
                raise ValueError(f"unattributed quest.advance: {d.get('decision_id')}")

    if out_dir.exists():
        shutil.rmtree(out_dir)
    (out_dir / "fights").mkdir(parents=True, exist_ok=True)
    (out_dir / "map_complementary").mkdir(parents=True, exist_ok=True)

    write_jsonl(out_dir / "frames.jsonl", frames)
    write_jsonl(out_dir / "decisions.jsonl", decisions)

    windows = []
    dataset_rows = []
    for d in decisions:
        win = resolve_window(frames, d.get("frame_range"))
        win_row = {"decision_id": d.get("decision_id"), **win}
        windows.append(win_row)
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
            "decision": d,
            "window": win,
        })
    write_jsonl(out_dir / "decision_windows.jsonl", windows)
    write_jsonl(out_dir / "dataset.jsonl", dataset_rows)

    fight_files = []
    fights_dir = session_dir / "fights"
    if fights_dir.exists():
        for p in sorted(fights_dir.glob("*.jsonl")):
            dst = out_dir / "fights" / p.name
            shutil.copy2(p, dst)
            fight_files.append({"name": p.name, "sha256": sha256_text(p), "rows": len(load_jsonl(p))})

    map_files = []
    map_dir = session_dir / "map_complementary"
    if map_dir.exists():
        for p in sorted(map_dir.glob("*.json")):
            dst = out_dir / "map_complementary" / p.name
            shutil.copy2(p, dst)
            obj = json.loads(p.read_text(encoding="utf-8"))
            map_files.append({"name": p.name, "sha256": sha256_text(p), "bytes": p.stat().st_size, "top_level_keys": list(obj.keys())[:20] if isinstance(obj, dict) else None})

    manifest = {
        "schema": "measured-session-ingest-v1",
        "session_id": session_dir.name,
        "source_dir": str(session_dir),
        "meta": meta,
        "counts": {
            "frames": len(frames),
            "decisions": len(decisions),
            "fights": len(fight_files),
            "map_complementary": len(map_files),
        },
        "files": {
            "frames": "frames.jsonl",
            "decisions": "decisions.jsonl",
            "decision_windows": "decision_windows.jsonl",
            "dataset": "dataset.jsonl",
            "fights": fight_files,
            "map_complementary": map_files,
        },
        "redaction": {
            "ticket_redacted": meta.get("ticket_redacted"),
            "session_local_present": (session_dir / "session.local.json").exists(),
            "full_ticket_copied": False,
        },
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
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
