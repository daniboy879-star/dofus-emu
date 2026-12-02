"""Relational delta features for world-state grounding."""
from typing import Any, Dict


def compute_relational_features(
    obs: Dict[str, Any],
    target: Dict[str, Any] | None = None,
    last_failure_class: str = "none",
    steps_since_world_change: int = 0,
) -> Dict[str, Any]:
    """Compute relational grounding features from raw observation + target state."""
    t = target or {}
    cur_map = obs.get("map_id") or obs.get("map")
    tgt_map = t.get("map_id")
    npcs = obs.get("npcs") or []
    tgt_npc = t.get("npc_id")
    ui = obs.get("ui") if isinstance(obs.get("ui"), dict) else {}
    resources = obs.get("resources") or obs.get("interactives") or []

    dialog = obs.get("dialog") if isinstance(obs.get("dialog"), dict) else {}
    dialog_open = bool(
        ui.get("dialog_open")
        or obs.get("dialog_open")
        or obs.get("in_dialog")
        or dialog.get("open")
        or obs.get("dialog_options")
    )
    return {
        "on_target_map": bool(cur_map is not None and tgt_map is not None and cur_map == tgt_map),
        "target_npc_visible": bool(tgt_npc is not None and any(
            (n.get("id") == tgt_npc if isinstance(n, dict) else n == tgt_npc) for n in npcs
        )),
        "dialog_open": dialog_open,
        "interactive_in_range": bool(len(resources) > 0),
        "last_failure_class": str(last_failure_class or "none"),
        "steps_since_world_change": int(steps_since_world_change),
    }
