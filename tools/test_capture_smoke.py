#!/usr/bin/env python3
"""Smoke the real capture rig in headless Chromium (capture/smoke_rig.js).

This is the only test that proves the injected hook runs in a browser page and
that frames reach wire/<instance>/ — everything else exercises exporters against
synthetic wire files. It also runs the wire exporter over the captured frames and
asserts the ticket is redacted on the way out.

Skips (exit 0) when Chromium is not installed.

Run: python3 tools/test_capture_smoke.py   (pytest-compatible)
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "capture" / "smoke_rig.js"
TICKET = "SMOKE_TICKET_abcdef0123456789"


def run() -> list[str]:
    if shutil.which("node") is None:
        return ["SKIP: node not installed"]
    if not (Path("/usr/bin/chromium").exists() or shutil.which("chromium")
            or shutil.which("google-chrome-stable")):
        return ["SKIP: no Chromium/Chrome"]

    proc = subprocess.run(
        ["node", str(SCRIPT)],
        cwd=ROOT, capture_output=True, text=True, timeout=180,
        env={**__import__("os").environ, "SMOKE_KEEP": "1"},
    )
    text = (proc.stdout or "").strip()
    try:
        summary = json.loads(text[text.index("{"):])
    except Exception:
        return [f"smoke did not print JSON (exit {proc.returncode}): {text[-800:]} {proc.stderr[-800:]}"]

    if summary.get("skip"):
        return [f"SKIP: {summary['skip']}"]

    failures = list(summary.get("failures") or [])
    wire = Path(summary.get("wire") or "")
    try:
        if not wire.exists():
            return failures + ["smoke did not leave a wire dir to export"]
        sys.path.insert(0, str(ROOT / "tools"))
        import export_wire  # noqa: E402

        with tempfile.TemporaryDirectory(prefix="smoke-export-") as td:
            out = Path(td) / "frames.jsonl"
            result = export_wire.export(summary["instance"], out, wire_root=wire.parent)
            blob = out.read_text(encoding="utf-8")
            if TICKET in blob:
                failures.append("exported frames.jsonl leaked the ticket")
            if result["boundaries"] < 2:
                failures.append(f"expected open+close boundaries, got {result['boundaries']}")
            if result["frames"] < 2:
                failures.append(f"expected client+server frames, got {result['frames']}")
            frames = [json.loads(line) for line in blob.splitlines() if line.strip()]
            if not any("MapComplementaryInformationsDataMessage" in str(f.get("type")) for f in frames):
                failures.append("server message type was not resolved through proto/decode.py")
            frame_rows = [f for f in frames if "kind" not in f]
            if not frame_rows or any(f.get("dir") not in ("in", "out") for f in frame_rows):
                failures.append(f"a frame has no in/out direction: {frame_rows[:2]}")
    finally:
        shutil.rmtree(wire, ignore_errors=True)
    return failures


def test_capture_smoke() -> None:
    failures = [f for f in run() if not f.startswith("SKIP")]
    assert failures == [], "\n".join(failures)


def main() -> int:
    failures = run()
    if len(failures) == 1 and failures[0].startswith("SKIP"):
        print(failures[0])
        return 0
    print(f"capture_smoke: {len(failures)} failure(s)")
    for f in failures:
        print(f"FAIL: {f}")
    if failures:
        return 1
    print("PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
