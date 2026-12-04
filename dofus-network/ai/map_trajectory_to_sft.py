"""Map trajectory observations to the tool_sft_v3 42-dim feature space.

Dim meanings (observed from real tool_sft_v3 rows, per train_tool_policy_31.py):
  [0..3]   one-hot objective_type (0 kill,1 harvest,2 talk,3 explore)
  [4..6]   fight state / hp flags
  [7]      in_fight
  [8..10]  hp/ap/mp ratios
  [14]     map_known
  [16]     has_quest
  [17]     progress
  [19]     enemy_near
  [20]     has_target
  [25]     can_cast
  [30]     bags_full
  [31]     at_merchant
  [32]     near_hdv
  [33]     near_npc
  [34]     has_item
  [40]     tutorial_active
  [41]     step_index / 64

Only dims the original corpus actually fires on are populated; dims not
observed stay 0.0 (matching original sparse encoding).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

# 31-tool registry order (matches tool_policy_31.json sidecar)
REGISTRY_TOOLS = [
    "knowledge.search", "nav.goto", "nav.follow", "quest.list", "quest.advance",
    "farm.start", "farm.stop", "fight.join", "fight.pass", "inv.list", "inv.sell",
    "hdv.scan", "hdv.list", "chat.say", "state.snapshot", "safe.stop",
    "knowledge.remember", "knowledge.forget", "fight.state", "fight.plan",
    "fight.estimate", "hdv.buy", "inv.equip", "hdv.prices", "tap.interactive",
    "ui.tap", "ui.icons", "shop.buy", "ui.close_window", "ui.accept_window",
    "ui.press_escape",
]
REGISTRY_INDEX = {t: i for i, t in enumerate(REGISTRY_TOOLS)}

OBJECTIVE_TYPE_KIND = {
    # type_id -> 0 kill, 1 harvest, 2 talk, 3 explore
    0: 0, 6: 0, 14: 0, 16: 0, 45: 0,   # fight-in-place / kill
    5: 1,                              # harvest / gather
    1: 2, 9: 2,                        # talk / dialog
    4: 3,                              # discover map / explore
}
WIDTH = 42


def _hp_ratio(hp: Dict[str, Any], key: str, max_key: str) -> float:
    cur = hp.get(key)
    mx = hp.get(max_key)
    if cur is None or mx in (None, 0):
        return 0.0
    return min(1.0, float(cur) / float(mx))


def obs_to_features(obs: Dict[str, Any]) -> List[float]:
    """Convert a trajectory observation dict into a 42-dim tool_sft_v3 vector."""
    x = [0.0] * WIDTH

    char = obs.get("character") or {}
    position = obs.get("position") or {}
    hp = obs.get("hp") or {}
    co = obs.get("current_objective") or {}
    quests_active = obs.get("quests_active") or {}
    inv = obs.get("inventory") or {}
    items = inv.get("items") if isinstance(inv.get("items"), dict) else {}
    equipped = inv.get("equipped") if isinstance(inv.get("equipped"), dict) else {}
    all_items = {}
    if isinstance(items, dict):
        all_items.update(items)
    if isinstance(equipped, dict):
        all_items.update(equipped)
    map_info = obs.get("map") or {}
    npcs = map_info.get("npcs") or []
    groups = map_info.get("groups") or []
    tutorial = obs.get("tutorial") or {}

    # --- dims 0-3: objective_type one-hot (0 kill,1 harvest,2 talk,3 explore) ---
    obj_type_id = co.get("type_id")
    if obj_type_id is not None and obj_type_id in OBJECTIVE_TYPE_KIND:
        x[OBJECTIVE_TYPE_KIND[obj_type_id]] = 1.0

    # --- dims 4-6: fight state / hp flags ---
    in_fight = 1.0 if obs.get("in_fight") else 0.0
    x[7] = in_fight  # dim 7: in_fight

    # dims 4-6: fight state flags
    x[4] = 1.0 if in_fight else 0.0          # in fight flag
    x[5] = 1.0 if co.get("map_id") else 0.0   # has objective map
    x[6] = 1.0 if hp.get("life") and hp.get("max") and hp["life"] < hp["max"] * 0.5 else 0.0  # low hp

    # --- dims 8-10: hp/ap/mp ratios ---
    x[8] = _hp_ratio(hp, "life", "max")
    x[9] = _hp_ratio(hp, "ap", "ap") if hp.get("ap") else 0.0
    x[10] = _hp_ratio(hp, "mp", "mp") if hp.get("mp") else 0.0

    # --- dim 14: map_known ---
    neighbours = map_info.get("neighbours") or {}
    x[14] = 1.0 if neighbours else 0.0

    # --- dim 16: has_quest ---
    x[16] = 1.0 if (quests_active or co.get("quest_id")) else 0.0

    # --- dim 17: progress (step_index / max_steps) ---
    step = co.get("step") or co.get("step_id") or 0
    x[17] = min(1.0, float(step) / 8.0)

    # --- dim 19: enemy_near ---
    monster_groups = [g for g in groups if g.get("monster_ids")]
    x[19] = 1.0 if monster_groups else 0.0

    # --- dim 20: has_target ---
    x[20] = 1.0 if co.get("type_id") is not None else 0.0

    # --- dim 25: can_cast ---
    x[25] = 1.0 if (hp.get("ap") or 0) > 0 else 0.0

    # --- dim 30: bags_full ---
    capacity = inv.get("capacity") if isinstance(inv, dict) else 0
    n_items = len(all_items) if isinstance(all_items, dict) else 0
    x[30] = 1.0 if capacity and n_items >= capacity else 0.0

    # --- dim 31: at_merchant ---
    merchants = [n for n in npcs if n.get("quests_to_start") or n.get("has_question") or n.get("has_exclamation")]
    x[31] = 1.0 if merchants else 0.0

    # --- dim 32: near_hdv ---
    # hdv maps typically have merchants; reuse npc presence as proxy
    x[32] = 1.0 if npcs else 0.0

    # --- dim 33: near_npc ---
    x[33] = 1.0 if npcs else 0.0

    # --- dim 34: has_item ---
    x[34] = 1.0 if all_items else 0.0

    # --- dim 40: tutorial_active ---
    x[40] = 1.0 if tutorial.get("active") else 0.0

    # --- dim 41: step_index / 64 ---
    x[41] = min(1.0, float(step) / 64.0)

    return x


def step_row_to_jsonl(rec: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Convert a trajectory step row into tool_sft_v3 jsonl row."""
    if rec.get("kind") != "step":
        return None
    if not rec.get("ok"):
        return None
    tool = rec.get("tool")
    if tool not in REGISTRY_INDEX:
        return None
    obs = rec.get("observation")
    if not isinstance(obs, dict):
        return None

    co = obs.get("current_objective") or {}
    step_index = co.get("step") or co.get("step_id") or 0
    quest_level = (obs.get("character") or {}).get("level", 1)
    x = obs_to_features(obs)
    y = REGISTRY_INDEX[tool]

    return {
        "ep": rec.get("instance", "traj"),
        "t": rec.get("ts", 0),
        "quest_id": str(co.get("quest_id") or ""),
        "step": int(step_index),
        "objective_type": int(co.get("type_id") or -1),
        "x": x,
        "y": y,
        "tool": tool,
        "source": "trajectory",
    }


