"""Year 2 residual miner skeleton.

Mines structured residuals between predicted and observed outcomes.
Grounded in:
- dofus-network/agent/verifier.py (verdicts, features, drift)
- dofus-network/agent/foresight.py (move_prob/gain/curve)
- dofus-network/agent/gate.py (repeat streak shadow)
- dofus-network/agent/knowledge_store.py (provenance/confidence patterns)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence
import json


class ResidualKind(str, Enum):
    PREDICTION_MISMATCH = "prediction_mismatch"
    VERDICT_DISAGREEMENT = "verdict_disagreement"
    HIDDEN_PRECONDITION = "hidden_precondition"
    STALE_BELIEF = "stale_belief"
    LATENT_UI_STATE = "latent_ui_state"
    UNMODELED_DELAY = "unmodeled_delay"
    UNKNOWN = "unknown"


@dataclass
class ObservationRef:
    session_id: str
    step_index: int
    observation_id: Optional[str] = None
    trajectory_path: Optional[str] = None


@dataclass
class ResidualRecord:
    kind: ResidualKind
    ref: ObservationRef
    tool: str
    args: Dict[str, Any]
    predicted: Dict[str, Any]
    observed: Dict[str, Any]
    confidence: float
    evidence: List[str] = field(default_factory=list)
    suspected_latent_vars: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "kind": self.kind.value,
            "ref": self.ref.__dict__,
            "tool": self.tool,
            "args": self.args,
            "predicted": self.predicted,
            "observed": self.observed,
            "confidence": self.confidence,
            "evidence": self.evidence,
            "suspected_latent_vars": self.suspected_latent_vars,
            "notes": self.notes,
        }


@dataclass
class MinerConfig:
    min_confidence: float = 0.5
    max_records: int = 100000
    foresight_mismatch_threshold: float = 0.5
    include_read_only: bool = False


class ResidualMiner:
    """Extracts residual records from step logs.

    Input rows are expected to contain at least: tool, args, verdict, before, after,
    and optionally foresight/gate/model metadata. The miner must not mutate inputs.
    """

    def __init__(self, config: Optional[MinerConfig] = None) -> None:
        self.config = config or MinerConfig()

    def mine_step(self, step: Mapping[str, Any]) -> List[ResidualRecord]:
        raise NotImplementedError("Year 2: implement per-step residual extraction")

    def mine(self, steps: Iterable[Mapping[str, Any]]) -> List[ResidualRecord]:
        records: List[ResidualRecord] = []
        for step in steps:
            records.extend(self.mine_step(step))
            if len(records) >= self.config.max_records:
                return records[: self.config.max_records]
        return records

    def summarize(self, records: Sequence[ResidualRecord]) -> Dict[str, Any]:
        counts: Dict[str, int] = {}
        for r in records:
            counts[r.kind.value] = counts.get(r.kind.value, 0) + 1
        return {
            "total": len(records),
            "counts": counts,
            "avg_confidence": (sum(r.confidence for r in records) / len(records)) if records else 0.0,
        }


def _demo() -> int:
    miner = ResidualMiner()
    print(json.dumps(miner.summarize([]), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(_demo())
