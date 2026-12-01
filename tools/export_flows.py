#!/usr/bin/env python3
"""Export a mitmproxy flow file (flows.mitm) into the capture bundle's frames.jsonl.

Contract (recon/sessions/<session_id>/):

    line 1   session header: t0_wall, clock_source, exporter build, connection list
    then     connection_boundary records at every WebSocket upgrade/close
    then     frames: seq, connection_id, dir:in|out, t_recv, raw, type

`seq` is assigned per connection and starts at 0: a reconnect is a new
connection_id, not a gap. `t_recv = message.timestamp - t0`, where t0 is the
first WebSocket message in the export; `t0_wall` is that instant as UTC so a
clock step mid-session is visible instead of silently skewing every window.

The header and boundary records carry `kind`; consumers that want frames filter
on its absence. They exist so the per-connection validators have something to
key on: before this, frames.jsonl had no connection field and a reconnecting
session was one indistinguishable stream.

Ticket hygiene: the WebSocket URL query is the ticket. The boundary record keeps
host/path and the query *keys* only; `--local-out` writes the full URL to the
gitignored session.local.json.

Usage:
    python3 tools/export_flows.py \\
        --flows recon/sessions/<sid>/flows.mitm \\
        --out recon/sessions/<sid>/frames.jsonl \\
        --meta recon/sessions/<sid>/meta.json \\
        --local-out recon/sessions/<sid>/session.local.json
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import importlib.util
import json
import os
import sys
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parent.parent
CLOCK_SOURCE = "mitmproxy_wallclock"
EXPORTER = "tools/export_flows.py"
SECRET_QUERY_KEYS = {"ticket", "token", "access_token", "access-token", "key", "password", "secret"}


def exporter_build() -> str:
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:12]


def _load_proto_decoder():
    """Reuse proto/decode.py's envelope parser instead of writing a second one."""
    path = ROOT / "proto" / "decode.py"
    if not path.exists():
        return None
    spec = importlib.util.spec_from_file_location("_proto_decode", path)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


_DECODER = None


def frame_type(direction: str, content: bytes) -> str:
    """Message type for a WS frame, or `_raw` when the parser cannot name it."""
    global _DECODER
    if _DECODER is None:
        _DECODER = _load_proto_decoder() or False
    if _DECODER:
        try:
            text = content.decode("utf-8")
            obj = json.loads(text)
            if isinstance(obj, dict):
                msgs = _DECODER.extract_messages(obj, "client" if direction == "out" else "server", None)
                if msgs:
                    return "|".join(m["name"] for m in msgs)
        except Exception:
            pass
    return "_raw"


def encode_raw(content: bytes) -> tuple[str, str | None]:
    try:
        return content.decode("utf-8"), None
    except UnicodeDecodeError:
        return base64.b64encode(content).decode("ascii"), "base64"


def iso(epoch: float) -> str:
    return dt.datetime.fromtimestamp(epoch, dt.timezone.utc).isoformat().replace("+00:00", "Z")


def ws_flows(path: Path) -> list[Any]:
    try:
        from mitmproxy import io as mitm_io
    except Exception as e:  # pragma: no cover - environment error, reported
        raise SystemExit(
            f"FAIL: mitmproxy is not importable ({e}); run with the interpreter that owns mitmdump")
    out = []
    with path.open("rb") as fh:
        reader = mitm_io.FlowReader(fh)
        for flow in reader.stream():
            if getattr(flow, "websocket", None) is not None:
                out.append(flow)
    return out


def redacted_url(url: str) -> str:
    """The URL with secret query values replaced by a marker; the only form the bundle keeps."""
    parts = urlsplit(url)
    if not parts.query:
        return url
    pairs = []
    for pair in parts.query.split("&"):
        key, sep, value = pair.partition("=")
        if sep and key.lower() in SECRET_QUERY_KEYS and value:
            pairs.append(f"{key}=<ticket:SECRET:{len(value)}>")
        else:
            pairs.append(pair)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "&".join(pairs), parts.fragment))


