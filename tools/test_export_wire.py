#!/usr/bin/env python3
"""Acceptance test for tools/export_wire.py (the browser_replay capture path).

Builds a synthetic wire/<instance>/ (two connections, a binary frame, a
client-initiated close, a truncated tail) and asserts the frames-v1 contract:

- per-connection seq 0..n-1, disjoint connection ids, boundaries in file order;
- wire_seq preserved so global-seq decisions stay resolvable after renumbering;
- closed_by_client carried from the close hook;
- binary frames base64 with raw_encoding, text frames typed via proto/decode.py;
- ticket only in session.local.json, never in frames.jsonl/meta.json;
- t0_wall + clock_source in the header;
- a record that fails its sha256 check is skipped and counted, not exported.

Run: python3 tools/test_export_wire.py   (pytest-compatible)
"""
from __future__ import annotations

import hashlib
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import export_wire  # noqa: E402

TICKET = "TICKET_SECRET_browser_0123456789"
HOST = "game.example.ankama-games.com"
URL1 = f"wss://{HOST}/primus?ticket={TICKET}&language=fr"
URL2 = f"wss://{HOST}/primus?ticket={TICKET}2"


def _record(payload: bytes, kind: int = 1) -> bytes:
    return bytes([kind]) + len(payload).to_bytes(4, "big") + payload


def _build_wire(wire_root: Path, instance: str, *, truncate_last: bool = False) -> None:
    d = wire_root / instance
    d.mkdir(parents=True)
    header = {"_header": True, "schema": "wire-index-v1", "client_version": "testver",
              "captured_at": "2023-11-14T22:13:20.000Z", "instance": instance}

    client_frames = [
        (1, "client", "text", json.dumps({"call": "sendMessage",
                                          "data": {"type": "QuestAdvanceRequest", "data": {}}}).encode(),
         1700000000.5, URL1, None, 1),
    ]
    server_frames = [
        (2, "server", "text", json.dumps({"_messageType": "MapComplementaryInformationsDataMessage",
                                          "mapId": 1}).encode(), 1700000000.1, URL1, None, 1),
        (3, "server", "binary", b"\xff\xfebinary-frame", 1700000000.9, URL1, None, 1),
        (4, "server", "text", b"", 1700000100.0, URL1,
         {"type": "socket_close", "code": 1000, "reason": "", "client_close": True}, 1),
        (5, "server", "text", json.dumps({"_messageType": "CharactersListMessage"}).encode(),
         1700000100.1, URL2, None, 2),
        (6, "client", "text", json.dumps({"call": "sendMessage",
                                          "data": {"type": "AuthGetCharacterListRequest", "data": {}}}).encode(),
         1700000100.2, URL2, None, 2),
    ]

    offsets = {"client": 0, "server": 0}
    blobs = {"client": bytearray(), "server": bytearray()}
    entries = []
    for seq, direction, kind, payload, ts, socket, message, generation in server_frames + client_frames:
        stored = payload if kind == "text" else __import__("base64").b64encode(payload)
        rec = _record(stored, 2 if kind == "binary" else 1)
        entry = {
            "seq": seq,
            "page_seq": seq,
            "generation": f"g{generation}",
            "ts": __import__("datetime").datetime.fromtimestamp(ts, __import__("datetime").timezone.utc)
                  .isoformat().replace("+00:00", "Z"),
            "ts_ms": int(ts * 1000),
            "direction": direction,
            "kind": kind,
            "offset": offsets[direction],
            "length": len(stored),
            "sha256": hashlib.sha256(stored).hexdigest(),
            "socket": socket,
            "message": message,
        }
        blobs[direction] += rec
        offsets[direction] += len(rec)
        entries.append(entry)

    if truncate_last:
        # index says more bytes than the .bin holds: a kill -9 tail.
        entries.append({
            "seq": 7, "generation": "g2", "ts": "2023-11-14T22:15:00Z", "ts_ms": 1700000100000,
            "direction": "server", "kind": "text", "offset": offsets["server"] + 64,
            "length": 10, "sha256": "0" * 64, "socket": URL2, "message": None,
        })

    entries.sort(key=lambda e: e["seq"])
    (d / "index.jsonl").write_text(
        "\n".join([json.dumps(header)] + [json.dumps(e) for e in entries]) + "\n", encoding="utf-8")
    for direction in ("client", "server"):
        (d / f"{direction}.bin").write_bytes(bytes(blobs[direction]))


