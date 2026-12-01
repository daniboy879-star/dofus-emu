"""Year 1 IR diff skeleton.

Computes auditable diffs between EnvironmentIR snapshots. Intended to replace
coarse `verifier.STATE_KEYS` change detection with typed entity/field/relation
changes while keeping provenance.

Grounded in:
- dofus-network/agent/verifier.py: STATE_KEYS, diff/changed logic
- dofus-network/agent/observe.py: flatten() normalization boundary
- research/year1_semantic_lifter/env_ir_schema.json
"""

from __future__ import annotations

from dataclasses import dataclass, field as dc_field
from enum import Enum
from typing import Any, Dict, Iterable, List, Mapping, Optional
import json

try:
    from .lifter import EnvironmentIR  # type: ignore
except Exception:
    from lifter import EnvironmentIR  # type: ignore


class DiffKind(str, Enum):
    ENTITY_ADDED = "entity_added"
    ENTITY_REMOVED = "entity_removed"
    ENTITY_CHANGED = "entity_changed"
    RELATION_ADDED = "relation_added"
    RELATION_REMOVED = "relation_removed"
    FIELD_CHANGED = "field_changed"


@dataclass
class IRDiffEntry:
    kind: DiffKind
    target_id: str
    field: Optional[str] = None
    before: Any = None
    after: Any = None
    provenance_paths: List[str] = dc_field(default_factory=list)
    confidence: float = 1.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "kind": self.kind.value,
            "target_id": self.target_id,
            "field": self.field,
            "before": self.before,
            "after": self.after,
            "provenance_paths": self.provenance_paths,
            "confidence": self.confidence,
        }


@dataclass
class IRDiff:
    before_observation_id: str
    after_observation_id: str
    entries: List[IRDiffEntry] = dc_field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(self.entries)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "before_observation_id": self.before_observation_id,
            "after_observation_id": self.after_observation_id,
            "changed": self.changed,
            "entries": [e.to_dict() for e in self.entries],
        }


class IRDiffer:
    """Diff two IR snapshots.

    Contract:
    - Deterministic ordering of entries.
    - Every entry includes provenance paths when available.
    - No silent coercion of incompatible types; type changes are explicit diffs.
    """

    def diff(self, before: EnvironmentIR, after: EnvironmentIR) -> IRDiff:
        raise NotImplementedError("Year 1: implement typed entity/field/relation diff")

    def changed_fields(self, diff: IRDiff) -> List[str]:
        return sorted({e.field for e in diff.entries if e.field})

    def summarize(self, diff: IRDiff) -> Dict[str, Any]:
        counts: Dict[str, int] = {}
        for entry in diff.entries:
            counts[entry.kind.value] = counts.get(entry.kind.value, 0) + 1
        return {
            "changed": diff.changed,
            "total_entries": len(diff.entries),
            "counts": counts,
            "changed_fields": self.changed_fields(diff),
        }


class StateKeyCompat:
    """Compatibility bridge from IR diffs to verifier.STATE_KEYS-style labels.

    This allows shadow evaluation before replacing existing verifier behavior.
    """

    STATE_KEYS = (
        "cell", "map_id", "mapId", "kamas", "xp", "hp", "inventory_size",
        "in_dialog", "dialog_message", "dialog_replies", "in_fight",
        "ready_objectives", "objectives_completed",
        "quests_active", "quests_finished", "quest_steps",
    )

    def project(self, diff: IRDiff) -> Dict[str, Any]:
        """Project IR diff into coarse STATE_KEYS-like changes. Research logic pending."""
        raise NotImplementedError("Year 1: implement IR diff -> STATE_KEYS projection")


def _demo() -> int:
    before = EnvironmentIR(meta=type("M", (), {"observation_id": "a"})())  # type: ignore[arg-type]
    after = EnvironmentIR(meta=type("M", (), {"observation_id": "b"})())  # type: ignore[arg-type]
    # Demo only shows dataclass shape; real diff requires full IR objects.
    demo_diff = IRDiff(before_observation_id="a", after_observation_id="b", entries=[
        IRDiffEntry(kind=DiffKind.FIELD_CHANGED, target_id="player:self", field="hp", before=100, after=90,
                    provenance_paths=["character.hp"], confidence=1.0)
    ])
    print(json.dumps(IRDiffer().summarize(demo_diff), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(_demo())
