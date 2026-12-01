#!/usr/bin/env python3
"""Phase 2e — Corpus provenance, id collision, bucket coverage, and split verifier."""
from __future__ import annotations

from collections import Counter, defaultdict
import hashlib
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HARVEST = ROOT / "harvest" / "transitions.jsonl"
TRAIN = ROOT / "corpus" / "generated" / "train.jsonl"
VAL = ROOT / "corpus" / "generated" / "val.jsonl"
CAPABILITIES = ROOT / "data" / "capabilities.json"
SCHEMA = ROOT / "agent" / "schema.py"

VOLATILE_KEYS = {"ts", "timestamp", "session", "session_id", "wall_time", "t_recv", "t_dispatch"}


def canonical_record(record: dict) -> dict:
    """Exclude volatile fields; normalize floats; keep label-bearing subset."""
    def norm(v):
        if isinstance(v, float):
            return round(v, 6)
        if isinstance(v, dict):
            return {k: norm(val) for k, val in v.items() if k not in VOLATILE_KEYS}
        if isinstance(v, list):
            return [norm(x) for x in v]
        return v
    return norm(record)


def content_id(record: dict) -> str:
    canon = canonical_record(record)
    payload = json.dumps(canon, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:16]


def load_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def load_allowed_tools() -> set[str] | None:
    if CAPABILITIES.exists():
        try:
            obj = json.loads(CAPABILITIES.read_text())
            if isinstance(obj, dict) and "tools" in obj:
                tools = obj["tools"]
                if isinstance(tools, dict):
                    return set(tools.keys())
                if isinstance(tools, list):
                    return {t.get("name") or t.get("tool") for t in tools if isinstance(t, dict)}
            if isinstance(obj, list):
                return {t.get("name") or t.get("tool") for t in obj if isinstance(t, dict)}
        except Exception:
            return None
    return None


def verify_lane(records: list[dict], lane: str, allowed_tools: set[str] | None) -> dict:
    errors = []
    warnings = []
    ids = {}
    map_tool = set()
    verdict_enum = {"world_changed", "no_change", "rejected", "timeout", "moved"}
    pair_labels = Counter()
    provenance_counts = Counter()
    a_wins = 0
    a_total = 0

    for r in records:
        prov = r.get("provenance", lane)
        provenance_counts[prov] += 1
        if r.get("provenance") is not None and prov != lane:
            errors.append(f"lane {lane}: record {r.get('id') or r.get('decision',{}).get('decision_id')} has provenance={prov}")

        rid = r.get("id") or (r.get("decision") or {}).get("decision_id") or content_id(r)
        if rid in ids and ids[rid] != canonical_record(r):
            errors.append(f"ID collision on {rid}")
        ids[rid] = canonical_record(r)

        # measured-decision-v1 shape
        if r.get("schema") == "measured-decision-v1" or isinstance(r.get("verdict"), dict):
            verdict_obj = r.get("verdict") if isinstance(r.get("verdict"), dict) else {}
            label = verdict_obj.get("label", r.get("label"))
            if label not in {"moved", "no_change"}:
                errors.append(f"bad verdict label {label!r}: {rid}")
            if not verdict_obj.get("verifier_build"):
                errors.append(f"missing verdict.verifier_build: {rid}")
            if r.get("obs") is None:
                errors.append(f"obs non-null required: {rid}")
            candidates = r.get("candidates")
            if not isinstance(candidates, list):
                errors.append(f"candidates must be list: {rid}")
                candidates = []
            for ci, c in enumerate(candidates):
                if not isinstance(c, dict) or "pre_vector" not in c:
                    errors.append(f"candidate[{ci}] missing pre_vector: {rid}")
            tool = (r.get("decision") or {}).get("tool") or r.get("tool")
            map_id = ((r.get("obs") or {}).get("map_id")
                      or (r.get("state") or {}).get("map_id")
                      or r.get("map"))
            build = r.get("build") or (r.get("meta") or {}).get("build") or (r.get("meta") or {}).get("clientBuildVersion")
            if not build:
                errors.append(f"missing build: {rid}")
        else:
            build = r.get("build")
            if not build:
                errors.append(f"missing build: {rid}")
            verdict = r.get("verifier_verdict", r.get("verdict"))
            if verdict not in verdict_enum:
                errors.append(f"bad verdict {verdict}: {rid}")
            pre = r.get("pre") or r.get("preconditions") or r.get("precondition_vector") or r.get("pre_vector")
            if pre is None:
                errors.append(f"missing precondition vector: {rid}")
            cand = r.get("candidate") or {}
            tool = cand.get("tool") or r.get("tool")
            map_id = (r.get("state") or {}).get("map_id") or r.get("map")

        if allowed_tools is not None and tool not in allowed_tools:
            errors.append(f"unregistered tool {tool}: {rid}")
        if map_id is not None and tool is not None:
            map_tool.add((map_id, tool))
        if "a_wins" in r:
            a_total += 1
            if r["a_wins"]:
                a_wins += 1
        if "label" in r:
            pair_labels[r["label"]] += 1
        vlabel = (r.get("verdict") or {}).get("label") if isinstance(r.get("verdict"), dict) else None
        if vlabel:
            pair_labels[vlabel] += 1

    a_wins_rate = (a_wins / a_total) if a_total else None
    if a_wins_rate is not None and a_wins_rate == 1.0:
        msg = f"a_wins == 100% on lane {lane} (n={a_total})"
        if lane == "measured":
            errors.append(msg + " - gate failure on measured lane")
        else:
            warnings.append(msg + " - warning on generated lane")

    return {
        "lane": lane,
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
        "records": len(records),
        "distinct_map_tool_buckets": len(map_tool),
        "provenance_counts": dict(provenance_counts),
        "pair_labels": dict(pair_labels),
        "a_wins_rate": a_wins_rate,
    }


