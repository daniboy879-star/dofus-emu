#!/usr/bin/env python3
"""Hard-negative miner for corpus/measured/ with n>=10 and Wilson lower bound."""
import argparse
from collections import Counter
import json
import math
from pathlib import Path


def wilson_lower(k: int, n: int, z: float = 1.96) -> float:
    if n == 0:
        return 0.0
    p = k / n
    denom = 1.0 + z * z / n
    center = p + z * z / (2.0 * n)
    margin = z * math.sqrt((p * (1.0 - p) + z * z / (4.0 * n)) / n)
    return max(0.0, (center - margin) / denom)


def mine(records_path: Path, threshold: float = 0.70, min_n: int = 10) -> dict:
    hard_negs = []
    buckets = Counter()

    with records_path.open() as f:
        for line in f:
            if not line.strip():
                continue
            r = json.loads(line)
            prob = r.get("pred_prob", 0.0)
            verdict_obj = r.get("verdict") if isinstance(r.get("verdict"), dict) else {}
            verdict = verdict_obj.get("label", r.get("verifier_verdict", r.get("verdict")))
            if prob >= threshold and verdict not in ("world_changed", "moved"):
                tool = (r.get("decision") or {}).get("tool") or (r.get("candidate") or {}).get("tool") or r.get("tool")
                fclass = verdict_obj.get("failure_class", r.get("failure_class", "unclassified"))
                buckets[(tool, fclass)] += 1
                hard_negs.append(r)

    total = len(hard_negs)
    report = []
    for (tool, fclass), count in buckets.items():
        if count < min_n:
            continue
        share = count / max(total, 1)
        wlb = wilson_lower(count, total)
        recommendation = (
            "CODE FIX: tighten predicates.py or add relational feature"
            if wlb >= 0.30
            else "MODEL FIX: keep in measured training set and retrain"
        )
        report.append({
            "tool": tool,
            "failure_class": fclass,
            "count": count,
            "share": round(share, 3),
            "wilson_lower": round(wlb, 3),
            "recommendation": recommendation,
        })

    report.sort(key=lambda x: x["wilson_lower"], reverse=True)
    return {
        "threshold": threshold,
        "min_n": min_n,
        "total_hard_negatives": total,
        "top_buckets": report,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("records", type=Path)
    parser.add_argument("--threshold", type=float, default=0.70)
    parser.add_argument("--min-n", type=int, default=10)
    args = parser.parse_args()
    print(json.dumps(mine(args.records, args.threshold, args.min_n), indent=2))


if __name__ == "__main__":
    main()
