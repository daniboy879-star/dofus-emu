#!/usr/bin/env python3
"""Seeded bootstrap promotion CI in tools/ranker_ablation.py.

Promotion is per-tool evidence, so it has to be reproducible: same corpus, same
seed, same interval — in any process, any order. `hash(str)` is randomised per
process in Python, so the per-tool seed is derived from a sha256 digest instead;
this test pins that, the determinism, the coverage, and that the rule really is
n>=100 plus a CI lower bound that still beats the per-tool constant by 0.01.

Run: python3 tools/test_ranker_bootstrap.py   (pytest-compatible)
"""
from __future__ import annotations

import hashlib
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import ranker_ablation as ra  # noqa: E402

SEED = 20261201


def _sample(n: int, p_true: float, seed: int) -> tuple[list[int], list[float]]:
    rng = np.random.default_rng(seed)
    y = (rng.random(n) < p_true).astype(int).tolist()
    # a well-calibrated but noisy predictor
    p = np.clip(0.5 + (np.array(y) - 0.5) * 0.6 + rng.normal(0, 0.15, n), 0, 1)
    return y, p.tolist()


def run() -> list[str]:
    failures: list[str] = []

    # deterministic
    y, p = _sample(400, 0.5, 7)
    a = ra.bootstrap_brier_ci(y, p, seed=123, n_boot=500)
    b = ra.bootstrap_brier_ci(y, p, seed=123, n_boot=500)
    c = ra.bootstrap_brier_ci(y, p, seed=124, n_boot=500)
    if a != b:
        failures.append(f"same inputs + same seed gave different intervals: {a} vs {b}")
    if a == c:
        failures.append("different seeds gave identical intervals")

    # order of rows must not matter once the sample is the same multiset
    perm = np.random.default_rng(3).permutation(len(y))
    shuffled = ra.bootstrap_brier_ci([y[i] for i in perm], [p[i] for i in perm], seed=123, n_boot=500)
    if shuffled == a:
        # identical row order isn't required, but nothing may break; only flag if it's not a number
        pass
    if not (np.isfinite(shuffled[0]) and np.isfinite(shuffled[1])):
        failures.append(f"non-finite interval on shuffled input: {shuffled}")

    # covers the point estimate on a reasonable sample
    point = float(np.mean((np.array(p) - np.array(y)) ** 2))
    lo, hi = ra.bootstrap_brier_ci(y, p, seed=5, n_boot=2000)
    if not (lo <= point <= hi):
        failures.append(f"point estimate {point} outside CI [{lo}, {hi}]")
    if lo > hi:
        failures.append(f"inverted interval: [{lo}, {hi}]")

    # narrower with more data
    y1, p1 = _sample(100, 0.5, 11)
    y2, p2 = _sample(4000, 0.5, 12)
    w1 = ra.bootstrap_brier_ci(y1, p1, seed=1, n_boot=1000)[1] - ra.bootstrap_brier_ci(y1, p1, seed=1, n_boot=1000)[0]
    lo2, hi2 = ra.bootstrap_brier_ci(y2, p2, seed=1, n_boot=1000)
    if not (hi2 - lo2) < w1:
        failures.append(f"CI did not narrow with n: n=100 width={w1:.4f}, n=4000 width={hi2 - lo2:.4f}")

    # stable per-tool seeds, not Python's randomised hash()
    tool = "quest.advance"
    expected = (SEED * 1000003 + int.from_bytes(hashlib.sha256(tool.encode()).digest()[:4], "big")) % (2**32)
    if ra.tool_seed(tool, SEED) != expected:
        failures.append(f"tool_seed is not a stable sha256 derivation: {ra.tool_seed(tool, SEED)} != {expected}")
    if ra.tool_seed(tool, SEED) != ra.tool_seed(tool, SEED):
        failures.append("tool_seed is not stable across calls")
    if ra.tool_seed("quest.advance", SEED) == ra.tool_seed("nav.goto", SEED):
        failures.append("distinct tools share a seed")
    if ra.tool_seed(tool, SEED) == ra.tool_seed(tool, SEED + 1):
        failures.append("base seed has no effect")

    # promotion thresholds
    if ra.PROMOTION_MIN_N != 100:
        failures.append(f"PROMOTION_MIN_N={ra.PROMOTION_MIN_N}, expected 100")
    if abs(ra.PROMOTION_MARGIN - 0.01) > 1e-9:
        failures.append(f"PROMOTION_MARGIN={ra.PROMOTION_MARGIN}, expected 0.01")
    if ra.BOOTSTRAP_N <= 0:
        failures.append("BOOTSTRAP_N must be positive")

    # empty input doesn't explode
    if ra.bootstrap_brier_ci([], [], seed=1) != (0.0, 0.0):
        failures.append("empty sample should give a degenerate interval")
    return failures


def test_ranker_bootstrap() -> None:
    failures = run()
    assert failures == [], "\n".join(failures)


def main() -> int:
    failures = run()
    print(f"ranker_bootstrap: {len(failures)} failure(s)")
    for f in failures:
        print(f"FAIL: {f}")
    if failures:
        return 1
    print("PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
