#!/usr/bin/env python3
"""tests for tools/rehearse_capture.py — the offline S1 rehearsal."""

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import rehearse_capture  # noqa: E402


def test_rehearsal():
    with tempfile.TemporaryDirectory(prefix="rehearse-test-") as td:
        tmp = Path(td)
        report = rehearse_capture.rehearse(tmp, tmp / "recon" / "sessions" / "s1")
        assert report["ok"], report
        stages = report["stages"]
        for name in ("export", "bundle_preflight", "ingest", "measured_guard", "ticket_hygiene"):
            assert stages[name]["ok"], (name, stages[name])
        assert stages["export"]["connections"] == 2
        assert stages["bundle_preflight"]["end_reason"] == "client_close"
        assert stages["ticket_hygiene"]["leaked"] is False
        assert stages["ingest"]["farm_control_recorded"] is True


def main():
    test_rehearsal()
    print("ok")


if __name__ == "__main__":
    main()
