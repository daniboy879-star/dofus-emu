#!/usr/bin/env python3
"""Export the browser-replay wire files into the capture bundle's frames.jsonl.

The rig's real capture path is the page hook (capture/inject.template.js →
capture/collector.js → wire/<instance>/), not mitmproxy: the collector sees the
frames at the JS boundary with no CA or pinning to fight. This exporter turns
that append-only wire log into the same contract `tools/export_flows.py` emits
for the TLS route, so one bundle validator covers both.

Output (recon/sessions/<session_id>/frames.jsonl):

    line 1   session header: t0_wall, clock_source, exporter, connections
    then     connection_boundary open/close records
    then     frames: seq (0..n-1 per connection), connection_id, dir, t_recv,
             raw, type, plus wire_seq (the collector's global seq)

A reconnect is a new connection_id with seq restarting at 0. The collector's
global seq is kept as `wire_seq` so a decision recorded against it can still be
resolved after renumbering.

Ticket hygiene: the collector records the WebSocket URL, which carries the
ticket. The header keeps host/path/query keys and a redacted URL; the full URL
goes to session.local.json only.

Usage:
    python3 tools/export_wire.py \\
        --instance default \\
        --out recon/sessions/<sid>/frames.jsonl \\
        --meta recon/sessions/<sid>/meta.json \\
        --local-out recon/sessions/<sid>/session.local.json
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "proto"))
sys.path.insert(0, str(ROOT / "tools"))

import export_flows  # noqa: E402  (frame_type/redacted_url/iso/encode_raw, one implementation)

CLOCK_SOURCE = "page_wallclock"
EXPORTER = "tools/export_wire.py"
CAPTURE_MODE = "browser_replay"
WIRE_HEADER = "_header"


def exporter_build() -> str:
    import hashlib
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:12]


def parse_ts(entry: dict[str, Any]) -> float | None:
    """Epoch seconds for an index entry, preferring the ms clock the hook stamped."""
    ms = entry.get("ts_ms")
    if isinstance(ms, (int, float)) and ms > 0:
        return float(ms) / 1000.0
    ts = entry.get("ts")
    if isinstance(ts, str) and ts:
        try:
            return dt.datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    if isinstance(ts, (int, float)):
        return float(ts)
    return None


def read_entries(wire_dir: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    index = wire_dir / "index.jsonl"
    if not index.exists():
        raise SystemExit(f"FAIL: missing wire index: {index}")
    header: dict[str, Any] = {}
    entries: list[dict[str, Any]] = []
    for i, line in enumerate(index.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as e:
            raise SystemExit(f"FAIL: {index}:{i}: invalid json: {e}")
        if row.get(WIRE_HEADER):
            header = row
            continue
        entries.append(row)
    return header, entries


def read_payload(wire_dir: Path, entry: dict[str, Any]) -> bytes:
    """Read and verify one length-prefixed record (same rule as proto/wire_read.py)."""
    import hashlib

    direction = entry.get("direction")
    path = wire_dir / f"{direction}.bin"
    with path.open("rb") as f:
        f.seek(int(entry["offset"]))
        head = f.read(5)
        if len(head) != 5:
            raise ValueError(f"short record header at {entry['offset']} in {path}")
        length = int.from_bytes(head[1:5], "big")
        data = f.read(length)
    if len(data) != length:
        raise ValueError(f"short payload at {entry['offset']} in {path}")
    if hashlib.sha256(data).hexdigest() != entry.get("sha256"):
        raise ValueError(f"sha256 mismatch at {entry['offset']} in {path}")
    return data


def connection_key(entry: dict[str, Any], current: dict[Any, tuple]) -> tuple:
    """Group frames into connections: a socket URL, or the live one for its generation."""
    generation = entry.get("generation")
    socket = entry.get("socket")
    if socket:
        return (generation, socket)
    if generation in current:
        return current[generation]
    # No socket tag yet (first frame before the hook saw the URL): a synthetic
    # per-generation connection is still better than folding it into the previous one.
    return (generation, None)


def export(instance: str, out_path: Path, *, wire_root: Path | None = None,
           t0_epoch: float | None = None) -> dict[str, Any]:
    wire_dir = (wire_root or (ROOT / "wire")) / instance
    header_in, entries = read_entries(wire_dir)
    if not entries:
        raise SystemExit(f"FAIL: no frames in {wire_dir / 'index.jsonl'}")

    # Load every readable frame first: a truncated tail after kill -9 is skipped,
    # not exported as a half frame.
    readable: list[dict[str, Any]] = []
    skipped = 0
    for entry in entries:
        try:
            data = read_payload(wire_dir, entry)
        except (OSError, ValueError):
            skipped += 1
            continue
        readable.append({**entry, "_data": data})
    if not readable:
        raise SystemExit(f"FAIL: every frame in {wire_dir / 'index.jsonl'} failed its sha256 check")

    # Connection assignment in first-appearance order.
    current: dict[Any, tuple] = {}
    order: list[tuple] = []
    by_conn: dict[tuple, list[dict[str, Any]]] = {}
    for entry in readable:
        key = connection_key(entry, current)
        if entry.get("socket"):
            current[entry.get("generation")] = key
        if key not in by_conn:
            order.append(key)
            by_conn[key] = []
        by_conn[key].append(entry)

    stamps = [parse_ts(e) for e in readable]
    stamps = [s for s in stamps if s is not None]
    if not stamps and t0_epoch is None:
        raise SystemExit("FAIL: no timestamps in the wire index")
    t0 = float(t0_epoch) if t0_epoch is not None else min(stamps)

    def t_rel(entry: dict[str, Any]) -> float | None:
        ts = parse_ts(entry)
        return round(ts - t0, 6) if ts is not None else None

    connections: list[dict[str, Any]] = []
    local_connections: list[dict[str, Any]] = []
    frames: list[dict[str, Any]] = []
    stream: list[dict[str, Any]] = []  # boundaries + frames, in file order
    boundary_count = 0

    for conn_idx, key in enumerate(order, 1):
        rows = by_conn[key]
        cid = f"c{conn_idx}"
        socket = key[1]
        parts = urlsplit(socket) if socket else None
        pub = {
            "connection_id": cid,
            "host": parts.hostname if parts else None,
            "port": parts.port if parts else None,
            "path": parts.path if parts else None,
            "scheme": parts.scheme if parts else None,
            "query_keys": sorted({k for k, _ in parse_qsl(parts.query, keep_blank_values=True)}) if parts else [],
            "url_redacted": export_flows.redacted_url(socket) if socket else None,
            "frame_count": 0,
        }
        local_connections.append({
            **pub,
            "url": socket,
            "request_headers": {},
        })

        stream.append({
            "kind": "connection_boundary",
            "connection_id": cid,
            "event": "open",
            "t_recv": t_rel(rows[0]),
            "t_wall": export_flows.iso(parse_ts(rows[0])) if parse_ts(rows[0]) is not None else None,
            "host": pub["host"],
            "path": pub["path"],
            "query_keys": pub["query_keys"],
        })
        boundary_count += 1

        seq = 0
        close_row = None
        for entry in rows:
            message = entry.get("message") if isinstance(entry.get("message"), dict) else None
            if message and message.get("type") == "socket_close":
                close_row = entry
                continue
            data = entry["_data"]
            direction = "out" if entry.get("direction") == "client" else "in"
            if entry.get("kind") == "binary":
                raw, encoding = data.decode("ascii", errors="replace"), "base64"
            else:
                raw, encoding = export_flows.encode_raw(data)
            if not encoding:
                hint = message.get("name") if message else None
                mtype = export_flows.frame_type(direction, data) if hint is None else str(hint)
            else:
                mtype = "_raw"
            rec = {
                "seq": seq,
                "connection_id": cid,
                "dir": direction,
                "t_recv": t_rel(entry),
                "raw": raw,
                "type": mtype,
                "t_wall": export_flows.iso(parse_ts(entry)) if parse_ts(entry) is not None else None,
                "wire_seq": entry.get("seq"),
                "generation": entry.get("generation"),
            }
            if encoding:
                rec["raw_encoding"] = encoding
            stream.append(rec)
            frames.append(rec)
            seq += 1
        pub["frame_count"] = seq

        if close_row is not None:
            msg = close_row.get("message") or {}
            stream.append({
                "kind": "connection_boundary",
                "connection_id": cid,
                "event": "close",
                "t_recv": t_rel(close_row),
                "t_wall": export_flows.iso(parse_ts(close_row)) if parse_ts(close_row) is not None else None,
                "close_code": msg.get("code"),
                "close_reason": msg.get("reason") or None,
                "closed_by_client": msg.get("client_close"),
                "wire_seq": close_row.get("seq"),
            })
            boundary_count += 1
        connections.append(pub)

    rows_out: list[dict[str, Any]] = [{
        "kind": "session_header",
        "schema": "frames-v1",
        "capture_mode": CAPTURE_MODE,
        "instance": instance,
        "t0_epoch": t0,
        "t0_wall": export_flows.iso(t0),
        "clock_source": CLOCK_SOURCE,
        "exporter": EXPORTER,
        "exporter_build": exporter_build(),
        "source": {
            "wire_dir": str(wire_dir),
            "index_schema": header_in.get("schema"),
            "client_version": header_in.get("client_version"),
            "captured_at": header_in.get("captured_at"),
            "skipped_unreadable": skipped,
        },
        "connections": [connections[i - 1] | {
            "opened_wire_seq": by_conn[key][0].get("seq"),
            "closed_wire_seq": (next((e.get("seq") for e in reversed(by_conn[key])
                                      if (e.get("message") or {}).get("type") == "socket_close"), None)),
        } for i, key in enumerate(order, 1)],
    }]
    rows_out.extend(stream)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(out_path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        for row in rows_out:
            f.write(json.dumps(row, ensure_ascii=False, sort_keys=False) + "\n")
    os.replace(tmp, out_path)

    return {
        "out": str(out_path),
        "instance": instance,
        "t0_wall": export_flows.iso(t0),
        "t0_epoch": t0,
        "clock_source": CLOCK_SOURCE,
        "capture_mode": CAPTURE_MODE,
        "connections": connections,
        "frames": len(frames),
        "skipped_unreadable": skipped,
        "local": local_connections,
        "boundaries": boundary_count,
    }


def update_meta(meta_path: Path, result: dict[str, Any]) -> None:
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        meta = {}
    meta["t0_wall"] = result["t0_wall"]
    meta["clock_source"] = result["clock_source"]
    meta.setdefault("connect_mode", result["capture_mode"])
    meta["frames_export"] = {
        "exporter": EXPORTER,
        "exporter_build": exporter_build(),
        "capture_mode": result["capture_mode"],
        "connections": [
            {k: c[k] for k in ("connection_id", "host", "path", "query_keys", "frame_count") if k in c}
            for c in result["connections"]
        ],
        "frames": result["frames"],
        "connection_boundaries": result["boundaries"],
    }
    tmp = meta_path.with_suffix(meta_path.suffix + ".tmp")
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    tmp.write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, meta_path)


def write_local(path: Path, result: dict[str, Any]) -> None:
    """Merge full socket URLs + the ticket into the gitignored local file."""
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        doc = {}
    doc["t0_wall"] = result["t0_wall"]
    doc["connections"] = result["local"]
    for c in result["local"]:
        url = c.get("url") or ""
        for k, v in parse_qsl(urlsplit(url).query, keep_blank_values=True):
            if k.lower() in export_flows.SECRET_QUERY_KEYS and v:
                doc.setdefault(k.lower(), v)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    try:
        path.chmod(0o600)
    except OSError:
        pass


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--instance", required=True, help="wire/<instance> to export")
    ap.add_argument("--out", required=True, type=Path, help="frames.jsonl output path")
    ap.add_argument("--meta", type=Path, default=None, help="meta.json to stamp with t0_wall/clock_source")
    ap.add_argument("--local-out", type=Path, default=None, help="session.local.json with full URLs (gitignored)")
    ap.add_argument("--wire-root", type=Path, default=None, help="override the wire/ root (tests)")
    ap.add_argument("--t0-epoch", type=float, default=None, help="override t0 (default: first frame)")
    args = ap.parse_args()

    result = export(args.instance, args.out, wire_root=args.wire_root, t0_epoch=args.t0_epoch)
    if args.meta:
        update_meta(args.meta, result)
    if args.local_out:
        write_local(args.local_out, result)

    print(json.dumps({
        "out": result["out"],
        "frames": result["frames"],
        "skipped_unreadable": result["skipped_unreadable"],
        "connection_boundaries": result["boundaries"],
        "t0_wall": result["t0_wall"],
        "clock_source": result["clock_source"],
        "capture_mode": result["capture_mode"],
        "connections": [
            {"connection_id": c["connection_id"], "frame_count": c["frame_count"],
             "host": c["host"], "query_keys": c["query_keys"]}
            for c in result["connections"]
        ],
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