def _run(tmp: Path) -> list[str]:
    wire_root = tmp / "wire"
    _build_wire(wire_root, "inst", truncate_last=True)
    out = tmp / "frames.jsonl"
    meta = tmp / "meta.json"
    local = tmp / "session.local.json"
    meta.write_text(json.dumps({"build": "test", "clientBuildVersion": "test"}), encoding="utf-8")

    result = export_wire.export("inst", out, wire_root=wire_root)
    export_wire.update_meta(meta, result)
    export_wire.write_local(local, result)

    rows = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines() if line.strip()]
    frames = [r for r in rows if "kind" not in r]
    boundaries = [r for r in rows if r.get("kind") == "connection_boundary"]
    failures: list[str] = []

    header = rows[0]
    if header.get("kind") != "session_header":
        failures.append("first record is not the session header")
    if header.get("capture_mode") != "browser_replay":
        failures.append(f"capture_mode: {header.get('capture_mode')!r}")
    if header.get("clock_source") != export_wire.CLOCK_SOURCE or not header.get("t0_wall"):
        failures.append(f"header clock: {header.get('clock_source')!r} {header.get('t0_wall')!r}")
    if header.get("source", {}).get("skipped_unreadable") != 1:
        failures.append(f"truncated tail not counted as skipped: {header.get('source')}")

    cids = sorted({f["connection_id"] for f in frames})
    if cids != ["c1", "c2"]:
        failures.append(f"connection ids: {cids}")
    for cid, n in (("c1", 3), ("c2", 2)):
        seqs = [f["seq"] for f in frames if f["connection_id"] == cid]
        if seqs != list(range(n)):
            failures.append(f"{cid} seq: {seqs}")

    # boundaries: open before the connection's frames, close after them
    def positions(cid: str) -> tuple[int | None, int | None]:
        open_i = close_i = None
        first = next((i for i, r in enumerate(rows) if "kind" not in r and r["connection_id"] == cid), None)
        last = next((i for i, r in reversed(list(enumerate(rows)))
                     if "kind" not in r and r["connection_id"] == cid), None)
        for i, r in enumerate(rows):
            if r.get("kind") != "connection_boundary" or r.get("connection_id") != cid:
                continue
            if r.get("event") == "open":
                open_i = i
            else:
                close_i = i
        return (open_i, first, close_i, last)  # type: ignore[return-value]

    o, first, c, last = positions("c1")
    if o is None or first is None or o > first:
        failures.append(f"c1 open boundary not before its frames: open={o} first={first}")
    if c is None or c < last:
        failures.append(f"c1 close boundary not after its frames: close={c} last={last}")
    c2_open = next((i for i, r in enumerate(rows)
                    if r.get("kind") == "connection_boundary" and r.get("connection_id") == "c2"
                    and r.get("event") == "open"), None)
    if c is not None and c2_open is not None and not (c < c2_open):
        failures.append(f"c2 open ({c2_open}) does not follow c1 close ({c})")

    close_rec = next((r for r in boundaries
                      if r.get("connection_id") == "c1" and r.get("event") == "close"), None)
    if not close_rec or close_rec.get("closed_by_client") is not True:
        failures.append(f"c1 close did not carry closed_by_client=true: {close_rec}")

    # wire_seq is preserved and monotonic per file
    wire_seqs = [f.get("wire_seq") for f in frames]
    if wire_seqs != sorted(wire_seqs) or wire_seqs != [1, 2, 3, 5, 6]:
        failures.append(f"wire_seq not preserved: {wire_seqs}")

    # binary handling + typing
    binary = [f for f in frames if f.get("raw_encoding") == "base64"]
    if len(binary) != 1 or binary[0].get("type") != "_raw":
        failures.append(f"binary frame handling: {binary}")
    types = [f["type"] for f in frames]
    if "MapComplementaryInformationsDataMessage" not in types:
        failures.append(f"server type not resolved: {types}")
    if not any("QuestAdvanceRequest" in t for t in types):
        failures.append(f"client type not resolved: {types}")

    # ticket hygiene
    blob = out.read_text(encoding="utf-8") + meta.read_text(encoding="utf-8")
    if TICKET in blob:
        failures.append("ticket leaked into frames.jsonl/meta.json")
    if TICKET not in local.read_text(encoding="utf-8"):
        failures.append("session.local.json does not carry the ticket")

    # meta stamped, and connect_mode defaults to the capture mode
    m = json.loads(meta.read_text(encoding="utf-8"))
    if m.get("connect_mode") != "browser_replay" or not m.get("t0_wall"):
        failures.append(f"meta not stamped: {m}")
    if m.get("frames_export", {}).get("frames") != len(frames):
        failures.append("meta frame count disagrees with frames.jsonl")
    if (m.get("frames_export") or {}).get("capture_mode") != "browser_replay":
        failures.append("meta.frames_export lost the capture mode")
    return failures


def run() -> list[str]:
    with tempfile.TemporaryDirectory(prefix="export-wire-") as td:
        return _run(Path(td))


def test_export_wire() -> None:
    failures = run()
    assert failures == [], "\n".join(failures)


def main() -> int:
    failures = run()
    print(f"export_wire: {len(failures)} failure(s)")
    for f in failures:
        print(f"FAIL: {f}")
    if failures:
        return 1
    print("PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
