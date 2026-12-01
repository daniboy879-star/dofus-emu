"""Deterministic state-seeking fallback with livelock & repeat escalation guards."""
from collections import deque
import json
from typing import Any

STUCK_THRESHOLD = 4
MAX_REPEAT = 3
LADDER = ["ui.close_window", "state.snapshot", "nav.goto", "quest.advance"]
_recent: deque[tuple[str, str]] = deque(maxlen=8)


def _key(tool: str, args: dict[str, Any]) -> tuple[str, str]:
    return (tool, json.dumps(args, sort_keys=True, separators=(",", ":")))


def escalate(tool: str, obs: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    i = LADDER.index(tool) if tool in LADDER else -1
    for cand in LADDER[i + 1:]:
        if cand == "ui.close_window" and not obs.get("open_windows"):
            continue
        if cand == "nav.goto":
            tgt = obs.get("nearest_exit") or obs.get("last_known_map")
            if not tgt or tgt == obs.get("map_id"):
                continue
            return cand, {"map_id": tgt}
        if cand == "quest.advance":
            return cand, {}
        return cand, {}
    return "state.snapshot", {}


def finalize(tool: str, args: dict[str, Any], obs: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    if tool == "ui.close_window" and not obs.get("open_windows"):
        tool, args = escalate(tool, obs)
    k = _key(tool, args)
    if _recent.count(k) >= MAX_REPEAT:
        tool, args = escalate(tool, obs)
        k = _key(tool, args)
    _recent.append(k)
    return tool, args


def state_seeking_fallback(
    obs: dict[str, Any],
    target: dict[str, Any],
    rel_feats: dict[str, Any],
) -> dict[str, Any]:
    """Deterministic steering when no goal-directed candidate is legal or confident."""
    tool, args = "state.snapshot", {}

    if rel_feats.get("steps_since_world_change", 0) >= STUCK_THRESHOLD:
        if rel_feats.get("dialog_open") and obs.get("open_windows"):
            tool, args = "ui.close_window", {}
        else:
            tool, args = "state.snapshot", {}
    elif target.get("action") not in (None, "", "state.snapshot") and rel_feats.get("target_action_legal", True):
        # The rule/planner candidate remains the primary driver in measured mode.
        # Predicates have already masked it legal; do not replace every productive
        # farm/fight/quest action with a read merely because the ranker is off.
        # An explicitly masked planner action must never bypass the predicate gate.
        tool = str(target["action"])
        raw_args = target.get("args")
        args = dict(raw_args) if isinstance(raw_args, dict) else {}
    elif not rel_feats.get("on_target_map") and target.get("map_id") is not None and target.get("map_id") != obs.get("map_id"):
        tool, args = "nav.goto", {"map_id": target["map_id"]}
    elif target.get("kind") == "quest" and rel_feats.get("target_action_legal", True):
        if rel_feats.get("target_npc_visible") and not rel_feats.get("dialog_open"):
            tool, args = "quest.advance", {"npc_id": target["npc_id"]}
        elif not rel_feats.get("target_npc_visible") and target.get("npc_cell") is not None:
            tool, args = "nav.goto", {"cell_id": target["npc_cell"]}
    elif target.get("kind") == "farm" and not rel_feats.get("interactive_in_range"):
        if target.get("resource_cell") is not None:
            tool, args = "nav.goto", {"cell_id": target["resource_cell"]}

    tool, args = finalize(tool, args, obs)
    return {"tool": tool, "args": args}