def verify_split(train: list[dict], val: list[dict]) -> dict:
    errors = []
    train_ids = {r.get("id") or content_id(r) for r in train}
    val_ids = {r.get("id") or content_id(r) for r in val}
    inter = train_ids & val_ids
    if inter:
        errors.append(f"train/val id collision: {len(inter)} ids")
    # no (map,tool) bucket straddling split
    def buckets(recs):
        b = defaultdict(set)
        for r in recs:
            map_id = (r.get("state") or {}).get("map_id") or r.get("map")
            tool = (r.get("candidate") or {}).get("tool") or r.get("tool")
            rid = r.get("id") or content_id(r)
            if map_id is not None and tool is not None:
                b[(map_id, tool)].add(rid)
        return b
    tb, vb = buckets(train), buckets(val)
    straddle = set(tb.keys()) & set(vb.keys())
    if straddle:
        errors.append(f"(map,tool) buckets straddle train/val: {len(straddle)}")
    total = len(train) + len(val)
    val_pct = 100.0 * len(val) / total if total else 0.0
    if total and not (18.0 <= val_pct <= 22.0):
        errors.append(f"val split {val_pct:.1f}% outside 20% +/- 2%")
    return {"ok": not errors, "errors": errors, "val_pct": round(val_pct, 2), "straddling_buckets": len(straddle)}


def main():
    import argparse

    parser = argparse.ArgumentParser(description="Verify corpus provenance, shape, and split invariants.")
    parser.add_argument("--lane", choices=["measured", "generated", "all"], default="all",
                        help="Which lane to verify (default: all).")
    parser.add_argument("--records", nargs="+", type=Path, default=None,
                        help="Explicit JSONL records file(s) to verify for the selected lane.")
    parser.add_argument("--harvest", type=Path, default=HARVEST, help="Measured/harvest JSONL path.")
    parser.add_argument("--train", type=Path, default=TRAIN, help="Generated train JSONL path.")
    parser.add_argument("--val", type=Path, default=VAL, help="Generated val JSONL path.")
    args = parser.parse_args()

    allowed_tools = load_allowed_tools()
    reports = []

    if args.lane in ("measured", "all"):
        if args.records and args.lane == "measured":
            measured_records = []
            for p in args.records:
                measured_records.extend(load_jsonl(p))
        else:
            measured_records = load_jsonl(args.harvest)
        if measured_records:
            reports.append(verify_lane(measured_records, "measured", allowed_tools))
        elif args.lane == "measured":
            print(json.dumps({"status": "NO_DATA", "errors": [f"no measured records found: {args.records or [str(args.harvest)]}"]}, indent=2))
            sys.exit(1)

    if args.lane in ("generated", "all"):
        if args.records and args.lane == "generated":
            gen_records = []
            for p in args.records:
                gen_records.extend(load_jsonl(p))
            if gen_records:
                reports.append(verify_lane(gen_records, "generated", allowed_tools))
            else:
                print(json.dumps({"status": "NO_DATA", "errors": [f"no generated records found: {args.records}"]}, indent=2))
                sys.exit(1)
        else:
            train = load_jsonl(args.train)
            val = load_jsonl(args.val)
            if train or val:
                gen = train + val
                reports.append(verify_lane(gen, "generated", allowed_tools))
                reports.append(verify_split(train, val))
            elif args.lane == "generated":
                print(json.dumps({"status": "NO_DATA", "errors": ["no generated corpus files found"]}, indent=2))
                sys.exit(1)

    if not reports:
        print(json.dumps({"status": "NO_DATA", "errors": ["no corpus files found"]}, indent=2))
        sys.exit(1)

    ok = all(r.get("ok") for r in reports)
    out = {"status": "PASS" if ok else "FAIL", "reports": reports}
    print(json.dumps(out, indent=2, ensure_ascii=False))
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
