#!/usr/bin/env python3
"""Acceptance test for tools/export_flows.py (item 1: connection_id in the export).

Builds a two-connection mitmproxy flow file, exports it, and asserts:

- disjoint connection_ids, per-connection seq starting at 0 and contiguous;
- a connection_boundary record between the two connections;
- session header carries t0_wall + clock_source;
- the ticket in the WebSocket URL never reaches frames.jsonl, only session.local.json;
- message types are resolved through proto/decode.py's envelope parser.

Run: python3 tools/test_export_flows.py   (pytest-compatible)
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import export_flows  # noqa: E402

TICKET = "TICKET_SECRET_abcdef0123456789"
HOST = "game.example.ankama-games.com"


def _build_flows(path: Path) -> bool:
    try:
        from mitmproxy import io as mitm_io
        from mitmproxy import websocket
        from mitmproxy.test import tflow
        from wsproto.frame_protocol import Opcode
    except Exception:
        return False

    def flow(url: str, messages: list[tuple[bool, bytes]], start: float):
        f = tflow.twebsocketflow()
        f.request.url = url
        f.request.timestamp_start = start
        f.websocket.messages = [
            websocket.WebSocketMessage(
                Opcode.TEXT if raw.lstrip().startswith(b"{") else Opcode.BINARY,
                from_client, raw, start + 0.1 * i,
            )
            for i, (from_client, raw) in enumerate(messages)
        ]
        f.websocket.timestamp_end = start + 0.1 * len(messages) + 0.05
        f.websocket.close_code = 1000
        f.websocket.closed_by_client = True
        return f

    f1 = flow(
        f"wss://{HOST}/primus?ticket={TICKET}&language=fr",
        [
            (False, json.dumps({"_messageType": "MapComplementaryInformationsDataMessage", "mapId": 1}).encode()),
            (True, json.dumps({"call": "sendMessage", "data": {"type": "QuestAdvanceRequest", "data": {}}}).encode()),
            (False, b"\xff\xfebinary-frame"),
        ],
        1700000000.0,
    )
    f2 = flow(
        f"wss://{HOST}/primus?ticket={TICKET}2",
        [
            (True, json.dumps({"call": "sendMessage", "data": {"type": "AuthGetCharacterListRequest", "data": {}}}).encode()),
            (False, json.dumps({"_messageType": "CharactersListMessage"}).encode()),
        ],
        1700000100.0,
    )
    with path.open("wb") as fh:
        w = mitm_io.FlowWriter(fh)
        w.add(f1)
        w.add(f2)
    return True


def _run(tmp: Path) -> list[str]:
    flows = tmp / "flows.mitm"
    if not _build_flows(flows):
        return ["SKIP: mitmproxy not importable"]
    out = tmp / "frames.jsonl"
    meta = tmp / "meta.json"
    local = tmp / "session.local.json"
    meta.write_text(json.dumps({"build": "test", "end_reason": "client_close"}), encoding="utf-8")
    result = export_flows.export(flows, out)
    export_flows.update_meta(meta, result)
    export_flows.write_local(local, result)

    rows = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines() if line.strip()]
    failures: list[str] = []

    # header first
    if rows[0].get("kind") != "session_header":
        failures.append(f"first record is not the session header: {rows[0].get('kind')!r}")
    header = rows[0]
    if not header.get("t0_wall") or header.get("clock_source") != export_flows.CLOCK_SOURCE:
        failures.append(f"header missing t0_wall/clock_source: {header}")
    if not isinstance(header.get("t0_epoch"), (int, float)):
        failures.append("header missing numeric t0_epoch")

    frames = [r for r in rows if "kind" not in r]
    boundaries = [r for r in rows if r.get("kind") == "connection_boundary"]
    ids = sorted({f["connection_id"] for f in frames})
    if ids != ["c1", "c2"]:
        failures.append(f"connection ids not disjoint c1/c2: {ids}")

    for cid in ids:
        seqs = [f["seq"] for f in frames if f["connection_id"] == cid]
        if seqs != list(range(len(seqs))):
            failures.append(f"{cid}: seq is not 0..n-1: {seqs}")

    # monotonic per connection and t_recv starts at 0 for the first message overall
    for cid in ids:
        times = [f["t_recv"] for f in frames if f["connection_id"] == cid]
        if times != sorted(times):
            failures.append(f"{cid}: t_recv not monotonic: {times}")
    if frames[0]["t_recv"] != 0.0:
        failures.append(f"first frame t_recv != 0.0: {frames[0]['t_recv']}")

    # boundary between the connections, in file order
    if not boundaries:
        failures.append("no connection_boundary records")
    else:
        c2_open = [b for b in boundaries if b.get("connection_id") == "c2" and b.get("event") == "open"]
        if not c2_open:
            failures.append("no c2 open boundary")
        else:
            idx = rows.index(c2_open[0])
            before = [r for r in rows[:idx] if "kind" not in r]
            after = [r for r in rows[idx:] if "kind" not in r]
            if not before or not after:
                failures.append("c2 boundary is not between the two connections")
            if any(r["connection_id"] != "c1" for r in before):
                failures.append("frames from c2 appear before the c2 boundary")

    # types resolved
    types = [f["type"] for f in frames]
    if "MapComplementaryInformationsDataMessage" not in types:
        failures.append(f"server message type not resolved: {types}")
    if not any("QuestAdvanceRequest" in t for t in types):
        failures.append(f"client message type not resolved: {types}")
    if not any(f.get("raw_encoding") == "base64" for f in frames):
        failures.append("binary frame was not base64-encoded")

    # ticket hygiene: never in frames/meta, only in session.local.json
    blob = out.read_text(encoding="utf-8") + meta.read_text(encoding="utf-8")
    if TICKET in blob:
        failures.append("ticket leaked into frames.jsonl/meta.json")
    if TICKET not in local.read_text(encoding="utf-8"):
        failures.append("session.local.json does not carry the full URL")

    m = json.loads(meta.read_text(encoding="utf-8"))
    if m.get("clock_source") != export_flows.CLOCK_SOURCE or not m.get("t0_wall"):
        failures.append(f"meta.json not stamped with t0_wall/clock_source: {m}")
    if m.get("frames_export", {}).get("frames") != len(frames):
        failures.append("meta.json frame count disagrees with frames.jsonl")
    return failures


def run() -> list[str]:
    with tempfile.TemporaryDirectory(prefix="export-flows-") as td:
        return _run(Path(td))


def test_export_flows() -> None:
    failures = [f for f in run() if not f.startswith("SKIP")]
    assert failures == [], "\n".join(failures)


def main() -> int:
    failures = run()
    if failures == ["SKIP: mitmproxy not importable"]:
        print("SKIP: mitmproxy not importable in this interpreter")
        return 0
    print(f"export_flows: {len(failures)} failure(s)")
    for f in failures:
        print(f"FAIL: {f}")
    if failures:
        return 1
    print("PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