def connection_meta(flow: Any, connection_id: str) -> dict[str, Any]:
    req = flow.request
    parts = urlsplit(req.pretty_url)
    local = {
        "connection_id": connection_id,
        "host": parts.hostname,
        "port": parts.port,
        "path": parts.path,
        "query_keys": sorted({k for k, _ in parse_qsl(parts.query, keep_blank_values=True)}),
        "scheme": parts.scheme,
        "url": req.pretty_url,
        "url_redacted": redacted_url(req.pretty_url),
        "request_headers": dict(req.headers),
    }
    return local


def public_connection_meta(local: dict[str, Any]) -> dict[str, Any]:
    keep = ("connection_id", "host", "port", "path", "query_keys", "scheme", "url_redacted")
    return {k: local[k] for k in keep if local.get(k) is not None}


def export(flows_path: Path, out_path: Path, *, t0_epoch: float | None = None) -> dict[str, Any]:
    flows = ws_flows(flows_path)
    if not flows:
        raise SystemExit(f"FAIL: no WebSocket flows in {flows_path}")

    messages: list[dict[str, Any]] = []
    connections: list[dict[str, Any]] = []
    locals_: list[dict[str, Any]] = []
    for idx, flow in enumerate(flows, 1):
        cid = f"c{idx}"
        meta = connection_meta(flow, cid)
        ws = flow.websocket
        open_ts = ws.messages[0].timestamp if ws.messages else None
        if open_ts is None and flow.request.timestamp_start is not None:
            open_ts = flow.request.timestamp_start
        connections.append(public_connection_meta(meta) | {
            "frame_count": len(ws.messages),
            "opened_ts": open_ts,
            "closed_ts": getattr(ws, "timestamp_end", None),
            "close_code": getattr(ws, "close_code", None),
            "closed_by_client": getattr(ws, "closed_by_client", None),
        })
        locals_.append(meta)
        for seq, msg in enumerate(ws.messages):
            direction = "in" if msg.from_client else "out"
            content = msg.content if isinstance(msg.content, (bytes, bytearray)) else str(msg.content).encode()
            raw, encoding = encode_raw(bytes(content))
            messages.append({
                "seq": seq,
                "connection_id": cid,
                "dir": direction,
                "t_recv": msg.timestamp,
                "raw": raw,
                "type": frame_type(direction, bytes(content)),
                **({"raw_encoding": encoding} if encoding else {}),
            })

    if t0_epoch is None:
        stamps = [m["t_recv"] for m in messages if isinstance(m["t_recv"], (int, float))]
        stamps += [c["opened_ts"] for c in connections if isinstance(c["opened_ts"], (int, float))]
        if not stamps:
            raise SystemExit("FAIL: no timestamps in the flow file")
        t0 = min(stamps)
    else:
        t0 = float(t0_epoch)
    t0_wall = iso(t0)

    # Buffer, then write once: a partial frames.jsonl is not a valid bundle.
    rows: list[dict[str, Any]] = [{
        "kind": "session_header",
        "schema": "frames-v1",
        "t0_epoch": t0,
        "t0_wall": t0_wall,
        "clock_source": CLOCK_SOURCE,
        "exporter": EXPORTER,
        "exporter_build": exporter_build(),
        "connections": [public_connection_meta(c) | {
            "frame_count": c["frame_count"],
            "opened_t_recv": round((c["opened_ts"] - t0), 6) if isinstance(c["opened_ts"], (int, float)) else None,
            "closed_t_recv": round((c["closed_ts"] - t0), 6) if isinstance(c["closed_ts"], (int, float)) else None,
        } for c in connections],
    }]
    # Interleave boundary records with the connection's frames in file order: an
    # open boundary must sit between the previous connection's last frame and this
    # one's first, which is the invariant the per-connection validator keys on.
    for c in connections:
        opened = (c["opened_ts"] - t0) if isinstance(c["opened_ts"], (int, float)) else None
        rows.append({
            "kind": "connection_boundary",
            "connection_id": c["connection_id"],
            "event": "open",
            "t_recv": round(opened, 6) if opened is not None else None,
            "t_wall": iso(c["opened_ts"]) if isinstance(c["opened_ts"], (int, float)) else None,
            "host": c["host"],
            "path": c["path"],
            "query_keys": c["query_keys"],
        })
        for m in (m for m in messages if m["connection_id"] == c["connection_id"]):
            rows.append({
                **m,
                "t_recv": round(m["t_recv"] - t0, 6),
            })
        if c["closed_ts"] is None and c["close_code"] is None and c["closed_by_client"] is None:
            continue
        rows.append({
            "kind": "connection_boundary",
            "connection_id": c["connection_id"],
            "event": "close",
            "t_recv": round(c["closed_ts"] - t0, 6) if isinstance(c["closed_ts"], (int, float)) else None,
            "t_wall": iso(c["closed_ts"]) if isinstance(c["closed_ts"], (int, float)) else None,
            "close_code": c["close_code"],
            "closed_by_client": c["closed_by_client"],
        })

    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(out_path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False, sort_keys=False) + "\n")
    os.replace(tmp, out_path)

    return {
        "out": str(out_path),
        "t0_wall": t0_wall,
        "clock_source": CLOCK_SOURCE,
        "connections": [{k: v for k, v in c.items() if k not in ("opened_ts", "closed_ts")}
                        for c in connections],
        "frames": len(messages),
        "local": locals_,
    }


