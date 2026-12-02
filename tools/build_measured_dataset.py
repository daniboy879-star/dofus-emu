#!/usr/bin/env python3
"""Build measured train/val dataset from raw measured JSONL records.

Minimal Gate 4 compatible builder:
- reads --raw (JSONL file or directory containing *.jsonl)
- writes train.jsonl and val.jsonl to --out-dir
- normalizes required fields for tools/verify_corpus.py measured lane
- splits by (map,tool) bucket to avoid train/val straddling
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "dofus-network"))

from agent.verifier import verdict_to_label  # noqa: E402


VOLATILE_KEYS = {"ts", "timestamp", "session", "session_id", "wall_time", "t_recv", "t_dispatch"}


def canonical_record(record: dict[str, Any]) -> dict[str, Any]:
    def norm(v: Any) -> Any:
        if isinstance(v, float):
            return round(v, 6)
        if isinstance(v, dict):
            return {k: norm(val) for k, val in v.items() if k not in VOLATILE_KEYS}
        if isinstance(v, list):
            return [norm(x) for x in v]
        return v

    return norm(record)


def content_id(record: dict[str, Any]) -> str:
    canon = canonical_record(record)
    payload = json.dumps(canon, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:16]


def load_raw(path: Path) -> list[dict[str, Any]]:
    files: list[Path]
    if path.is_dir():
        files = sorted(path.glob("*.jsonl"))
    else:
        files = [path]
    records: list[dict[str, Any]] = []
    for fp in files:
        with fp.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    records.append(json.loads(line))
    return records


def normalize(rec: dict[str, Any]) -> dict[str, Any]:
    out = dict(rec)
    out.setdefault("provenance", "measured")
    # id
    if not out.get("id"):
        out["id"] = out.get("decision_id") or content_id(out)
    # build
    build = out.get("build") or (out.get("meta") or {}).get("build") or (out.get("meta") or {}).get("clientBuildVersion")
    if build:
        out["build"] = build
    # verdict -> training label, via the one table in agent/verifier.py. Without this
    # the raw rule verdicts (`advanced`/`noop`/`failed`/`blocked`) reached the corpus,
    # where only `moved`/`world_changed` count as positive: every failed row silently
    # became a negative instead of a labelled hard negative.
    verdict = out.get("verdict") if isinstance(out.get("verdict"), dict) else out.get("verifier_verdict", out.get("verdict"))
    if isinstance(verdict, dict):
        # Preserve measured-decision-v1 verdict provenance; never replace it with
        # the bare training label or verifier_build/path silently disappears.
        v = dict(verdict)
        raw_label = v.get("label") or out.get("verifier_verdict") or "no_change"
        mapped = verdict_to_label(raw_label)
        v["label"] = mapped["label"]
        if not v.get("failure_class") and mapped.get("failure_class"):
            v["failure_class"] = mapped["failure_class"]
        if not v.get("failure_class"):
            v["failure_class"] = "none"
        out["verdict"] = v
        out["verifier_verdict"] = mapped["label"]
        out.setdefault("failure_class", v["failure_class"])
    elif verdict is not None:
        mapped = verdict_to_label(verdict)
        out["verifier_verdict"] = mapped["label"]
        out["verdict"] = mapped["label"]
        if mapped["failure_class"]:
            out.setdefault("failure_class", mapped["failure_class"])
        if not out.get("failure_class"):
            out["failure_class"] = "none"
    # pre/pre_vector
    pre = out.get("pre") or out.get("precondition_vector") or out.get("pre_vector")
    if pre is None and isinstance(out.get("candidate"), dict):
        pre = out["candidate"].get("pre") or out["candidate"].get("pre_vector")
    if pre is not None:
        out["pre"] = pre
        out["pre_vector"] = pre
        if isinstance(out.get("candidate"), dict):
            out["candidate"].setdefault("pre", pre)
            out["candidate"].setdefault("pre_vector", pre)
    # candidate/tool/map
    cand = out.get("candidate") if isinstance(out.get("candidate"), dict) else {}
    decision = out.get("decision") if isinstance(out.get("decision"), dict) else {}
    tool = cand.get("tool") or decision.get("tool") or out.get("tool")
    if tool and not isinstance(out.get("candidate"), dict):
        out["candidate"] = {"tool": tool, "args": decision.get("args") or out.get("args", {})}
    elif tool:
        out["candidate"].setdefault("tool", tool)
        out["candidate"].setdefault("args", decision.get("args") or out.get("args", {}))
    state = out.get("state") if isinstance(out.get("state"), dict) else (out.get("obs") if isinstance(out.get("obs"), dict) else {})
    map_id = state.get("map_id") or out.get("map") or out.get("map_id")
    if map_id is not None:
        out.setdefault("state", {})
        if isinstance(out["state"], dict):
            out["state"].setdefault("map_id", map_id)
        out.setdefault("map", map_id)
    return out


def bucket_key(rec: dict[str, Any]) -> tuple[Any, Any]:
    state = rec.get("state") if isinstance(rec.get("state"), dict) else {}
    cand = rec.get("candidate") if isinstance(rec.get("candidate"), dict) else {}
    map_id = state.get("map_id") or rec.get("map") or rec.get("map_id")
    tool = cand.get("tool") or rec.get("tool")
    return (map_id, tool)


def split(records: list[dict[str, Any]], val_ratio: float, seed: int) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    buckets: dict[tuple[Any, Any], list[dict[str, Any]]] = defaultdict(list)
    for r in records:
        buckets[bucket_key(r)].append(r)
    keys = list(buckets.keys())
    rng = random.Random(seed)
    rng.shuffle(keys)
    total = len(records)
    target_val = int(round(total * val_ratio))
    val: list[dict[str, Any]] = []
    train: list[dict[str, Any]] = []
    val_count = 0
    # assign whole buckets
    for k in keys:
        b = buckets[k]
        if val_count < target_val:
            val.extend(b)
            val_count += len(b)
        else:
            train.extend(b)
    # if we overshot badly or undershot (small dataset), rebalance by moving whole buckets
    # ensure both sides non-empty when possible
    if not train and val:
        train.append(val.pop())
    if not val and train:
        val.append(train.pop())
    return train, val


def write_jsonl(path: Path, records: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for r in records:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="Build measured train/val JSONL dataset from raw records.")
    parser.add_argument("--raw", required=True, type=Path, help="Raw JSONL file or directory containing *.jsonl")
    parser.add_argument("--out-dir", required=True, type=Path, help="Output directory for train.jsonl/val.jsonl")
    parser.add_argument("--val-ratio", type=float, default=0.2, help="Validation ratio (default: 0.2)")
    parser.add_argument("--seed", type=int, default=0, help="Shuffle seed for bucket split")
    args = parser.parse_args()

    raw_records = load_raw(args.raw)
    records = [normalize(r) for r in raw_records]
    # dedupe by id preserving first
    seen = set()
    deduped = []
    for r in records:
        rid = r.get("id") or content_id(r)
        r["id"] = rid
        if rid in seen:
            continue
        seen.add(rid)
        deduped.append(r)

    train, val = split(deduped, args.val_ratio, args.seed)
    write_jsonl(args.out_dir / "train.jsonl", train)
    write_jsonl(args.out_dir / "val.jsonl", val)
    print(json.dumps({
        "status": "OK",
        "raw_records": len(raw_records),
        "deduped_records": len(deduped),
        "train": len(train),
        "val": len(val),
        "out_dir": str(args.out_dir),
    }, indent=2))


if __name__ == "__main__":
    main()
