#!/usr/bin/env python3
"""Disambiguate a degenerate legal_only AUC. Run before trusting any ranker."""
import json, math, sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def ent(p):
    if p <= 0 or p >= 1:
        return 0.0
    return -(p * math.log2(p) + (1 - p) * math.log2(1 - p))


def is_legal_rec(r):
    if "is_legal" in r:
        return bool(r["is_legal"])
    pre = r.get("pre_vector", r.get("pre", {}))
    return all(pre.values()) if isinstance(pre, dict) and pre else False


def is_moved_rec(r):
    v = r.get("verifier_verdict", r.get("verdict"))
    return v in ("world_changed", "moved")


def main(path):
    per = defaultdict(lambda: [0, 0])
    rows = []
    for line in Path(path).read_text().splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        rows.append(r)
        # candidate-level if candidates carry verdict
        cands = r.get("candidates", [])
        cand_labeled = any("verdict" in c or "is_legal" in c for c in cands)
        if cand_labeled:
            for c in cands:
                if not c.get("is_legal", c.get("legal", False)):
                    continue
                t = c.get("tool", "unknown")
                per[t][0] += 1
                per[t][1] += 1 if c.get("verdict") == "moved" or c.get("verifier_verdict") == "world_changed" else 0
        else:
            # record-level
            if not is_legal_rec(r):
                continue
            t = r.get("tool", (r.get("candidate") or {}).get("tool", "unknown"))
            per[t][0] += 1
            per[t][1] += 1 if is_moved_rec(r) else 0

    tot_l = tot_m = 0
    print(f"{'tool':<16}{'legal':>7}{'moved':>7}{'rate':>8}{'H':>7}")
    for t, (n, m) in sorted(per.items()):
        tot_l += n
        tot_m += m
        p = m / n if n else 0.0
        print(f"{t:<16}{n:>7}{m:>7}{p:>8.3f}{ent(p):>7.3f}")
    if not tot_l:
        print("no legal candidates")
        return 1
    p = tot_m / tot_l
    print(f"{'ALL':<16}{tot_l:>7}{tot_m:>7}{p:>8.3f}{ent(p):>7.3f}")

    if tot_m in (0, tot_l):
        print(f"\nDEGENERATE: label constant ({tot_m}/{tot_l}). Generator must emit legal-but-no-change.")
        return 2
    if ent(p) < 0.3:
        print("\nLOW ENTROPY: thin ranking signal, expect AUC near 0.5-0.6.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else ROOT / "corpus/generated/val.jsonl"))
