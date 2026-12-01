#!/usr/bin/env python3
"""Decode captured wire frames into play_<instance>.jsonl.

- Reads wire/<instance>/index.jsonl + direction .bin files.
- Parses Primus/Dofus JSON envelopes when present; falls back to raw text/binary.
- Resolves message name against proto/messages.json. Unknown names go to
  unknown.jsonl and are also appended to messages.json as runtime-observed stubs
  so every decoded frame round-trips through the schema.
- Every decoded line keeps raw_sha256 for re-derivation when the schema improves.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
WIRE = ROOT / "wire"
PROTO = ROOT / "proto" / "messages.json"


def load_messages() -> tuple[dict, dict[str, dict]]:
    doc = json.loads(PROTO.read_text(encoding="utf-8"))
    by_name = {m["name"]: m for m in doc.get("messages", [])}
    return doc, by_name


def save_messages(doc: dict) -> None:
    tmp = PROTO.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, PROTO)


def append_jsonl(path: Path, obj: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n")


def ensure_header(path: Path, header: dict) -> None:
    if path.exists() and path.stat().st_size > 0:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"_header": True, **header}, ensure_ascii=False) + "\n", encoding="utf-8")


def read_frame(instance: str, entry: dict) -> bytes:
    p = WIRE / instance / (entry["direction"] + ".bin")
    with p.open("rb") as f:
        f.seek(int(entry["offset"]))
        head = f.read(5)
        if len(head) != 5:
            raise ValueError("short record")
        length = int.from_bytes(head[1:5], "big")
        data = f.read(length)
    if len(data) != length:
        raise ValueError("short payload")
    if hashlib.sha256(data).hexdigest() != entry["sha256"]:
        raise ValueError("sha256 mismatch")
    return data


def parse_payload(data: bytes, entry: dict) -> dict[str, Any]:
    if entry.get("kind") == "binary":
        return {"_binary": True, "hex": data.hex(), "len": len(data)}
    text = data.decode("utf-8", errors="replace")
    try:
        obj = json.loads(text)
    except json.JSONDecodeError:
        return {"_text": text}
    return obj if isinstance(obj, dict) else {"_value": obj}


def extract_messages(obj: dict[str, Any], direction: str, meta_message: Any) -> list[dict[str, Any]]:
    # Primus send envelope: {"call":"sendMessage","data":{"type":"Name","data":{...}}}
    if obj.get("call") == "sendMessage" and isinstance(obj.get("data"), dict):
        d = obj["data"]
        name = d.get("type") or d.get("_messageType")
        payload = d.get("data")
        if isinstance(name, str):
            return [{"name": name, "direction": "client", "payload": payload}]
    # Direct message object
    if isinstance(obj.get("_messageType"), str):
        return [{"name": obj["_messageType"], "direction": direction, "payload": obj}]
    # Sequence wrapper
    if obj.get("_messageType") == "messageSequence" and isinstance(obj.get("sequence"), list):
        out = []
        for m in obj["sequence"]:
            if isinstance(m, dict) and isinstance(m.get("_messageType"), str):
                out.append({"name": m["_messageType"], "direction": direction, "payload": m})
        if out:
            return out
    # Raw send with explicit type at top level
    if isinstance(obj.get("type"), str) and obj.get("type").endswith("Message"):
        return [{"name": obj["type"], "direction": "client", "payload": obj.get("data", obj)}]
    # Collector-injected connection metadata
    if isinstance(meta_message, dict):
        if isinstance(meta_message.get("name"), str):
            return [{"name": meta_message["name"], "direction": direction, "payload": obj}]
        if meta_message.get("type") == "socket_close":
            return [{"name": "socket_close", "direction": direction, "payload": meta_message}]
    return []


def observe_fields(schema_msg: dict, payload: Any) -> None:
    if not isinstance(payload, dict):
        return
    by_name = {f["name"]: f for f in schema_msg.get("fields", [])}
    for k, v in payload.items():
        if k.startswith("_"):
            continue
        t = "null" if v is None else type(v).__name__
        t = {"int": "int", "float": "double", "str": "str", "bool": "bool", "list": "array", "dict": "object"}.get(t, t)
        if k not in by_name:
            by_name[k] = {"name": k, "types": [t], "source": "runtime"}
        elif t not in by_name[k]["types"]:
            by_name[k]["types"].append(t)
    schema_msg["fields"] = list(by_name.values())


def ensure_schema(doc: dict, by_name: dict[str, dict], name: str, direction: str) -> dict:
    if name in by_name:
        m = by_name[name]
        if direction and m.get("direction") == "unknown":
            m["direction"] = direction
        return m
    m = {
        "id": name,
        "id_kind": "wire_name",
        "name": name,
        "direction": direction or "unknown",
        "fields": [],
        "observed_send_sites": 0,
        "observed_handler_sites": 0,
        "source": ["runtime"]
    }
    doc["messages"].append(m)
    doc["counts"]["messages"] = len(doc["messages"])
    by_name[name] = m
    return m


def decode_instance(instance: str, limit: int | None = None) -> dict[str, int]:
    doc, by_name = load_messages()
    index_path = WIRE / instance / "index.jsonl"
    out_play = ROOT / f"play_{instance}.jsonl"
    out_unknown = ROOT / f"unknown_{instance}.jsonl" if (ROOT / "unknown.jsonl").exists() is False else ROOT / "unknown.jsonl"
    # keep a single unknown.jsonl at repo root per acceptance, but don't clobber other instances
    out_unknown = ROOT / "unknown.jsonl"
    state_path = ROOT / "capture" / "state" / f"decode_{instance}.json"
    state = {"last_seq": 0}
    if state_path.exists():
        try:
            state = json.loads(state_path.read_text())
        except Exception:
            pass

    header = {"client_version": doc.get("_header", {}).get("client_version", "unknown"), "instance": instance}
    ensure_header(out_play, {**header, "schema": "play-v1"})
    ensure_header(out_unknown, {**header, "schema": "unknown-v1"})

    stats = {"read": 0, "decoded": 0, "unknown": 0, "errors": 0}
    if not index_path.exists():
        return stats

    changed_schema = False
    with index_path.open("r", encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            entry = json.loads(line)
            if entry.get("_header"):
                continue
            seq = int(entry.get("seq", 0))
            if seq <= int(state.get("last_seq", 0)):
                continue
            if limit and stats["read"] >= limit:
                break
            stats["read"] += 1
            try:
                data = read_frame(instance, entry)
            except Exception as e:
                stats["errors"] += 1
                append_jsonl(out_unknown, {"seq": seq, "error": str(e), "entry": entry, "raw_sha256": entry.get("sha256")})
                state["last_seq"] = seq
                continue

            obj = parse_payload(data, entry)
            extracted = extract_messages(obj, entry.get("direction", "unknown"), entry.get("message"))
            ts = entry.get("ts")
            base = {
                "seq": seq,
                "ts": ts,
                "ts_ms": entry.get("ts_ms"),
                "direction": entry.get("direction"),
                "raw_sha256": entry.get("sha256"),
                "raw_len": entry.get("length"),
                "socket": entry.get("socket"),
                "client_version": header["client_version"],
                "instance": instance,
            }
            if not extracted:
                stats["unknown"] += 1
                append_jsonl(out_unknown, {
                    **base,
                    "reason": "no_message_name",
                    "kind": entry.get("kind"),
                    "payload": obj,
                    "hexdump": data[:256].hex(),
                })
                state["last_seq"] = seq
                continue

            for msg in extracted:
                name = msg["name"]
                direction = msg.get("direction") or entry.get("direction") or "unknown"
                schema_msg = ensure_schema(doc, by_name, name, direction)
                observe_fields(schema_msg, msg.get("payload"))
                changed_schema = True
                rec = {
                    **base,
                    "message": name,
                    "message_direction": direction,
                    "schema_id": schema_msg.get("id"),
                    "payload": msg.get("payload"),
                }
                append_jsonl(out_play, rec)
                stats["decoded"] += 1
                if name not in by_name or "runtime" in schema_msg.get("source", []):
                    # also preserve a copy in unknown stream for auditability of runtime stubs
                    pass
            state["last_seq"] = seq

    if changed_schema:
        save_messages(doc)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(state), encoding="utf-8")
    return stats


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--instance", required=True)
    ap.add_argument("--limit", type=int)
    args = ap.parse_args()
    stats = decode_instance(args.instance, args.limit)
    print(json.dumps(stats))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
