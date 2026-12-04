"""Quest working-set: keep hundreds of stacked quests plannable.

Score = readiness (claimable now) + level fit + locality (starts on this map)
+ progress - unknown. `apply()` trims `quests_active` to the top `limit`
(plus the quest mid-objective) and records backlog size. No-op under `limit`
quests. Off by default at scale only (WORKING_SET env, default 32).
"""
from __future__ import annotations

import os
from typing import Any, Dict, List, Optional, Tuple

WORKING_SET = int(os.environ.get("DOFUS_QUEST_WORKING_SET", "32"))


def _as_int(value: Any) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _map_id(observation: Dict[str, Any]) -> Optional[int]:
    block = observation.get("map")
    pos = observation.get("position")
    for value in (
        observation.get("map_id"),
        block.get("map_id") if isinstance(block, dict) else None,
        pos.get("map_id") if isinstance(pos, dict) else None,
    ):
        got = _as_int(value)
        if got is not None:
            return got
    return None


def _level(observation: Dict[str, Any]) -> Optional[int]:
    lv = observation.get("level")
    if lv is None and isinstance(observation.get("character"), dict):
        lv = observation["character"].get("level")
    return _as_int(lv)


def _active_ids(observation: Dict[str, Any]) -> List[int]:
    qa = observation.get("quests_active")
    ids: List[int] = []
    if isinstance(qa, dict):
        items = qa.keys()
    elif isinstance(qa, list):
        items = (item.get("id") if isinstance(item, dict) else item for item in qa)
    else:
        return ids
    for item in items:
        got = _as_int(item)
        if got is not None:
            ids.append(got)
    return ids


def _status_of(observation: Dict[str, Any], qid: int) -> Optional[int]:
    qa = observation.get("quests_active")
    if not isinstance(qa, dict):
        return None
    return _as_int(qa.get(str(qid), qa.get(qid)))


def _catalog(observation: Dict[str, Any]) -> Dict[int, Dict[str, Any]]:
    out: Dict[int, Dict[str, Any]] = {}
    cat = observation.get("quests_catalog")
    if not isinstance(cat, list):
        return out
    for quest in cat:
        if not isinstance(quest, dict):
            continue
        qid = _as_int(quest.get("id"))
        if qid is not None:
            out[qid] = quest
    return out


def _ready_ids(observation: Dict[str, Any]) -> set:
    out = set()
    for entry in observation.get("ready_objectives") or []:
        if isinstance(entry, dict):
            qid = _as_int(entry.get("quest_id"))
            if qid is not None:
                out.add(qid)
    return out


def score_quest(qid: int, status: Optional[int], record: Optional[Dict[str, Any]],
                here: Optional[int], level: Optional[int], ready: bool) -> float:
    """Higher is more worth planning this step. Explainable, no hidden state."""
    s = 100.0 if ready else 0.0
    if isinstance(record, dict):
        lo, hi = _as_int(record.get("level_min")), _as_int(record.get("level_max"))
        if level is not None:
            if lo is not None and level < lo:
                s -= 15.0
            elif hi is not None and level > hi:
                s += 5.0
            else:
                s += 20.0
        starts = record.get("start_position")
        if isinstance(starts, list) and here is not None and any(
            isinstance(sp, dict) and _as_int(sp.get("mapId")) == here for sp in starts
        ):
            s += 30.0
        if not record.get("steps"):
            s -= 5.0
    else:
        s -= 5.0
    if status is not None:
        s += 25.0 if status >= 2 else (5.0 if status == 1 else 0.0)
    return s


def select(observation: Dict[str, Any], level: Optional[int] = None,
           here: Optional[int] = None,
           limit: int = WORKING_SET) -> Tuple[List[int], List[int], List[Tuple[int, float]]]:
    """(working ids, backlog ids, all scored) for the current observation."""
    obs = observation if isinstance(observation, dict) else {}
    ids = _active_ids(obs)
    if not ids:
        return [], [], []
    recs, ready = _catalog(obs), _ready_ids(obs)
    lvl = level if level is not None else _level(obs)
    hmap = here if here is not None else _map_id(obs)
    scored = [(qid, score_quest(qid, _status_of(obs, qid), recs.get(qid), hmap, lvl, qid in ready))
              for qid in ids]
    scored.sort(key=lambda t: (-t[1], t[0]))
    working = [qid for qid, _ in scored[:max(1, limit)]]
    cur = obs.get("current_objective")
    cur_q = _as_int(cur.get("quest_id")) if isinstance(cur, dict) else None
    if cur_q is not None and cur_q not in working:
        working.append(cur_q)
    kept = set(working)
    return working, [qid for qid, _ in scored if qid not in kept], scored


def apply(observation: Dict[str, Any], level: Optional[int] = None,
          here: Optional[int] = None, limit: int = WORKING_SET) -> Dict[str, Any]:
    """Trim `quests_active` to the working set; record the backlog. No-op when small."""
    obs = observation if isinstance(observation, dict) else {}
    qa = obs.get("quests_active")
    if not isinstance(qa, dict) or len(qa) <= limit:
        return observation
    working, _, _ = select(obs, level=level, here=here, limit=limit)
    ws = set(working)
    trimmed = {k: v for k, v in qa.items() if _as_int(k) in ws}
    out = dict(obs)
    out["quests_active"] = trimmed
    out["quest_working_set"] = {"working": len(trimmed), "backlog": len(qa) - len(trimmed), "total": len(qa)}
    return out


def describe(observation: Dict[str, Any]) -> Optional[str]:
    """One line the model/planner can read about the stack, when it is large."""
    info = (observation if isinstance(observation, dict) else {}).get("quest_working_set")
    if isinstance(info, dict) and info.get("backlog"):
        return "quest stack: %d active, focusing on %d, %d in backlog" % (
            info.get("total"), info.get("working"), info.get("backlog"))
    return None


def self_check() -> None:
    small = {"quests_active": {"1": 1, "2": 1}, "level": 30}
    assert apply(small, limit=32) is small, "small stacks must be left alone"
    obs = {
        "map_id": 145490435, "level": 30,
        "quests_active": {str(i): 1 for i in range(1, 101)},
        "quests_catalog": [
            {"id": 5, "level_min": 1, "level_max": 10, "steps": [{"id": 1}],
             "start_position": [{"mapId": 145490435}]},
            {"id": 6, "level_min": 200, "level_max": 200, "steps": [{"id": 1}]},
            {"id": 7, "level_min": 1, "level_max": 200, "steps": [{"id": 1}]},
        ],
        "ready_objectives": [{"quest_id": 9}],
        "current_objective": {"quest_id": 77},
    }
    working, backlog, _ = select(obs, limit=5)
    assert 9 in working, "a claimable quest must be in the working set"
    assert 5 in working, "an on-map in-band quest must be in the working set"
    assert 6 not in working, "an out-of-level quest must not crowd the set"
    assert 77 in working, "the quest mid-objective must never be dropped"
    assert len(working) <= 6, len(working)
    assert len(working) + len(backlog) == 100, (len(working), len(backlog))
    trimmed = apply(obs, limit=5)
    assert len(trimmed["quests_active"]) == len(working), len(trimmed["quests_active"])
    assert trimmed["quest_working_set"]["backlog"] == 100 - len(working)
    assert describe(trimmed) and "backlog" in describe(trimmed)


if __name__ == "__main__":
    self_check()
    print("quest_manager self_check: PASS")
