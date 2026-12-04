"""Pure map and observation reading utilities extracted from QuestPlanner.

These functions read game state from observations and map data without
depending on planner instance state. Extracted from agent/planner.py
to reduce its size and improve separation of concerns.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Set, Tuple

from agent.features import map_walk, walkable_border_cells


def cell_distance(a: Any, b: Any) -> int:
    """Dofus cell distance; raw cell ids are not row-major."""
    try:
        first, second = int(a), int(b)
    except (TypeError, ValueError):
        return 1 << 30
    def point(cell: int) -> Tuple[int, int]:
        t = cell % 14 - cell // 28
        return t + 19, t + cell // 14
    ax, ay = point(first)
    bx, by = point(second)
    return abs(ax - bx) + abs(ay - by)


def groups_here(obs: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The monster groups the snapshot shows on the current map."""
    if not isinstance(obs, dict):
        return []
    block = obs.get("map")
    raw = block.get("groups") if isinstance(block, dict) else None
    if raw is None:
        raw = obs.get("groups")
    return [r for r in (raw or []) if isinstance(r, dict)]


def visible_target(obs: Optional[Dict[str, Any]], monster: Any) -> Optional[bool]:
    """Whether the map snapshot shows a group containing `monster`.

    None means the observation carries no map block (the offline corpus
    shape), so the caller keeps its historical choice instead of inventing
    a search.
    """
    if not isinstance(obs, dict):
        return None
    block = obs.get("map")
    raw = block.get("groups") if isinstance(block, dict) else None
    if not isinstance(raw, list):
        raw = obs.get("groups")
    if not isinstance(raw, list):
        return None
    groups = [r for r in raw if isinstance(r, dict)]
    if monster is None:
        return bool(groups)
    try:
        target = int(monster)
    except (TypeError, ValueError):
        return True  # a name the guard resolves; not ours to second-guess
    for g in groups:
        for mid in g.get("monster_ids") or []:
            try:
                if int(mid) == target:
                    return True
            except (TypeError, ValueError):
                pass
        for m in g.get("members") or []:
            try:
                if isinstance(m, dict) and int(m.get("monster_id")) == target:
                    return True
            except (TypeError, ValueError):
                pass
    return False


def map_npcs(obs: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The NPCs the current map reports, by template id."""
    if not isinstance(obs, dict):
        return []
    block = obs.get("map") if isinstance(obs.get("map"), dict) else {}
    raw = obs.get("npcs") or block.get("npcs") or []
    out: List[Dict[str, Any]] = []
    for e in raw:
        if not isinstance(e, dict):
            continue
        try:
            npc_id = int(e.get("npc_id", e.get("templateId")))
        except (TypeError, ValueError):
            continue
        if npc_id <= 0:
            continue
        out.append({
            "npc_id": npc_id, "cell": e.get("cell"), "actor_id": e.get("actor_id"),
            "has_quest": bool(e.get("has_quest")), "has_exclamation": bool(e.get("has_exclamation")),
            "has_question": bool(e.get("has_question")),
            "quests_to_start": list(e.get("quests_to_start") or []),
            "quests_to_valid": list(e.get("quests_to_valid") or []),
        })
    return out


def map_interactives(obs: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The map's interactive elements, from the nested block or the flat key.

    A free-form objective is performed through one of these; the element list is
    what the client's own renderer reports, not a table the planner invents.
    The row is copied whole: `tap.interactive` needs `skill_uid` and
    `enabled_skills`, and the page publishes the element under `elem_id`.
    """
    if not isinstance(obs, dict):
        return []
    block = obs.get("map") if isinstance(obs.get("map"), dict) else {}
    raw = obs.get("interactives")
    if not isinstance(raw, list):
        raw = block.get("interactives")
    out: List[Dict[str, Any]] = []
    for e in (raw or []):
        if not isinstance(e, dict):
            continue
        elem_id = e.get("elem_id", e.get("element_id", e.get("elemId", e.get("id", e.get("elementId")))))
        try:
            elem_id = int(elem_id)
        except (TypeError, ValueError):
            continue
        if elem_id <= 0:
            continue
        row = dict(e)
        row["elem_id"] = elem_id
        out.append(row)
    return out


def sealed_borders(here: Any, neighbours: Any) -> Set[Tuple[str, int]]:
    """Borders the cached geometry says this map has no cell to cross from.

    `data/maps/_index.json` carries `walk`, one character per cell, for 2,696 maps,
    and nothing read it. This branch runs exactly when the client published no exit
    -- so the cached geometry is the only witness left, and it answers the question
    the run was spending steps to learn: is there a cell on that edge to stand on?
    """
    try:
        here = int(here)
    except (TypeError, ValueError):
        return set()
    walk = map_walk(here)
    # A walk string of the wrong shape is not evidence about this map: the cache
    # may predate a map revision. Only a well-formed one is allowed to refuse.
    if not walk or len(walk) < 56 or len(walk) % 14:
        return set()
    out: Set[Tuple[str, int]] = set()
    for d, dest in (neighbours or {}).items():
        if d not in ("left", "right", "top", "bottom"):
            continue
        try:
            dest = int(dest)
        except (TypeError, ValueError):
            continue
        if not walkable_border_cells(walk, d):
            out.add((d, dest))
    return out