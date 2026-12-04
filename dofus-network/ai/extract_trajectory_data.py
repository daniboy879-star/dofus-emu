"""Extract labeled (observation -> tool) training data from trajectory step rows.

Reads every *.jsonl in dofus-network/trajectories/, keeps ``kind == "step"`` rows
with ``ok == True`` and a tool in the 31-tool registry, converts each
observation to a 42-dim feature vector via ``agent.features.objective_features``,
and writes train/val JSONL in the same format as ``data/tool_sft_v3/train.jsonl``.

Output:
  data/tool_sft_v3/traj_train.jsonl   (80%)
  data/tool_sft_v3/traj_val.jsonl     (20%)

Each row: {"ep","t","quest_id","step","objective_type","x":[42 floats],"y":int,"tool":str,...}
"""

from __future__ import annotations

import glob
import json
import math
import random
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent.features import (  # noqa: E402
    FEATURE_COUNT, OBJECTIVE_TYPES, TOOL_INDEX, objective_features,
)

TRAJ_DIR = REPO_ROOT / "trajectories"
OUT_DIR = REPO_ROOT / "data" / "tool_sft_v3"
TRAIN_OUT = OUT_DIR / "traj_train.jsonl"
VAL_OUT = OUT_DIR / "traj_val.jsonl"
TRAIN_FRAC = 0.8
SEED = 7

# Tool index mapping for the 31-tool registry (matches tool_policy_31.json sidecar)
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


def state_from_observation(obs: Dict[str, Any]) -> Dict[str, Any]:
    """Flatten a trajectory observation into the state dict objective_features expects."""
    char = obs.get("character") or {}
    position = obs.get("position") or {}
    inv = obs.get("inventory") or {}
    items = inv.get("items") if isinstance(inv.get("items"), dict) else {}
    equipped = inv.get("equipped") if isinstance(inv.get("equipped"), dict) else {}
    all_items = {}
    if isinstance(items, dict):
        all_items.update(items)
    if isinstance(equipped, dict):
        all_items.update(equipped)
    return {
        "inventory": all_items,
        "map_id": obs.get("map", {}).get("map_id")
        or position.get("map_id")
        or obs.get("map_id"),
        "level": char.get("level", 1),
        "objectives_completed": obs.get("objectives_completed", 0),
        "quests_completed": obs.get("quests_finished", 0),
        "quests_active": obs.get("quests_active", {}) or {},
        "inventory_capacity": inv.get("capacity", 0),
        "kamas": obs.get("kamas", 0) or inv.get("kamas", 0),
    }


def objective_from_observation(obs: Dict[str, Any]) -> Dict[str, Any]:
    co = obs.get("current_objective") or {}
    return {
        "type": co.get("type"),
        "params": co.get("params", {}) or {},
        "map_id": co.get("map_id"),
        "coords": co.get("coords"),
    }


def extract_rows() -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    files = sorted(glob.glob(str(TRAJ_DIR / "*.jsonl")))
    kept = dropped_nok = dropped_unk_tool = dropped_no_obj = 0
    tool_counter: Counter[str] = Counter()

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
                if rec.get("kind") != "step":
                    continue
                if not rec.get("ok"):
                    dropped_nok += 1
                    continue
                tool = rec.get("tool")
                if tool not in REGISTRY_INDEX:
                    dropped_unk_tool += 1
                    continue
                obs = rec.get("observation")
                if not isinstance(obs, dict):
                    dropped_no_obj += 1
                    continue

                co = obs.get("current_objective") or {}
                step_index = co.get("step") or co.get("step_id") or 0
                quest_level = obs.get("character", {}).get("level", 1)
                ctx = {"streak": 0, "last_ok": None, "last_tool": None,
                       "last_note": None, "obs_kind": "fresh"}

                try:
                    vec = objective_features(
                        objective_from_observation(obs),
                        int(quest_level),
                        int(step_index),
                        state_from_observation(obs),
                        ctx,
                    )
                except Exception:
                    dropped_no_obj += 1
                    continue

                if len(vec) != FEATURE_COUNT:
                    dropped_no_obj += 1
                    continue

                y = REGISTRY_INDEX[tool]
                rows.append({
                    "ep": rec.get("instance", "traj"),
                    "t": rec.get("ts", 0),
                    "quest_id": str(co.get("quest_id") or ""),
                    "step": int(co.get("step") or 0),
                    "objective_type": int(co.get("type_id") or -1),
                    "x": [float(v) for v in vec],
                    "y": y,
                    "tool": tool,
                    "source": "trajectory",
                })
                tool_counter[tool] += 1
                kept += 1

    print(f"trajectory files: {len(files)}")
    print(f"kept ok=True rows: {kept}")
    print(f"dropped ok=False: {dropped_nok}")
    print(f"dropped unknown tool: {dropped_unk_tool}")
    print(f"dropped no objective: {dropped_no_obj}")
    print()
    print("tool distribution (extracted):")
    for t, c in tool_counter.most_common():
        print(f"  {t:22s} {c:6d}")
    print()
    return rows


def write_jsonl(rows: List[Dict[str, Any]], path: Path) -> None:
    with path.open("w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, separators=(",", ":")) + "\n")


def main() -> int:
    rows = extract_rows()
    if not rows:
        print("No rows extracted", file=sys.stderr)
        return 1

    rng = random.Random(SEED)
    rng.shuffle(rows)
    n_train = int(len(rows) * TRAIN_FRAC)
    train_rows = rows[:n_train]
    val_rows = rows[n_train:]

    write_jsonl(train_rows, TRAIN_OUT)
    write_jsonl(val_rows, VAL_OUT)
    print(f"wrote {TRAIN_OUT}: {len(train_rows)} rows")
    print(f"wrote {VAL_OUT}: {len(val_rows)} rows")
    return 0


if __name__ == "__main__":
    sys.exit(main())
