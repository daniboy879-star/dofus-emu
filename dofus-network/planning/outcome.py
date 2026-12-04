"""Outcome extraction: turn a raw tool result into a learning signal.

A tool result is raw payload; an outcome is what actually happened (normalised,
small, learnable). If the result carries no verifiable quantity, the outcome is
``unverified`` and learning must not update from it.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

QUANTITY_KEYS: Dict[str, Tuple[str, float]] = {
    "kills": ("kills", 1.0),
    "kill_count": ("kills", 1.0),
    "killed": ("kills", 1.0),
    "mobs_killed": ("kills", 1.0),
    "drops": ("drops", 1.0),
    "loot": ("drops", 1.0),
    "items_obtained": ("drops", 1.0),
    "fights": ("fights", 1.0),
    "wins": ("wins", 1.0),
    "deaths": ("deaths", 1.0),
    "minutes": ("minutes", 1.0),
    "duration_min": ("minutes", 1.0),
    "duration_minutes": ("minutes", 1.0),
    "elapsed_min": ("minutes", 1.0),
    "elapsed_minutes": ("minutes", 1.0),
    "duration_s": ("minutes", 1.0 / 60.0),
    "duration_sec": ("minutes", 1.0 / 60.0),
    "elapsed_s": ("minutes", 1.0 / 60.0),
    "elapsed_seconds": ("minutes", 1.0 / 60.0),
    "duration_ms": ("minutes", 1.0 / 60000.0),
    "elapsed_ms": ("minutes", 1.0 / 60000.0),
    "kamas": ("kamas", 1.0),
    "kamas_gained": ("kamas", 1.0),
    "price": ("price", 1.0),
    "unit_price": ("price", 1.0),
    "median_price": ("price", 1.0),
    "quantity": ("quantity", 1.0),
    "xp": ("xp", 1.0),
    "xp_gained": ("xp", 1.0),
    "level": ("level", 1.0),
    "level_after": ("level", 1.0),
}

ENTITY_KEYS = ("item_id", "monster_id", "npc_id", "map_id", "quest_id", "zone_id", "instance", "target")
PREFERRED_CONTAINERS = ("data", "result", "response", "stats", "counters", "summary")
MAX_DEPTH = 6


@dataclass
class Outcome:
    signal: str
    achieved: Optional[bool]
    reason: str = ""
    quantities: Dict[str, float] = field(default_factory=dict)
    entities: Dict[str, Any] = field(default_factory=dict)
    latency_ms: float = 0.0
    raw_bytes: int = 0

    @property
    def learnable(self) -> bool:
        return self.signal == "verified" and bool(self.quantities)

    def get(self, key: str, default: float = 0.0) -> float:
        return float(self.quantities.get(key, default))

    def as_dict(self) -> Dict[str, Any]:
        return {
            "signal": self.signal,
            "achieved": self.achieved,
            "reason": self.reason,
            "quantities": {k: round(v, 4) for k, v in self.quantities.items()},
            "entities": self.entities,
            "latency_ms": round(self.latency_ms, 2),
        }


def _walk(node: Any, depth: int = 0) -> Iterable[Tuple[str, Any]]:
    if depth > MAX_DEPTH or not isinstance(node, dict):
        return
    for key, value in node.items():
        if isinstance(value, dict):
            yield from _walk(value, depth + 1)
        elif isinstance(value, (str, int, float)) and not isinstance(value, bool):
            yield key, value


def _collect(result: Any) -> Tuple[Dict[str, float], Dict[str, Any]]:
    quantities: Dict[str, float] = {}
    entities: Dict[str, Any] = {}
    roots: List[Any] = []
    if isinstance(result, dict):
        for name in PREFERRED_CONTAINERS:
            container = result.get(name)
            if isinstance(container, dict):
                roots.append(container)
        roots.append(result)
    else:
        roots.append(result)

    for root in roots:
        for key, value in _walk(root):
            lowered = str(key).lower()
            if lowered in QUANTITY_KEYS and lowered not in quantities:
                name, scale = QUANTITY_KEYS[lowered]
                try:
                    number = float(value)
                except (TypeError, ValueError):
                    continue
                if math.isfinite(number):
                    quantities[name] = number * scale
            elif lowered in ENTITY_KEYS and lowered not in entities:
                entities[lowered] = value
    return quantities, entities


def _size_of(result: Any) -> int:
    try:
        return len(str(result))
    except Exception:  # noqa: BLE001
        return 0


def extract(
    tool: str,
    args: Optional[Dict[str, Any]],
    result: Any,
    ok: bool,
    error: Optional[str] = None,
    latency_ms: float = 0.0,
) -> Outcome:
    args = args or {}
    size = _size_of(result)
    if not ok:
        return Outcome(
            signal="failed",
            achieved=False,
            reason=(error or "tool reported failure")[:300],
            entities={k: args[k] for k in ENTITY_KEYS if k in args},
            latency_ms=latency_ms,
            raw_bytes=size,
        )

    quantities, entities = _collect(result)
    for key in ENTITY_KEYS:
        if key in args and key not in entities:
            entities[key] = args[key]
    if quantities:
        return Outcome(
            signal="verified",
            achieved=True,
            reason=f"{len(quantities)} measured quantities",
            quantities=quantities,
            entities=entities,
            latency_ms=latency_ms,
            raw_bytes=size,
        )
    return Outcome(
        signal="unverified",
        achieved=None,
        reason=f"{tool} returned data but no measurable outcome",
        entities=entities,
        latency_ms=latency_ms,
        raw_bytes=size,
    )