def update_meta(meta_path: Path, result: dict[str, Any]) -> None:
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        meta = {}
    meta["t0_wall"] = result["t0_wall"]
    meta["clock_source"] = result["clock_source"]
    meta["frames_export"] = {
        "exporter": EXPORTER,
        "exporter_build": exporter_build(),
        "connections": [
            {k: c[k] for k in ("connection_id", "host", "path", "query_keys",
                               "url_redacted", "frame_count") if k in c}
            for c in result["connections"]
        ],
        "frames": result["frames"],
    }
    tmp = meta_path.with_suffix(meta_path.suffix + ".tmp")
    tmp.write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, meta_path)


def _secret_values(url: str) -> dict[str, str]:
    parts = urlsplit(url)
    out: dict[str, str] = {}
    for k, v in parse_qsl(parts.query, keep_blank_values=True):
        if k.lower() in SECRET_QUERY_KEYS and v:
            out[k.lower()] = v
    return out


def write_local(path: Path, result: dict[str, Any]) -> None:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        doc = {}
    doc["t0_wall"] = result["t0_wall"]
    doc["connections"] = result["local"]
    # ingest_session needs the bare secret to prove it scrubbed something; keep it only
    # here, next to the full URLs, and merge rather than clobber what the supervisor wrote.
    for c in result["local"]:
        for k, v in _secret_values(c.get("url") or "").items():
            doc.setdefault("ticket" if k == "ticket" else k, v)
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
    ap.add_argument("--flows", required=True, type=Path, help="mitmproxy flow file (flows.mitm)")
    ap.add_argument("--out", required=True, type=Path, help="frames.jsonl output path")
    ap.add_argument("--meta", type=Path, default=None, help="meta.json to stamp with t0_wall/clock_source")
    ap.add_argument("--local-out", type=Path, default=None, help="session.local.json with full URLs (gitignored)")
    ap.add_argument("--t0-epoch", type=float, default=None, help="override t0 (default: first WS message)")
    args = ap.parse_args()

    if not args.flows.exists():
        print(f"FAIL: missing flow file: {args.flows}", file=sys.stderr)
        return 1
    result = export(args.flows, args.out, t0_epoch=args.t0_epoch)
    if args.meta:
        update_meta(args.meta, result)
    if args.local_out:
        write_local(args.local_out, result)

    print(json.dumps({
        "out": result["out"],
        "frames": result["frames"],
        "t0_wall": result["t0_wall"],
        "clock_source": result["clock_source"],
        "connections": [
            {"connection_id": c["connection_id"], "frame_count": c["frame_count"],
             "host": c["host"], "query_keys": c["query_keys"]}
            for c in result["connections"]
        ],
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
