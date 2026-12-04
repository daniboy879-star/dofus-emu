#!/usr/bin/env python3
"""Validation gate: does the verifier head have non-circular labels?

Copy-pasteable:
    python verifier_validation_gate.py

Reads models/verifier_head.json and data/verifier_sft/stats.json
(repo-root relative, matching verifier.py's REPO_ROOT convention).

Exit 0 = green (PASS), exit 1 = red (FAIL).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
HEAD_JSON = REPO_ROOT / "models" / "verifier_head.json"
STATS_JSON = REPO_ROOT / "data" / "verifier_sft" / "stats.json"

MIN_HUMAN = 60


def _fail(reasons: list[str], detail: str) -> None:
    reasons.append(detail)


def run() -> int:
    reasons: list[str] = []

    # --- load head json ---
    try:
        head = json.loads(HEAD_JSON.read_text(encoding="utf-8"))
    except FileNotFoundError:
        print("FAIL: verifier_head.json not found at", HEAD_JSON)
        return 1
    except json.JSONDecodeError as exc:
        print(f"FAIL: verifier_head.json is not valid JSON: {exc}")
        return 1

    metrics = head.get("metrics", {})
    train = metrics.get("train", {})
    val = metrics.get("val", {})

    head_train_n = train.get("n")
    head_val_n = val.get("n")

    # --- load stats.json ---
    try:
        stats = json.loads(STATS_JSON.read_text(encoding="utf-8"))
    except FileNotFoundError:
        print("FAIL: stats.json not found at", STATS_JSON)
        return 1
    except json.JSONDecodeError as exc:
        print(f"FAIL: stats.json is not valid JSON: {exc}")
        return 1

    stats_train = stats.get("train", {})
    stats_val = stats.get("val", {})

    # --- check 1: label_sources contains human or live (not just rule) ---
    all_sources = stats.get("all", {}).get("label_sources", {})
    train_sources = stats_train.get("label_sources", {})
    val_sources = stats_val.get("label_sources", {})

    human_or_live_present = False
    for src_block in (all_sources, train_sources, val_sources):
        for key in src_block:
            if key in ("human", "live"):
                human_or_live_present = True
    if not human_or_live_present:
        _fail(
            reasons,
            "label_sources contains only 'rule'; no 'human' or 'live' labels "
            f"(all={all_sources}, train={train_sources}, val={val_sources})",
        )

    # --- check 2: human label count >= 60 ---
    human_count = 0
    for src_block in (all_sources, train_sources, val_sources):
        human_count += src_block.get("human", 0)
    if human_count < MIN_HUMAN:
        _fail(
            reasons,
            f"human label count {human_count} < minimum {MIN_HUMAN}",
        )

    # --- check 3: train/val n matches verifier_head.json n values ---
    stats_train_n = stats_train.get("examples")
    stats_val_n = stats_val.get("examples")

    if head_train_n is not None and stats_train_n is not None:
        if head_train_n != stats_train_n:
            _fail(
                reasons,
                f"train n mismatch: verifier_head.json n={head_train_n} "
                f"vs stats.json examples={stats_train_n}",
            )
    else:
        _fail(reasons, "missing train n in verifier_head.json or stats.json")

    if head_val_n is not None and stats_val_n is not None:
        if head_val_n != stats_val_n:
            _fail(
                reasons,
                f"val n mismatch: verifier_head.json n={head_val_n} "
                f"vs stats.json examples={stats_val_n}",
            )
    else:
        _fail(reasons, "missing val n in verifier_head.json or stats.json")

    # --- verdict ---
    if reasons:
        print("FAIL: verifier head validation gate did not pass")
        for r in reasons:
            print(f"  - {r}")
        print(
            f"  details: head train n={head_train_n} val n={head_val_n} | "
            f"stats train examples={stats_train_n} val examples={stats_val_n} | "
            f"human count={human_count} | "
            f"label_sources all={all_sources} train={train_sources} val={val_sources}"
        )
        return 1

    print("PASS: verifier head validation gate passed")
    print(
        f"  head train n={head_train_n} val n={head_val_n} | "
        f"stats train examples={stats_train_n} val examples={stats_val_n} | "
        f"human count={human_count} | "
        f"label_sources all={all_sources} train={train_sources} val={val_sources}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(run())
