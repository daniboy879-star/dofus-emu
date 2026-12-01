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


def read_frame(instance: str, entry: dict) -> bytes:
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
    return data


def frames(instance: str) -> Iterator[tuple[dict, bytes]]:
    for entry in read_index(instance):
        try:
            yield entry, read_frame(instance, entry)
        except ValueError as e:
            print(f"[wire_read] skipping: {e}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--instance", required=True)
    ap.add_argument("--limit", type=int, default=20)
    ap.add_argument("--hex", action="store_true")
    args = ap.parse_args()
    n = 0
    for entry, data in frames(args.instance):
        print(f"{entry['seq']:6d} {entry['direction']:6s} {entry['ts']} {entry['sha256'][:12]} {len(data):6d} {data[:160]!r}")
        if args.hex:
            print(data.hex())
        n += 1
        if n >= args.limit:
            break
    print(f"read {n} frames")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
