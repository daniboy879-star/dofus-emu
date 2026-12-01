#!/usr/bin/env python3
"""Can this corpus train a ranker at all? Needs >=2 legal candidates per record/decision."""
import json, sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main(path, min_multi=0.40):
    hist = Counter()
    n = 0
    groups = defaultdict(list)
    for line in Path(path).read_text().splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        did = r.get("decision_id") or r.get("id")
        groups[did].append(r)
    for did, rs in groups.items():
        n += 1
        # if rows are flattened candidates, count legal rows in group
        if len(rs) == 1 and "candidates" in rs[0]:
            cands = rs[0].get("candidates", [])
            hist[sum(1 for c in cands if c.get("is_legal", c.get("legal", False)))] += 1
        else:
            hist[sum(1 for r in rs if r.get("is_legal", r.get("candidate",{}).get("is_legal", r.get("legal", False))))] += 1
    if not n:
        print("empty"); return 1
    multi = sum(v for k, v in hist.items() if k >= 2)
    print(f"records={n}")
    for k in sorted(hist):
        print(f"  {k} legal: {hist[k]:>4}  {hist[k]/n:6.1%}")
    print(f"multi_legal={multi}/{n} = {multi/n:.3f} (need >= {min_multi:.2f})")
    if multi / n < min_multi:
        print("FAIL: corpus is classification-only, ranking is untrainable")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else ROOT / "corpus/generated/val.jsonl"))
