#!/usr/bin/env python3
"""Read frames back out of the append-only wire files.

The JSONL index is the authority; the .bin files hold length-prefixed records.
Every record is verified against the sha256 in the index, so a truncated tail
after a kill -9 is ignored rather than decoded as a frame.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Iterator

ROOT = Path(__file__).resolve().parent.parent


def read_index(instance: str) -> Iterator[dict]:
    p = ROOT / "wire" / instance / "index.jsonl"
    if not p.exists():
        return
    with p.open("r", encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            row = json.loads(line)
            if row.get("_header"):
                continue
            yield row


# kind byte semantics (measured; see proto/framing.md + tools/test_export_wire.py)
KIND_TEXT = 1
KIND_BINARY = 2


def read_record(instance: str, entry: dict) -> tuple[int, bytes]:
    """Return (kind_byte, payload). kind byte: 1=text, 2=binary."""
    direction = entry["direction"]
    p = ROOT / "wire" / instance / (direction + ".bin")
    with p.open("rb") as f:
        f.seek(int(entry["offset"]))
        head = f.read(5)
        if len(head) != 5:
            raise ValueError(f"short record header at {entry['offset']} in {p}")
        kind = head[0]
        length = int.from_bytes(head[1:5], "big")
        data = f.read(length)
    if len(data) != length:
        raise ValueError(f"short payload at {entry['offset']} in {p}")
    if hashlib.sha256(data).hexdigest() != entry["sha256"]:
        raise ValueError(f"sha256 mismatch at {entry['offset']} in {p}")
    # kind byte is no longer silently discarded; cross-check vs index `kind`.
    idx_kind = entry.get("kind")
    if idx_kind == "binary" and kind != KIND_BINARY:
        raise ValueError(f"kind byte {kind} != binary index at {entry['offset']} in {p}")
    if idx_kind == "text" and kind not in (KIND_TEXT,):
        raise ValueError(f"kind byte {kind} != text index at {entry['offset']} in {p}")
    return kind, data


def read_frame(instance: str, entry: dict) -> bytes:
    """Backwards-compatible: payload only."""
    return read_record(instance, entry)[1]


def frames(instance: str) -> Iterator[tuple[dict, bytes]]:
    for entry in read_index(instance):
        try:
            yield entry, read_record(instance, entry)[1]
        except ValueError as e:
            print(f"[wire_read] skipping: {e}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--instance", required=True)
    ap.add_argument("--limit", type=int, default=20)
    ap.add_argument("--hex", action="store_true")
    ap.add_argument("--require-real", action="store_true",
                    help="M1a-2: fail unless real (synthetic=false) captures exist; replay only real fixtures.")
    ap.add_argument("--synthetic", choices=["any", "only", "exclude"], default="any",
                    help="filter by fixture provenance")
    args = ap.parse_args()

    # M1a-2 provenance gate
    wire_dir = ROOT / "wire" / args.instance
    idx_path = wire_dir / "index.jsonl"
    rows = []
    if idx_path.exists():
        for line in idx_path.open(encoding="utf-8"):
            if line.strip():
                try:
                    r = json.loads(line)
                    if not r.get("_header"):
                        rows.append(r)
                except json.JSONDecodeError:
                    pass
    real_rows = [r for r in rows if r.get("synthetic") is False]
    if args.require_real:
        if not real_rows:
            print(f"[wire_read] --require-real: no real (synthetic=false) frames in {wire_dir}", flush=True)
            return 3
    if args.synthetic != "any":
        want_synth = (args.synthetic == "only")
        rows = [r for r in rows if bool(r.get("synthetic")) == want_synth]
    n = 0
    selected = None
    if args.synthetic != "any":
        want_synth = (args.synthetic == "only")
        selected = {id(r) for r in rows if bool(r.get("synthetic")) == want_synth}
        keys = {(r.get("direction"), r.get("offset"), r.get("seq")) for r in rows if bool(r.get("synthetic")) == want_synth}
    else:
        keys = None
    real_keys = {(r.get("direction"), r.get("offset"), r.get("seq")) for r in real_rows}
    for entry, data in frames(args.instance):
        if args.require_real and (entry.get("direction"), entry.get("offset"), entry.get("seq")) not in real_keys:
            continue
        if keys is not None and (entry.get("direction"), entry.get("offset"), entry.get("seq")) not in keys:
            continue
        print(f"{entry['seq']:6d} {entry['direction']:6s} {entry.get('kind','?'):7s} {entry['ts']} {entry['sha256'][:12]} {len(data):6d} {data[:160]!r}")
        if args.hex:
            print(data.hex())
        n += 1
        if n >= args.limit:
            break
    print(f"read {n} frames")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
