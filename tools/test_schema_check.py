#!/usr/bin/env python3
"""tests for tools/schema_check.py + schemas/*.schema.json."""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import schema_check  # noqa: E402

GOOD_HEADER = {
    "kind": "session_header", "schema": "frames-v1",
    "t0_wall": "2023-11-14T22:13:20Z", "clock_source": "page_wallclock",
    "connections": [{"connection_id": "c1", "host": "h", "path": "/primus"}],
}
GOOD_FRAME = {"seq": 0, "connection_id": "c1", "dir": "in", "t_recv": 0.0, "raw": "{}", "type": "_raw"}
GOOD_BOUNDARY = {"kind": "connection_boundary", "connection_id": "c1", "event": "open", "t_recv": 0.0}
GOOD_META = {"build": "b", "clientBuildVersion": "1", "end_reason": "client_close"}


def main():
    for name in ("frames-v1", "session-meta", "decision"):
        assert name in schema_check.available(), name
        assert (schema_check.SCHEMA_DIR / schema_check.SCHEMAS[name]).exists()

    # valid
    assert schema_check.validate(GOOD_HEADER, "frames-v1") == [], schema_check.validate(GOOD_HEADER, "frames-v1")
    assert schema_check.validate(GOOD_FRAME, "frames-v1") == []
    assert schema_check.validate(GOOD_BOUNDARY, "frames-v1") == []
    assert schema_check.validate(GOOD_META, "session-meta") == []
    assert schema_check.validate({"tool": "nav.goto"}, "decision") == []

    # invalid frames
    assert schema_check.validate({k: v for k, v in GOOD_FRAME.items() if k != "seq"}, "frames-v1")
    assert schema_check.validate({**GOOD_FRAME, "seq": -1}, "frames-v1")
    assert schema_check.validate({**GOOD_FRAME, "seq": 0.5}, "frames-v1")
    assert schema_check.validate({**GOOD_FRAME, "dir": "sideways"}, "frames-v1")
    assert schema_check.validate({**GOOD_FRAME, "dir": "in"}, "frames-v1") == []
    assert schema_check.validate({**GOOD_FRAME, "type": 3}, "frames-v1")
    assert schema_check.validate({**GOOD_HEADER, "clock_source": "ntp"}, "frames-v1")
    assert schema_check.validate({**GOOD_HEADER, "schema": "frames-v2"}, "frames-v1")
    assert schema_check.validate({k: v for k, v in GOOD_HEADER.items() if k != "t0_wall"}, "frames-v1")

    # invalid meta
    assert schema_check.validate({k: v for k, v in GOOD_META.items() if k != "end_reason"}, "session-meta")
    assert schema_check.validate({**GOOD_META, "end_reason": "reconnect"}, "session-meta")
    assert schema_check.validate({**GOOD_META, "pilot_maps": [1, "x"]}, "session-meta")

    # invalid decision
    assert schema_check.validate({"tool": "nav.goto", "frame_range": [1, 2, 3]}, "decision")
    assert schema_check.validate({"tool": "nav.goto", "frame_range": [-1, 2]}, "decision")
    assert schema_check.validate({"tool": "nav.goto", "frame_range": [1]}, "decision")
    assert schema_check.validate({"nope": 1}, "decision")

    # never raises on bad input
    assert schema_check.validate("not a dict", "frames-v1")
    assert schema_check.validate(None, "session-meta")
    assert schema_check.validate(123, "decision")
    assert schema_check.validate({}, "nonexistent-schema")

    print("ok")


if __name__ == "__main__":
    main()
