#!/usr/bin/env python3
"""Gate 3 measured policy must execute productive planner calls with ranker off."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "dofus-network"))

from agent.autopilot import Autopilot  # noqa: E402
from agent.policy_loop import select_action  # noqa: E402
from agent.runtime import ToolCall  # noqa: E402
from agent.state_seeker import state_seeking_fallback  # noqa: E402


def never_ranker(_rel, _legal):
    raise AssertionError("ranker called while ranker_disabled=True")


def main() -> None:
    cases = [
        ("farm.start", {"skill_id": 184}, {"kind": "farm"}, {"in_fight": False, "resources": [{"cell": 10}]}),
        ("fight.join", {"target_id": 7}, {"kind": "fight"}, {"in_fight": False, "groups": [{"id": 7}]}),
        ("nav.goto", {"map_id": 123}, {"kind": "nav"}, {"map_id": 100}),
        ("quest.advance", {"npc_id": 412}, {"kind": "quest"}, {"npcs": [{"id": 412}], "quest_active": True}),
    ]
    for tool, args, kind, obs in cases:
        call = ToolCall(tool, args)
        target = Autopilot._measured_build_target(None, obs, tool, call)
        assert target["action"] == tool, target
        assert target["args"] == args, target
        assert target["kind"] == kind["kind"], target
        illegal = {"tool": tool, "args": dict(args)}
        result = select_action(
            obs=obs,
            target=target,
            candidates=[{"tool": tool, "args": dict(args)}, {"tool": "state.snapshot", "args": {}}],
            ranker_fn=never_ranker,
            fallback_fn=state_seeking_fallback,
            ranker_disabled=True,
        )
        assert result.source == "state_seeking_fallback", (tool, result.source)
        assert result.chosen["tool"] == tool, (tool, result.chosen)
        assert result.chosen["args"] == args, (tool, result.chosen)
        assert len(result.all_annotated) == 2
        assert all("pre_vector" in row and "is_legal" in row for row in result.all_annotated)
        illegal_target = dict(target)
        illegal_obs = dict(obs)
        if tool == "farm.start":
            illegal_obs["in_fight"] = True
        elif tool == "fight.join":
            illegal_obs["in_fight"] = True
        elif tool == "quest.advance":
            illegal_obs["quest_active"] = False
        else:
            illegal = {"tool": "farm.start", "args": {"skill_id": 184}}
            illegal_obs = {"in_fight": True}
        masked = select_action(
            obs=illegal_obs,
            target=illegal_target,
            candidates=[illegal, {"tool": "state.snapshot", "args": {}}],
            ranker_fn=never_ranker,
            fallback_fn=state_seeking_fallback,
            ranker_disabled=True,
        )
        bad = next(row for row in masked.all_annotated if row["tool"] == illegal["tool"])
        assert bad["is_legal"] is False, (tool, bad)
        assert masked.chosen["tool"] != illegal["tool"] or tool == "nav.goto", (tool, illegal, masked.chosen, masked.relational_features)
    print("ok: farm.start/fight.join/nav.goto/quest.advance drive ranker-disabled; masks logged")


if __name__ == "__main__":
    main()
