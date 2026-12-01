"""Split and adaptive conformal prediction interfaces for ranker scores.

This module provides a skeleton for calibrating ranker score thresholds with
distribution-free coverage guarantees, tracking empirical coverage, and gating
ranked candidates before action selection in ``agent.policy_loop``.

Design notes
------------
* **Split conformal**: calibration examples are split from evaluation data. A
  nonconformity quantile is computed on calibration scores to produce a score
  threshold / prediction set with marginal coverage target ``1 - alpha``.
* **Adaptive conformal**: interfaces for updating thresholds online as the
  score distribution shifts (e.g. Adaptive Conformal Inference style alpha
  updates). The skeleton keeps the update rule explicit and pluggable.
* **Ranker integration**: ``gate_ranked_candidates`` and
  ``ConformalRankerGate`` are intended to sit between ranker scoring and
  ``policy_loop.select_action``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Optional, Sequence
import math
import random


# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CalibrationExample:
    """Single calibration point for a ranker decision.

    Attributes:
        score: Ranker score for a candidate (higher means more preferred).
        label: Whether this candidate was correct/accepted (1) or not (0).
        group: Optional group key for group-conditional / Mondrian calibration
            (e.g. tool name, map type, difficulty bin).
        metadata: Optional free-form metadata for debugging/evaluation.
    """

    score: float
    label: int
    group: str = "global"
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class CalibrationSplit:
    """Result of splitting examples into calibration and evaluation sets."""

    calibration: list[CalibrationExample]
    evaluation: list[CalibrationExample]
    seed: int


@dataclass
class ConformalCalibration:
    """Calibrated threshold/state for ranker score acceptance."""

    alpha: float
    threshold: float
    n: int
    method: str = "split"
    group_thresholds: dict[str, float] = field(default_factory=dict)
    quantile_level: float = 0.0
    meta: dict[str, Any] = field(default_factory=dict)

    def threshold_for(self, group: str | None = None) -> float:
        if group and group in self.group_thresholds:
            return float(self.group_thresholds[group])
        return float(self.threshold)


@dataclass
class CoverageStats:
    """Empirical coverage/abstention statistics."""

    total: int = 0
    covered: int = 0
    accepted: int = 0
    rejected: int = 0
    empty_sets: int = 0
    singleton_sets: int = 0
    multi_sets: int = 0

    @property
    def coverage(self) -> float:
        return self.covered / self.total if self.total else 0.0

    @property
    def acceptance_rate(self) -> float:
        return self.accepted / self.total if self.total else 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "total": self.total,
            "covered": self.covered,
            "coverage": self.coverage,
            "accepted": self.accepted,
            "rejected": self.rejected,
            "acceptance_rate": self.acceptance_rate,
            "empty_sets": self.empty_sets,
            "singleton_sets": self.singleton_sets,
            "multi_sets": self.multi_sets,
        }


@dataclass
class GateDecision:
    """Conformal gate decision for ranked candidates."""

    accepted: bool
    threshold: float
    prediction_set: list[dict[str, Any]]
    chosen: dict[str, Any] | None
    reason: str
    coverage_stats: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Split / utility helpers
# ---------------------------------------------------------------------------


def split_calibration_examples(
    examples: Sequence[CalibrationExample],
    calibration_fraction: float = 0.5,
    seed: int = 0,
    shuffle: bool = True,
) -> CalibrationSplit:
    """Split examples into calibration and evaluation subsets.

    The split is deterministic given ``seed`` when ``shuffle`` is True.
    """
    if not 0.0 < calibration_fraction < 1.0:
        raise ValueError("calibration_fraction must be in (0, 1)")
    items = list(examples)
    if shuffle:
        rng = random.Random(seed)
        rng.shuffle(items)
    n_cal = int(math.ceil(len(items) * calibration_fraction))
    n_cal = min(max(n_cal, 1), max(len(items) - 1, 1)) if len(items) > 1 else len(items)
    cal = items[:n_cal]
    eval_ = items[n_cal:]
    return CalibrationSplit(calibration=cal, evaluation=eval_, seed=seed)


def nonconformity_score(score: float, label: int) -> float:
    """Default nonconformity for binary ranker correctness.

    For a positive/correct candidate, low score is nonconforming: ``1 - score``.
    For a negative/incorrect candidate, high score is nonconforming: ``score``.
    """
    s = float(score)
    if label:
        return 1.0 - s
    return s


def conformal_quantile(values: Sequence[float], alpha: float) -> float:
    """Finite-sample conformal quantile with standard ceil((n+1)(1-alpha))/n index."""
    if not 0.0 < alpha < 1.0:
        raise ValueError("alpha must be in (0, 1)")
    if not values:
        return 1.0
    vals = sorted(float(v) for v in values)
    n = len(vals)
    q_index = int(math.ceil((n + 1) * (1.0 - alpha))) - 1
    q_index = min(max(q_index, 0), n - 1)
    return float(vals[q_index])


# ---------------------------------------------------------------------------
# Calibrators
# ---------------------------------------------------------------------------


class SplitConformalRankerCalibrator:
    """Split conformal calibrator for ranker scores.

    The default calibration uses positive-label nonconformity ``1 - score`` and
    converts it to an acceptance threshold ``threshold = 1 - q_hat``.
    Candidates with ``score >= threshold`` are in the prediction set.
    """

    def __init__(self, alpha: float = 0.1, per_group: bool = False, min_group_size: int = 20):
        if not 0.0 < alpha < 1.0:
            raise ValueError("alpha must be in (0, 1)")
        self.alpha = float(alpha)
        self.per_group = bool(per_group)
        self.min_group_size = int(min_group_size)

    def fit(self, examples: Sequence[CalibrationExample]) -> ConformalCalibration:
        positives = [e for e in examples if int(e.label) == 1]
        if not positives:
            # No positive evidence: be conservative and accept nothing by score.
            return ConformalCalibration(
                alpha=self.alpha,
                threshold=float("inf"),
                n=len(examples),
                method="split",
                quantile_level=1.0,
                meta={"reason": "no_positive_examples"},
            )

        scores = [nonconformity_score(e.score, 1) for e in positives]
        q_hat = conformal_quantile(scores, self.alpha)
        threshold = 1.0 - q_hat

        group_thresholds: dict[str, float] = {}
        if self.per_group:
            by_group: dict[str, list[CalibrationExample]] = {}
            for e in positives:
                by_group.setdefault(e.group or "global", []).append(e)
            for group, group_examples in by_group.items():
                if len(group_examples) < self.min_group_size:
                    continue
                gq = conformal_quantile([nonconformity_score(x.score, 1) for x in group_examples], self.alpha)
                group_thresholds[group] = 1.0 - gq

        return ConformalCalibration(
            alpha=self.alpha,
            threshold=float(threshold),
            n=len(examples),
            method="split",
            group_thresholds=group_thresholds,
            quantile_level=float(q_hat),
            meta={"n_positive": len(positives), "per_group": self.per_group},
        )


class AdaptiveConformalRankerCalibrator:
    """Adaptive conformal interface for ranker scores.

    This skeleton implements a simple online alpha update (ACI-style):
        alpha_{t+1} = clip(alpha_t + gamma * (alpha_target - err_t), 0, 1)
    where ``err_t`` is 1 when the true label was not covered.

    It can wrap an initial split calibration and then adapt the effective
    threshold as new labeled feedback arrives.
    """

    def __init__(
        self,
        alpha: float = 0.1,
        gamma: float = 0.01,
        min_alpha: float = 0.001,
        max_alpha: float = 0.5,
    ):
        if not 0.0 < alpha < 1.0:
            raise ValueError("alpha must be in (0, 1)")
        self.alpha_target = float(alpha)
        self.alpha_t = float(alpha)
        self.gamma = float(gamma)
        self.min_alpha = float(min_alpha)
        self.max_alpha = float(max_alpha)
        self._history: list[dict[str, Any]] = []

    def fit_initial(self, examples: Sequence[CalibrationExample]) -> ConformalCalibration:
        cal = SplitConformalRankerCalibrator(alpha=self.alpha_t).fit(examples)
        cal.method = "adaptive"
        cal.meta = {**cal.meta, "alpha_target": self.alpha_target, "gamma": self.gamma}
        return cal

    def update(self, calibration: ConformalCalibration, covered: bool) -> ConformalCalibration:
        """Update adaptive alpha and threshold after observing coverage feedback."""
        err_t = 0.0 if covered else 1.0
        next_alpha = self.alpha_t + self.gamma * (self.alpha_target - err_t)
        self.alpha_t = min(self.max_alpha, max(self.min_alpha, next_alpha))

        # Skeleton adaptation rule: move threshold in the opposite direction of alpha.
        # A lower alpha means stricter coverage -> higher threshold.
        # This keeps an explicit, testable interface; production systems may replace
        # this with quantile tracking over a rolling calibration buffer.
        delta = (self.alpha_target - self.alpha_t) * 0.5
        adapted_threshold = float(min(1.0, max(0.0, calibration.threshold + delta)))

        updated = ConformalCalibration(
            alpha=self.alpha_t,
            threshold=adapted_threshold,
            n=calibration.n,
            method="adaptive",
            group_thresholds=dict(calibration.group_thresholds),
            quantile_level=calibration.quantile_level,
            meta={
                **calibration.meta,
                "alpha_target": self.alpha_target,
                "gamma": self.gamma,
                "last_error": err_t,
                "adaptive_alpha": self.alpha_t,
            },
        )
        self._history.append({"covered": bool(covered), "alpha_t": self.alpha_t, "threshold": adapted_threshold})
        return updated

    @property
    def history(self) -> list[dict[str, Any]]:
        return list(self._history)


# ---------------------------------------------------------------------------
# Coverage tracking
# ---------------------------------------------------------------------------


class CoverageTracker:
    """Track empirical coverage and prediction-set behavior online."""

    def __init__(self) -> None:
        self.stats = CoverageStats()
        self.history: list[dict[str, Any]] = []

    def observe(
        self,
        prediction_set: Sequence[dict[str, Any]],
        accepted: bool,
        true_candidate: dict[str, Any] | None = None,
    ) -> CoverageStats:
        self.stats.total += 1
        if accepted:
            self.stats.accepted += 1
        else:
            self.stats.rejected += 1

        size = len(prediction_set)
        if size == 0:
            self.stats.empty_sets += 1
        elif size == 1:
            self.stats.singleton_sets += 1
        else:
            self.stats.multi_sets += 1

        covered = None
        if true_candidate is not None:
            covered = any(_candidate_key(c) == _candidate_key(true_candidate) for c in prediction_set)
            if covered:
                self.stats.covered += 1

        self.history.append(
            {
                "size": size,
                "accepted": bool(accepted),
                "covered": covered,
            }
        )
        return self.stats

    def snapshot(self) -> dict[str, Any]:
        return self.stats.as_dict()


# ---------------------------------------------------------------------------
# Ranker / policy-loop integration
# ---------------------------------------------------------------------------


def _candidate_key(candidate: dict[str, Any]) -> tuple[Any, ...]:
    tool = candidate.get("tool")
    args = candidate.get("args", {})
    if isinstance(args, dict):
        args_key = tuple(sorted(args.items()))
    else:
        args_key = (str(args),)
    return (tool, args_key)


def prediction_set_for_ranked(
    ranked_candidates: Sequence[tuple[dict[str, Any], float]],
    calibration: ConformalCalibration,
    group: str | None = None,
) -> list[dict[str, Any]]:
    """Return candidates whose score passes the calibrated threshold."""
    threshold = calibration.threshold_for(group)
    return [cand for cand, score in ranked_candidates if float(score) >= threshold]


class ConformalRankerGate:
    """Gate ranked candidates using split/adaptive conformal calibration."""

    def __init__(
        self,
        calibration: ConformalCalibration | None = None,
        tracker: CoverageTracker | None = None,
    ):
        self.calibration = calibration
        self.tracker = tracker or CoverageTracker()

    def calibrate(self, calibrator: SplitConformalRankerCalibrator | AdaptiveConformalRankerCalibrator, examples: Sequence[CalibrationExample]) -> ConformalCalibration:
        if isinstance(calibrator, AdaptiveConformalRankerCalibrator):
            self.calibration = calibrator.fit_initial(examples)
        else:
            self.calibration = calibrator.fit(examples)
        return self.calibration

    def gate_ranked_candidates(
        self,
        ranked_candidates: Sequence[tuple[dict[str, Any], float]],
        group: str | None = None,
        true_candidate: dict[str, Any] | None = None,
    ) -> GateDecision:
        if self.calibration is None:
            # No calibration loaded: preserve existing behavior by accepting top candidate.
            chosen = ranked_candidates[0][0] if ranked_candidates else None
            pred_set = [c for c, _ in ranked_candidates[:1]]
            accepted = chosen is not None
            self.tracker.observe(pred_set, accepted=accepted, true_candidate=true_candidate)
            return GateDecision(
                accepted=accepted,
                threshold=float("-inf"),
                prediction_set=pred_set,
                chosen=chosen,
                reason="no_calibration",
                coverage_stats=self.tracker.snapshot(),
            )

        pred_set = prediction_set_for_ranked(ranked_candidates, self.calibration, group=group)
        chosen = pred_set[0] if pred_set else None
        accepted = chosen is not None
        if not pred_set:
            reason = "empty_prediction_set"
        elif len(pred_set) == 1:
            reason = "singleton_prediction_set"
        else:
            reason = "multi_prediction_set"

        self.tracker.observe(pred_set, accepted=accepted, true_candidate=true_candidate)
        return GateDecision(
            accepted=accepted,
            threshold=self.calibration.threshold_for(group),
            prediction_set=pred_set,
            chosen=chosen,
            reason=reason,
            coverage_stats=self.tracker.snapshot(),
        )


def gate_ranked_candidates(
    ranked_candidates: Sequence[tuple[dict[str, Any], float]],
    calibration: ConformalCalibration | None,
    group: str | None = None,
    tracker: CoverageTracker | None = None,
    true_candidate: dict[str, Any] | None = None,
) -> GateDecision:
    """Functional integration point for policy_loop-style ranked candidates."""
    gate = ConformalRankerGate(calibration=calibration, tracker=tracker)
    return gate.gate_ranked_candidates(ranked_candidates, group=group, true_candidate=true_candidate)


__all__ = [
    "AdaptiveConformalRankerCalibrator",
    "CalibrationExample",
    "CalibrationSplit",
    "ConformalCalibration",
    "ConformalRankerGate",
    "CoverageStats",
    "CoverageTracker",
    "GateDecision",
    "SplitConformalRankerCalibrator",
    "conformal_quantile",
    "gate_ranked_candidates",
    "nonconformity_score",
    "prediction_set_for_ranked",
    "split_calibration_examples",
]
