#!/usr/bin/env python3
"""Offline S1 rehearsal: run the whole capture pipeline on a synthetic session.

"Capture is passive only until it works end-to-end." Live login is a separate
blocked step; this proves every *repo-side* stage works on one command, so the
live run has nothing left to debug except the game itself.

    synthesize a 2-connection capture (client-initiated close, a
    MapComplementaryInformationsDataMessage, a binary frame, no socket leaks)
      -> tools/export_wire.py            (frames.jsonl, frames-v1)
      -> meta.json                       (end_reason derived from the close record)
      -> tools/check_session_bundle.py   (bundle preflight)
      -> tools/ingest_session.py         (scrubbed measured/ output)
      -> tools/verify_corpus.verify_session_dir (measured guards)

Usage: python3 tools/rehearse_capture.py [--out <dir>] [--keep]
Exit 0 only if every stage passes. Prints a JSON summary of each stage.
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT))

import check_session_bundle  # noqa: E402
import export_wire  # noqa: E402
import ingest_session  # noqa: E402
import verify_corpus  # noqa: E402
from finalize_session import infer_end_reason  # noqa: E402

TICKET = "REHEARSAL_TICKET_abcdef0123456789"

# Reuse the synthetic-wire builder from the exporter test rather than keeping a
# second fixture that can drift from it.
from test_export_wire import _build_wire  # noqa: E402


def synthesize(wire_root: Path, instance: str, *, truncate_tail: bool = False) -> None:
    _build_wire(wire_root, instance, truncate_last=truncate_tail)


def rehearse(tmp: Path, session_dir: Path) -> dict[str, object]:
    instance = "rehearsal"
    wire_root = tmp / "wire"
    synthesize(wire_root, instance)

    session_dir.mkdir(parents=True, exist_ok=True)
    result = export_wire.export(instance, session_dir / "frames.jsonl", wire_root=wire_root)

    rows = [json.loads(line) for line in
            (session_dir / "frames.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    end_reason, why = infer_end_reason(rows)

    meta = {
        "session_id": session_dir.name,
        "instance": instance,
        "build": "rehearsal",
        "clientBuildVersion": "rehearsal",
        "connect_mode": "browser_replay",
        "end_reason": end_reason,
        "end_reason_basis": why,
        "picker_seed": 0,
        "pilot_maps": [1, 2],
        "ticket_redacted": "REDACTED",
    }
    export_wire.update_meta(session_dir / "meta.json", result)
    meta.update(json.loads((session_dir / "meta.json").read_text(encoding="utf-8")))
    (session_dir / "meta.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")

    decisions = [
        {"decision_id": "r1", "tool": "nav.goto", "connection_id": "c1", "frame_range": [0, 0],
         "obs": {"map_id": 1}, "candidates": [{"tool": "nav.goto", "args": {}, "pre_vector": {"a": True}}],
         "verdict": {"label": "moved"}},
        {"decision_id": "r2", "tool": "quest.advance", "connection_id": "c2", "frame_range": [0, 1],
         "obs": {"map_id": 2}, "candidates": [{"tool": "quest.advance", "args": {}, "pre_vector": {"a": True}}],
         "verdict": {"label": "no_change", "failure_class": "none"}},
    ]
    (session_dir / "decisions.jsonl").write_text(
        "\n".join(json.dumps(d) for d in decisions) + "\n", encoding="utf-8")

    export_wire.write_local(session_dir / "session.local.json", result)

    # stage 1: export
    frames_n = result["frames"]
    boundaries_n = result["boundaries"]
    skipped = result["skipped_unreadable"]

    # stage 2: bundle preflight
    with contextlib.redirect_stdout(io.StringIO()):
        bundle_errors = check_session_bundle.check_bundle(session_dir)

    # stage 3: scrubbed ingest
    measured = session_dir / "measured"
    manifest = ingest_session.ingest(session_dir, measured)

    # stage 4: measured guards
    with contextlib.redirect_stdout(io.StringIO()):
        guard = verify_corpus.verify_session_dir(measured)

    # stage 5: ticket cannot be anywhere in the exported/measured outputs
    blob = "\n".join(
        p.read_text(encoding="utf-8", errors="replace")
        for p in [session_dir / "frames.jsonl", session_dir / "meta.json",
                  session_dir / "decisions.jsonl", measured / "frames.jsonl",
                  measured / "decisions.jsonl", measured / "manifest.json"]
        if p.exists())
    ticket_leak = TICKET in blob

    stages = {
        "export": {"ok": bool(frames_n) and not skipped, "frames": frames_n,
                   "connection_boundaries": boundaries_n, "connections": len(result["connections"]),
                   "skipped_unreadable": skipped},
        "bundle_preflight": {"ok": not bundle_errors, "errors": bundle_errors,
                             "end_reason": end_reason, "end_reason_basis": why},
        "ingest": {"ok": True, "counts": manifest.get("counts"),
                   "farm_control_recorded": bool(manifest.get("farm_control")) or (measured / "farm_control_check.json").exists()},
        "measured_guard": {"ok": guard["ok"], "errors": guard["errors"], "warnings": guard["warnings"]},
        "ticket_hygiene": {"ok": not ticket_leak, "leaked": ticket_leak},
    }
    ok = all(bool(s["ok"]) for s in stages.values())
    return {"ok": ok, "session_dir": str(session_dir), "stages": stages}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, default=None, help="output root (default: a temp dir)")
    ap.add_argument("--session-id", default="s1-rehearsal")
    ap.add_argument("--keep", action="store_true", help="do not delete a temp output root")
    args = ap.parse_args()

    own_tmp = args.out is None
    tmp = Path(tempfile.mkdtemp(prefix="s1-rehearsal-", dir="/tmp/opencode")) if own_tmp else args.out / ".work"
    if own_tmp:
        session_root = tmp / "recon" / "sessions"
    else:
        session_root = args.out
    session_dir = session_root / args.session_id
    try:
        report = rehearse(tmp, session_dir)
    finally:
        if own_tmp and not args.keep:
            shutil.rmtree(tmp, ignore_errors=True)
    print(json.dumps(report, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
