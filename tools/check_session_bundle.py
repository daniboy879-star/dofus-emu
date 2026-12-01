#!/usr/bin/env python3
"""Pre-flight checks for a live capture session bundle.

Contract: recon/sessions/<session_id>/ with meta.json, frames.jsonl,
decisions.jsonl, map_complementary/<map_id>.json, fights/<fight_id>.jsonl,
session.local.json (gitignored, holds full ticket).

Exits 0 on pass, 1 on any failure. Prints each failure.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent


def load_allowed_tools() -> set[str] | None:
    """Load tool names from agent.features.TOOLS; None if unavailable."""
    try:
        sys.path.insert(0, str(ROOT / "dofus-network"))
        from agent.features import TOOLS  # type: ignore
        return set(TOOLS)
    except Exception:
        return None


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    rows = []
    for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError as e:
            raise AssertionError(f"{path}:{i}: invalid json: {e}") from e
    return rows


def check_bundle(d: Path) -> list[str]:
    errors: list[str] = []
    warnings: list[str] = []
    required = ["meta.json", "frames.jsonl", "decisions.jsonl"]
    for name in required:
        if not (d / name).exists():
            errors.append(f"missing required file: {name}")
    if errors:
        return errors

    try:
        m = json.loads((d / "meta.json").read_text(encoding="utf-8"))
    except Exception as e:
        return [f"meta.json: invalid json: {e}"]

    for k in ("build", "clientBuildVersion"):
        if not m.get(k):
            errors.append(f"meta.json: missing build stamp: {k}")
    end_reason = m.get("end_reason")
    if not end_reason:
        errors.append("meta.json: no end_reason")
    else:
        allowed = {"client_close", "server_close", "ping_timeout", "error"}
        if end_reason not in allowed:
            errors.append(f"meta.json: end_reason {end_reason!r} not in {sorted(allowed)}")
    if m.get("connect_mode") not in (None, "browser_replay", "wss_direct"):
        errors.append(f"meta.json: connect_mode {m.get('connect_mode')!r} invalid (expected browser_replay|wss_direct)")
    ticket = m.get("ticket_redacted")
    if ticket and isinstance(ticket, str) and len(ticket) > 20:
        errors.append("meta.json: ticket_redacted looks unredacted (too long)")

    try:
        fr = load_jsonl(d / "frames.jsonl")
    except AssertionError as e:
        errors.append(str(e))
        fr = []
    if not fr:
        errors.append("frames.jsonl: empty")
    else:
        seqs = [f.get("seq") for f in fr]
        expected = list(range(1, len(fr) + 1))
        if seqs != expected:
            errors.append(f"frames.jsonl: seq gap/non-monotonic: got {seqs[:10]}... expected {expected[:10]}...")
        for i, f in enumerate(fr):
            for k in ("seq", "dir", "t_recv", "raw", "type"):
                if k not in f:
                    errors.append(f"frames.jsonl[{i}]: missing {k}")
            if f.get("dir") not in ("in", "out"):
                errors.append(f"frames.jsonl[{i}]: dir {f.get('dir')!r} not in {{in,out}}")
        if not any(f.get("type") == "MapComplementaryInformationsDataMessage" for f in fr):
            errors.append("frames.jsonl: no MapComplementaryInformationsDataMessage")

    try:
        dec = load_jsonl(d / "decisions.jsonl")
    except AssertionError as e:
        errors.append(str(e))
        dec = []

    spans = []
    for i, x in enumerate(dec):
        frng = x.get("frame_range")
        if frng is None:
            continue
        if (not isinstance(frng, list) or len(frng) != 2
                or not all(isinstance(n, int) for n in frng)
                or frng[0] > frng[1]):
            errors.append(f"decisions.jsonl[{i}]: invalid frame_range {frng!r}")
            continue
        spans.append((frng[0], frng[1], i))
    spans.sort()
    for a, b in zip(spans, spans[1:]):
        if a[1] >= b[0]:
            errors.append(f"decisions.jsonl: overlapping windows {a[:2]} (row {a[2]}) and {b[:2]} (row {b[2]})")

    allowed_tools = load_allowed_tools()
    for i, x in enumerate(dec):
        tool = x.get("tool")
        if allowed_tools is not None and tool and tool not in allowed_tools:
            errors.append(f"decisions.jsonl[{i}]: unknown tool {tool!r} not in agent.features.TOOLS")
        if tool == "quest.advance":
            has_range = x.get("frame_range") is not None
            socket_dead = x.get("socket_live") is False
            if not has_range and not socket_dead:
                did = x.get("decision_id", f"row{i}")
                errors.append(f"unattributed quest.advance {did}")

    # Partial capture: if not clean close, no decision may have open frame_range reaching last seq.
    if fr and end_reason and end_reason != "client_close":
        last_seq = max((int(f.get("seq", 0)) for f in fr), default=0)
        for i, x in enumerate(dec):
            frng = x.get("frame_range")
            if isinstance(frng, list) and len(frng) == 2 and int(frng[1]) >= last_seq:
                errors.append(f"decisions.jsonl[{i}]: partial capture (end_reason={end_reason}) but frame_range reaches last seq {last_seq}")

    # Farm control: WARN if no known candidate (map_id,cell_id) appears in complementary messages.
    candidates_path = ROOT / "recon" / "farm_control_candidates.json"
    if candidates_path.exists():
        try:
            cand_doc = json.loads(candidates_path.read_text(encoding="utf-8"))
            cand_pairs = {}
            for c in cand_doc.get("candidates", []):
                mid = c.get("map_id")
                for cid in c.get("sample_cell_ids", []):
                    cand_pairs[(str(mid), int(cid))] = c
            hit_candidate = None
            seen_pair = False
            if cand_pairs:
                for f in fr:
                    if f.get("type") != "MapComplementaryInformationsDataMessage":
                        continue
                    raw = f.get("raw", "")
                    try:
                        obj = json.loads(raw) if isinstance(raw, str) else raw
                    except Exception:
                        obj = None
                    if isinstance(obj, dict):
                        mid = obj.get("mapId") or obj.get("map_id") or (obj.get("data") or {}).get("mapId")
                        cells = obj.get("cells") or obj.get("interactives") or []
                        if mid is not None:
                            for cell in cells if isinstance(cells, list) else []:
                                if not isinstance(cell, dict):
                                    continue
                                cid = cell.get("cellId") or cell.get("id")
                                if cid is not None and (str(mid), int(cid)) in cand_pairs:
                                    seen_pair = True
                                    hit_candidate = {
                                        "map_id": mid, "cell_id": int(cid),
                                        "candidate": cand_pairs[(str(mid), int(cid))],
                                        "frame_seq": f.get("seq"),
                                    }
                                    break
                    if seen_pair:
                        break
            outcome = {
                "checked": True,
                "hit": seen_pair,
                "hit_candidate": hit_candidate,
                "candidates_file": str(candidates_path),
                "note": "miss is a result; record explicitly" if not seen_pair else "hit",
            }
            try:
                (d / "farm_control_check.json").write_text(json.dumps(outcome, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            except Exception as e:
                warnings.append(f"WARN: could not write farm_control_check.json: {e}")
            if not seen_pair:
                warnings.append("WARN: no recon/farm_control_candidates.json (map_id,cell_id) seen in MapComplementaryInformationsDataMessage frames (miss is a result; recorded in farm_control_check.json)")
        except Exception as e:
            warnings.append(f"WARN: could not evaluate farm control candidates: {e}")

    map_dir = d / "map_complementary"
    if map_dir.exists():
        for p in map_dir.glob("*.json"):
            try:
                json.loads(p.read_text(encoding="utf-8"))
            except Exception as e:
                errors.append(f"{p.name}: invalid json: {e}")
    fights_dir = d / "fights"
    if fights_dir.exists():
        for p in fights_dir.glob("*.jsonl"):
            try:
                load_jsonl(p)
            except AssertionError as e:
                errors.append(str(e))

    local = d / "session.local.json"
    if local.exists():
        try:
            json.loads(local.read_text(encoding="utf-8"))
        except Exception as e:
            errors.append(f"session.local.json: invalid json: {e}")

    # Print warnings but don't fail on them.
    for w in warnings:
        print(w)
    return errors


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("session_dir", type=Path, help="recon/sessions/<session_id>")
    args = ap.parse_args()
    d = args.session_dir
    if not d.exists():
        print(f"FAIL: {d} does not exist", file=sys.stderr)
        return 1
    if not d.is_dir():
        print(f"FAIL: {d} is not a directory", file=sys.stderr)
        return 1
    errors = check_bundle(d)
    if errors:
        for e in errors:
            print(f"FAIL: {e}")
        print(f"FAIL: {len(errors)} error(s)")
        return 1
    fr = load_jsonl(d / "frames.jsonl")
    dec = load_jsonl(d / "decisions.jsonl")
    fights = list((d / "fights").glob("*.jsonl")) if (d / "fights").exists() else []
    maps = list((d / "map_complementary").glob("*.json")) if (d / "map_complementary").exists() else []
    print(f"OK: {d.name} frames={len(fr)} decisions={len(dec)} fights={len(fights)} maps={len(maps)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
