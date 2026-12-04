"""Map trajectory step rows to tool_sft_v3 format using the real feature pipeline.

Uses agent.foresight.features_of() which calls objective_features(flatten(obs))
— the identical encoding that produced data/tool_sft_v3/train.jsonl.

Output:
  data/tool_sft_v3/traj_mapped_train.jsonl
  data/tool_sft_v3/traj_mapped_val.jsonl

Each row: {"ep","t","quest_id","step","objective_type","x":[42 floats],"y":int,"tool":str,"source":"trajectory"}
"""

from __future__ import annotations

import glob
import json
import random
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent.foresight import features_of  # noqa: E402

TRAJ_DIR = REPO_ROOT / "trajectories"
OUT_DIR = REPO_ROOT / "data" / "tool_sft_v3"
TRAIN_OUT = OUT_DIR / "traj_mapped_train.jsonl"
VAL_OUT = OUT_DIR / "traj_mapped_val.jsonl"
TRAIN_FRAC = 0.8
SEED = 7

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

    vec = features_of(obs, {"t": rec.get("ts", 0)})
    if vec is None or len(vec) != 42:
        return None

    co = obs.get("current_objective") or {}
    step_index = co.get("step") or co.get("step_id") or 0
    y = REGISTRY_INDEX[tool]

    return {
        "ep": rec.get("instance", "traj"),
        "t": rec.get("ts", 0),
        "quest_id": str(co.get("quest_id") or ""),
        "step": int(step_index),
        "objective_type": int(co.get("type_id") or -1),
        "x": [float(v) for v in vec],
        "y": y,
        "tool": tool,
        "source": "trajectory",
    }


def main() -> int:
    rows: List[Dict[str, Any]] = []
    files = sorted(glob.glob(str(TRAJ_DIR / "*.jsonl")))
    kept = dropped = 0
    no_features = 0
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
                if row.get("x") is None:
                    no_features += 1
                    continue
                rows.append(row)
                kept += 1

    print("files %d  kept %d  dropped %d  no_features %d" % (len(files), kept, dropped, no_features))
    if not rows:
        print("No rows mapped", file=sys.stderr)
        return 1

    rng = random.Random(SEED)
    rng.shuffle(rows)
    n_train = int(len(rows) * TRAIN_FRAC)
    train_rows = rows[:n_train]
    val_rows = rows[n_train:]

    def write_jsonl(path: Path, data: List[Dict[str, Any]]) -> None:
        with path.open("w", encoding="utf-8") as fh:
            for r in data:
                fh.write(json.dumps(r, separators=(",", ":")) + "\n")

    write_jsonl(TRAIN_OUT, train_rows)
    write_jsonl(VAL_OUT, val_rows)
    print("wrote %s: %d rows" % (TRAIN_OUT, len(train_rows)))
    print("wrote %s: %d rows" % (VAL_OUT, len(val_rows)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
