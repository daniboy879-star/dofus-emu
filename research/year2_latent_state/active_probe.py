"""Year 2 active probe skeleton.

Selects safe, information-gathering probes to reduce latent-state uncertainty.
Grounded in:
- dofus-network/agent/schema.py: tool registry, read_only/moves/lists flags
- dofus-network/agent/executor.py: local/sentinel/directive backends
- obs_spec.md: gating predicates for UI/observation tools
- Year 2 residual_miner.py: residual hypotheses
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence
import json


class SafetyClass(str, Enum):
    READ_ONLY = "read_only"
    REVERSIBLE = "reversible"
    WORLD_CHANGING = "world_changing"
    FORBIDDEN = "forbidden"


@dataclass
class ProbeCandidate:
    tool: str
    args: Dict[str, Any]
    safety_class: SafetyClass
    expected_information_gain: float
    estimated_cost_steps: float = 1.0
    rationale: str = ""
    preconditions: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "tool": self.tool,
            "args": self.args,
            "safety_class": self.safety_class.value,
            "expected_information_gain": self.expected_information_gain,
            "estimated_cost_steps": self.estimated_cost_steps,
            "rationale": self.rationale,
            "preconditions": self.preconditions,
        }


@dataclass
class ProbePlan:
    residual_id: str
    candidates: List[ProbeCandidate]
    selected: List[ProbeCandidate] = field(default_factory=list)
    budget_steps: float = 1.0
    notes: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "residual_id": self.residual_id,
            "budget_steps": self.budget_steps,
            "candidates": [c.to_dict() for c in self.candidates],
            "selected": [s.to_dict() for s in self.selected],
            "notes": self.notes,
        }


@dataclass
class ProbePolicy:
    allow_safety_classes: Sequence[SafetyClass] = (SafetyClass.READ_ONLY,)
    max_probes_per_residual: int = 2
    min_information_gain: float = 0.05


class ActiveProbeSelector:
    """Ranks and selects probes for residual hypotheses.

    Selection must be deterministic for identical inputs and policy.
    """

    def __init__(self, policy: Optional[ProbePolicy] = None) -> None:
        self.policy = policy or ProbePolicy()

    def propose(self, residual: Mapping[str, Any]) -> List[ProbeCandidate]:
        raise NotImplementedError("Year 2: propose probe candidates from residual record")

    def select(self, residual_id: str, candidates: Sequence[ProbeCandidate], budget_steps: float = 1.0) -> ProbePlan:
        allowed = [c for c in candidates if c.safety_class in self.policy.allow_safety_classes]
        allowed = [c for c in allowed if c.expected_information_gain >= self.policy.min_information_gain]
        ranked = sorted(allowed, key=lambda c: (-c.expected_information_gain, c.estimated_cost_steps, c.tool))
        selected: List[ProbeCandidate] = []
        spent = 0.0
        for cand in ranked:
            if len(selected) >= self.policy.max_probes_per_residual:
                break
            if spent + cand.estimated_cost_steps > budget_steps:
                continue
            selected.append(cand)
            spent += cand.estimated_cost_steps
        return ProbePlan(residual_id=residual_id, candidates=list(candidates), selected=selected, budget_steps=budget_steps)

    def plan(self, residual: Mapping[str, Any], budget_steps: float = 1.0) -> ProbePlan:
        residual_id = str(residual.get("id") or residual.get("residual_id") or "unknown")
        candidates = self.propose(residual)
        return self.select(residual_id=residual_id, candidates=candidates, budget_steps=budget_steps)


def _demo() -> int:
    selector = ActiveProbeSelector()
    plan = selector.select(
        "residual-demo",
        [
            ProbeCandidate("state.snapshot", {}, SafetyClass.READ_ONLY, 0.4, 0.2, "refresh observation"),
            ProbeCandidate("quest.list", {}, SafetyClass.READ_ONLY, 0.3, 0.3, "check quest state"),
            ProbeCandidate("fight.join", {"target_id": 1}, SafetyClass.WORLD_CHANGING, 0.9, 1.0, "unsafe"),
        ],
        budget_steps=0.6,
    )
    print(json.dumps(plan.to_dict(), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(_demo())
