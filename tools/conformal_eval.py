#!/usr/bin/env python3
"""Offline evaluation skeleton for ranker-score conformal prediction.

Examples
--------
  python tools/conformal_eval.py --input scores.jsonl --alpha 0.1
  python tools/conformal_eval.py --input scores.jsonl --mode adaptive --gamma 0.01

Input JSONL rows should contain at least:
  - score: float ranker score/probability
  - label: 1 for correct/accepted candidate, 0 otherwise
Optional:
  - group: string group key for per-group / Mondrian calibration
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "dofus-network"))

from agent.conformal import (  # noqa: E402
    AdaptiveConformalRankerCalibrator,
    CalibrationExample,
    CoverageTracker,
    SplitConformalRankerCalibrator,
    gate_ranked_candidates,
    split_calibration_examples,
)


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            rows.append(json.loads(line))
    return rows


def to_examples(rows: list[dict[str, Any]], score_key: str, label_key: str, group_key: str | None) -> list[CalibrationExample]:
    examples: list[CalibrationExample] = []
    for row in rows:
        if score_key not in row or label_key not in row:
            continue
        group = str(row.get(group_key, "global")) if group_key else "global"
        examples.append(
            CalibrationExample(
                score=float(row[score_key]),
                label=int(row[label_key]),
                group=group,
                metadata={"row": row},
            )
        )
    return examples


def evaluate_split(examples: list[CalibrationExample], args: argparse.Namespace) -> dict[str, Any]:
    split = split_calibration_examples(
        examples,
        calibration_fraction=args.cal_fraction,
        seed=args.seed,
        shuffle=not args.no_shuffle,
    )

    if args.mode == "adaptive":
        calibrator = AdaptiveConformalRankerCalibrator(alpha=args.alpha, gamma=args.gamma)
        calibration = calibrator.fit_initial(split.calibration)
    else:
        calibrator = SplitConformalRankerCalibrator(alpha=args.alpha, per_group=args.per_group, min_group_size=args.min_group_size)
        calibration = calibrator.fit(split.calibration)

    tracker = CoverageTracker()
    details: list[dict[str, Any]] = []

    for ex in split.evaluation:
        # Ranker-score skeleton evaluation: treat each example as a singleton
        # candidate decision where score >= threshold means accepted/predicted set
        # contains this candidate. For true positives, inclusion means coverage.
        candidate = {"id": ex.metadata.get("row", {}).get("id"), "group": ex.group, "label": ex.label}
        ranked = [(candidate, ex.score)]
        true_candidate = candidate if ex.label == 1 else None
        decision = gate_ranked_candidates(
            ranked,
            calibration=calibration,
            group=ex.group,
            tracker=tracker,
            true_candidate=true_candidate,
        )
        covered = any(c == candidate for c in decision.prediction_set) if ex.label == 1 else None

        if args.mode == "adaptive" and isinstance(calibrator, AdaptiveConformalRankerCalibrator):
            # Adaptive update uses observed coverage feedback when available.
            if covered is not None:
                calibration = calibrator.update(calibration, covered=covered)

        details.append(
            {
                "score": ex.score,
                "label": ex.label,
                "group": ex.group,
                "accepted": decision.accepted,
                "threshold": decision.threshold,
                "covered": covered,
                "prediction_set_size": len(decision.prediction_set),
                "reason": decision.reason,
            }
        )

    pos_eval = [d for d in details if d["label"] == 1]
    neg_eval = [d for d in details if d["label"] == 0]
    pos_coverage = sum(1 for d in pos_eval if d["covered"]) / len(pos_eval) if pos_eval else None
    false_accept_rate = sum(1 for d in neg_eval if d["accepted"]) / len(neg_eval) if neg_eval else None

    report = {
        "mode": args.mode,
        "alpha": args.alpha,
        "n_total": len(examples),
        "n_calibration": len(split.calibration),
        "n_evaluation": len(split.evaluation),
        "threshold": calibration.threshold,
        "group_thresholds": calibration.group_thresholds,
        "target_coverage": 1.0 - args.alpha,
        "positive_coverage": pos_coverage,
        "false_accept_rate": false_accept_rate,
        "tracker": tracker.snapshot(),
        "calibration_meta": calibration.meta,
    }

    if args.verbose:
        report["details"] = details
    if args.mode == "adaptive" and isinstance(calibrator, AdaptiveConformalRankerCalibrator):
        report["adaptive_history_tail"] = calibrator.history[-20:]

    return report


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Evaluate conformal prediction for ranker scores")
    p.add_argument("--input", type=Path, help="Input JSONL with score/label fields")
    p.add_argument("--score-key", default="score", help="JSON field containing ranker score")
    p.add_argument("--label-key", default="label", help="JSON field containing binary label")
    p.add_argument("--group-key", default=None, help="Optional JSON field for group-conditional calibration")
    p.add_argument("--mode", choices=["split", "adaptive"], default="split")
    p.add_argument("--alpha", type=float, default=0.1, help="Miscoverage target (1-alpha coverage)")
    p.add_argument("--gamma", type=float, default=0.01, help="Adaptive update rate")
    p.add_argument("--cal-fraction", type=float, default=0.5, help="Calibration split fraction")
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--no-shuffle", action="store_true", help="Do not shuffle before split")
    p.add_argument("--per-group", action="store_true", help="Fit per-group thresholds when enough data")
    p.add_argument("--min-group-size", type=int, default=20)
    p.add_argument("--verbose", action="store_true", help="Include per-example details")
    p.add_argument("--output", type=Path, help="Optional path to write JSON report")
    return p


def main() -> int:
    args = build_parser().parse_args()
    if not args.input:
        print(json.dumps({"error": "--input is required (JSONL with score/label)"}, indent=2))
        return 2
    if not args.input.exists():
        print(json.dumps({"error": f"input not found: {args.input}"}, indent=2))
        return 2

    rows = load_jsonl(args.input)
    examples = to_examples(rows, score_key=args.score_key, label_key=args.label_key, group_key=args.group_key)
    if len(examples) < 2:
        print(json.dumps({"error": "need at least 2 valid examples", "n_valid": len(examples)}, indent=2))
        return 2

    report = evaluate_split(examples, args)
    payload = json.dumps(report, indent=2, ensure_ascii=False)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(payload + "\n", encoding="utf-8")
    print(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
