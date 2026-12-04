"""Relational features of a recorded observation for a learned state encoder."""
from __future__ import annotations

import os
from typing import Any, Dict, List, Optional, Sequence, Tuple

from agent.observe import flatten

def _env(name: str, default: str, cast):
    return cast(os.environ.get(name, default))

ENTITY_DIM = _env("DOFUS_ENTITY_DIM", "12", int)
GRID_CELLS_PER_ROW = _env("DOFUS_CELLS_PER_ROW", "14", int)
LEVEL_SCALE = _env("DOFUS_LEVEL_SCALE", "200.0", float)
AP_SCALE = _env("DOFUS_AP_SCALE", "12.0", float)
MP_SCALE = _env("DOFUS_MP_SCALE", "6.0", float)
KAMAS_SCALE = _env("DOFUS_KAMAS_SCALE", "100000.0", float)
INVENTORY_SCALE = _env("DOFUS_INVENTORY_SCALE", "60.0", float)
GLOBAL_DIM = _env("DOFUS_GLOBAL_DIM", "20", int)
_DEFAULT_KEYS = ("map_id", "cell", "in_dialog", "in_fight", "quest_steps", "objectives_completed", "inventory_size", "kamas", "ready_objectives", "quests_active")
WORLD_KEYS = tuple(os.environ["DOFUS_WORLD_KEYS"].split(",")) if os.environ.get("DOFUS_WORLD_KEYS") else _DEFAULT_KEYS


def _cell_xy(cell: Any) -> Optional[Tuple[float, float]]:
    try:
        v = int(cell)
    except (TypeError, ValueError):
        return None
    return None if v < 0 else (float(v % GRID_CELLS_PER_ROW), float(v // GRID_CELLS_PER_ROW))


def _size(value: Any) -> float:
    return float(len(value)) if isinstance(value, (list, tuple, dict, set)) else 0.0


def _num(value: Any, default: float = 0.0) -> float:
    if isinstance(value, bool):
        return float(value)
    return float(value) if isinstance(value, (int, float)) else default


def _onehot(slot: int, size: int = ENTITY_DIM) -> List[float]:
    row = [0.0] * size
    row[slot] = 1.0
    return row


def entity_vectors(obs: Dict[str, Any]) -> List[List[float]]:
    """One row per visible entity; coordinates are relative to the character."""
    if not isinstance(obs, dict):
        return []
    flat = flatten(obs)
    here = _cell_xy(flat.get("cell"))
    px, py = here or (0.0, 0.0)
    m = obs.get("map") if isinstance(obs.get("map"), dict) else {}
    out: List[List[float]] = []

    def add(kind: int, cell: Any, extra: Sequence[float] = ()) -> None:
        xy = _cell_xy(cell)
        row = _onehot(kind, 5) + [
            ((xy[0] - px) / 10.0) if xy else 0.0,
            ((xy[1] - py) / 10.0) if xy else 0.0,
            (abs(xy[0] - px) + abs(xy[1] - py)) / 20.0 if xy else 1.0,
            *list(extra)[: ENTITY_DIM - 8],
        ]
        row += [0.0] * max(0, ENTITY_DIM - len(row))
        out.append(row[:ENTITY_DIM])

    for npc in (m.get("npcs") or [])[:12]:
        if isinstance(npc, dict):
            add(1, npc.get("cell"), (_num(npc.get("npc_id")) % 7 / 7.0,))
    for it in (m.get("interactives") or [])[:8]:
        if isinstance(it, dict):
            add(2, it.get("cell"), (_num(it.get("type_id")) % 7 / 7.0,))
    for g in (m.get("groups") or [])[:6]:
        if not isinstance(g, dict):
            continue
        # Prefer `members` (client name); fall back to legacy `monsters`.
        monsters = g.get("members") if isinstance(g.get("members"), list) else []
        if not monsters:
            monsters = g.get("monsters") if isinstance(g.get("monsters"), list) else []
        first = monsters[0] if monsters and isinstance(monsters[0], dict) else {}
        add(3, g.get("cell"), (len(monsters) / 8.0, _num(g.get("group_id")) % 7 / 7.0, _num(first.get("level")) / 200.0))
    for ex in (m.get("exits") or [])[:8]:
        if not isinstance(ex, dict):
            continue
        cells = ex.get("cells") if isinstance(ex.get("cells"), list) else []
        best_cell, best_dist = None, None
        for cell in cells:
            xy = _cell_xy(cell)
            if xy is None:
                continue
            dist = abs(xy[0] - px) + abs(xy[1] - py)
            if best_dist is None or dist < best_dist:
                best_cell, best_dist = cell, dist
        add(4, best_cell, (1.0 if ex.get("blocked") else 0.0,))
    return out


def global_vector(obs: Dict[str, Any]) -> List[float]:
    if not isinstance(obs, dict):
        return [0.0] * GLOBAL_DIM
    flat = flatten(obs)
    hp = obs.get("hp") if isinstance(obs.get("hp"), dict) else {}
    dlg = obs.get("dialog") if isinstance(obs.get("dialog"), dict) else {}
    m = obs.get("map") if isinstance(obs.get("map"), dict) else {}
    life = _num(hp.get("life"))
    maximum = _num(hp.get("max"), 1.0) or 1.0
    entities = entity_vectors(obs)
    return [
        _num(flat.get("level")) / LEVEL_SCALE,
        life / maximum,
        _num(hp.get("ap")) / AP_SCALE,
        _num(hp.get("mp")) / MP_SCALE,
        min(1.0, _num(obs.get("kamas")) / KAMAS_SCALE),
        min(1.0, _size(obs.get("inventory")) / INVENTORY_SCALE),
        min(1.0, _size(flat.get("quests_active")) / 20.0),
        min(1.0, _size(obs.get("ready_objectives")) / 10.0),
        min(1.0, _size(flat.get("quest_steps")) / 40.0),
        min(1.0, _num(obs.get("objectives_completed")) / 50.0),
        1.0 if flat.get("in_dialog") else 0.0,
        min(1.0, _size(dlg.get("replies")) / 8.0),
        1.0 if flat.get("in_fight") else 0.0,
        1.0 if obs.get("alive") is not False else 0.0,
        min(1.0, _size(m.get("npcs")) / 12.0),
        min(1.0, _size(m.get("exits")) / 8.0),
        min(1.0, _size(m.get("groups")) / 6.0),
        min(1.0, _size(m.get("interactives")) / 8.0),
        1.0 if obs.get("tutorial") else 0.0,
        min(1.0, len(entities) / 20.0),
    ]


def world_delta(before: Dict[str, Any], after: Dict[str, Any]) -> List[float]:
    """Which watched keys changed between two observations - the world-model target."""
    b, a = flatten(before or {}), flatten(after or {})
    return [0.0 if b.get(k) == a.get(k) else 1.0 for k in WORLD_KEYS]