def main(argv: Optional[list[str]] = None) -> int:
    import glob
    import random

    args = argv or sys.argv[1:]
    traj_dir = Path("trajectories")
    out_train = Path("data/tool_sft_v3/traj_mapped_train.jsonl")
    out_val = Path("data/tool_sft_v3/traj_mapped_val.jsonl")

    rows: List[Dict[str, Any]] = []
    files = sorted(glob.glob(str(traj_dir / "*.jsonl")))
    kept = dropped = 0
    for path in files:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                row = step_row_to_jsonl(rec)
                if row is None:
                    dropped += 1
                    continue
                rows.append(row)
                kept += 1

    print("files %d  kept %d  dropped %d" % (len(files), kept, dropped))
    if not rows:
        print("No rows mapped", file=sys.stderr)
        return 1

    rng = random.Random(7)
    rng.shuffle(rows)
    n_train = int(len(rows) * 0.8)
    train_rows = rows[:n_train]
    val_rows = rows[n_train:]

    def write_jsonl(path: Path, data: List[Dict[str, Any]]) -> None:
        with path.open("w", encoding="utf-8") as fh:
            for r in data:
                fh.write(json.dumps(r, separators=(",", ":")) + "\n")

    write_jsonl(out_train, train_rows)
    write_jsonl(out_val, val_rows)
    print("wrote %s: %d rows" % (out_train, len(train_rows)))
    print("wrote %s: %d rows" % (out_val, len(val_rows)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
