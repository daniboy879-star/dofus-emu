"""Year 4 conformal planning skeleton.

Extends split-conformal acceptance from tool-choice gating (ai/conformal.py)
to plan branches and multi-step decisions.

Grounded in:
- dofus-network/ai/conformal.py: split conformal quantile, prediction sets
- dofus-network/planning/risk.py: CVaR/risk scoring
- dofus-network/agent/foresight.py: candidate move/gain/curve scores
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Mapping, Optional, Sequence
import json


class PlanDecision(str, Enum):
    EXECUTE = "execute"
    ABSTAIN = "abstain"
    PROBE = "probe"
    REPLAN = "replan"
    SAFE_STOP = "safe_stop"


@dataclass
class ConformalConfig:
    alpha: float = 0.1
    min_calibration: int = 100
    per_class: bool = False
    cost_interval_tail: float = 0.1


@dataclass
class CalibrationArtifact:
    name: str
    alpha: float
    n: int
    q_hat: float
    score_definition: str
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "alpha": self.alpha,
            "n": self.n,
            "q_hat": self.q_hat,
            "score_definition": self.score_definition,
            "metadata": self.metadata,
        }


@dataclass
class PredictionSetResult:
    candidates: List[str]
    scores: Dict[str, float]
    included: List[str]
    decision: PlanDecision
    alpha: float
    q_hat: float
    rationale: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "candidates": self.candidates,
            "scores": self.scores,
            "included": self.included,
            "decision": self.decision.value,
            "alpha": self.alpha,
            "q_hat": self.q_hat,
            "rationale": self.rationale,
        }


class PlanConformalGate:
    """Conformal decision wrapper for planner candidates."""

    def __init__(self, config: Optional[ConformalConfig] = None) -> None:
        self.config = config or ConformalConfig()

    def fit(self, scores: Sequence[float], *, name: str, score_definition: str) -> CalibrationArtifact:
        """Fit split-conformal quantile from calibration scores. Research logic pending."""
        raise NotImplementedError("Year 4: fit conformal quantile for plan/action scores")

    def evaluate_candidates(self, candidate_scores: Mapping[str, float], artifact: CalibrationArtifact) -> PredictionSetResult:
        """Build prediction set and decide execute/abstain/probe/replan."""
        raise NotImplementedError("Year 4: evaluate candidate set against calibration artifact")

    def cost_interval(self, samples: Sequence[float], artifact: Optional[CalibrationArtifact] = None) -> Dict[str, Any]:
        """Return calibrated cost/risk interval. Research logic pending."""
        raise NotImplementedError("Year 4: produce calibrated cost interval for plan branch")


def _demo() -> int:
    cfg = ConformalConfig(alpha=0.1)
    print(json.dumps({"alpha": cfg.alpha, "min_calibration": cfg.min_calibration}))
    return 0


if __name__ == "__main__":
    raise SystemExit(_demo())
