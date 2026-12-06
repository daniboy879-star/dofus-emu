"""Model-first proposal in NNPlanner.plan_objective.

The head may offer its top tool when the rules did not candidate it, but only
when the shared arg plumbing (agent.planner_utils.args_for_tool) can build
real args for this objective. Empty args mean "not applicable here" -- a hunt
on a text-only objective must stay impossible no matter what the model wants.
"""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent.planner_nn import NNPlanner

REPO_ROOT = Path(__file__).resolve().parent.parent

FREEFORM = {"id": 14070, "type_id": 0, "type": "QuestObjectiveFreeForm",
            "params": {"parameter0": 715354}, "text": "Go to Albuera with Ayin Spyr"}
OBS = {"map_id": 147064834, "cell": 300, "inventory": {},
       "npcs": [{"npc_id": 3976, "cell": 10}],
       "map": {"exits": [{"direction": "left", "map_id": 145489923,
                          "blocked": False, "cells": [1]}],
               "groups": [{"monster_ids": [4194]}]}}
QUEST = {"id": 3841}


class _TopModel:
    """A model scoring the given tools by logit, everything else 0."""

    def __init__(self, scores):
        self.scores = dict(scores)

    def run(self, _inputs, feeds):  # noqa: ARG002 - one output, as ONNX gives
        import numpy as np
        names = [c["id"] for c in json.loads(
            (REPO_ROOT / "data" / "capabilities.json").read_text(encoding="utf-8"))["capabilities"]]
        return [np.asarray([[self.scores.get(name, 0.0) for name in names]])]


def _head(scores):
    class _Head(NNPlanner):
        def _ensure_model(self):
            self._model = _TopModel(scores)
            self._note = "test model"

    head = _Head()
    head._ensure_model()  # external callers (autopilot) trigger the load; plan_objective does not
    return head


class TestNNProposal(unittest.TestCase):
    def test_proposes_buildable_top_tool_rules_did_not_offer(self):
        planned = _head({"nav.goto": 10.0}).plan_objective(QUEST, 0, FREEFORM, OBS)
        tools = [c["tool"] for c in planned]
        self.assertEqual(tools[0], "nav.goto")
        self.assertEqual(planned[0]["args"], {"direction": "left"})
        # Rule candidates are kept, ranked below by their own scores.
        self.assertIn("quest.advance", tools)

    def test_proposes_top_buildable_tools_in_score_order(self):
        # On a hunt carrying an object_uid, nav.goto (10, via the map exit) and
        # inv.equip (5, via the uid) are buildable but not rule-offered;
        # ui.tap (3) is not buildable here (no menu param).
        hunt = {"id": 14071, "type_id": 6, "type": "QuestObjectiveFightMonster",
                "params": {"parameter0": 4194, "object_uid": 777}, "text": "Defeat 1 Popet"}
        planned = _head({"nav.goto": 10.0, "inv.equip": 5.0,
                         "ui.tap": 3.0}).plan_objective(QUEST, 0, hunt, OBS)
        tools = [c["tool"] for c in planned]
        self.assertEqual(tools[:2], ["nav.goto", "inv.equip"])
        self.assertNotIn("ui.tap", tools)
        self.assertEqual(planned[1]["args"], {"object_uid": 777})
        # The rule-offered hunt is still there, ranked by its own score.
        self.assertIn("fight.join", tools)

    def test_never_proposes_unbuildable_top_tools(self):
        planned = _head({"fight.join": 10.0, "farm.start": 9.0}).plan_objective(QUEST, 0, FREEFORM, OBS)
        tools = [c["tool"] for c in planned]
        self.assertNotIn("fight.join", tools)
        self.assertNotIn("farm.start", tools)

    def test_no_duplicate_when_rules_already_offer_top_tool(self):
        planned = _head({"quest.advance": 10.0}).plan_objective(QUEST, 0, FREEFORM, OBS)
        tools = [c["tool"] for c in planned]
        self.assertEqual(tools.count("quest.advance"), 1)
        self.assertEqual(tools[0], "quest.advance")

    def test_no_proposal_below_best_rule_option(self):
        # nav.goto is buildable but scored below the rule-offered quest.advance:
        # the model prefers the rule call, so nothing is invented.
        planned = _head({"quest.advance": 5.0, "nav.goto": 1.0}).plan_objective(QUEST, 0, FREEFORM, OBS)
        self.assertEqual([c["tool"] for c in planned], ["quest.advance"])
        # A tie with the best rule option does propose; the stable sort keeps
        # the rule candidate first on equal scores.
        planned = _head({"quest.advance": 5.0, "nav.goto": 5.0}).plan_objective(QUEST, 0, FREEFORM, OBS)
        self.assertEqual([c["tool"] for c in planned], ["quest.advance", "nav.goto"])

    def test_proposals_are_capped(self):
        from unittest import mock

        import agent.planner_utils as planner_utils

        names = [c["id"] for c in json.loads(
            (REPO_ROOT / "data" / "capabilities.json").read_text(encoding="utf-8"))["capabilities"]]
        unoffered = [n for n in names if n != "quest.advance"][:5]
        scores = {name: 10.0 - i for i, name in enumerate(unoffered)}
        with mock.patch.object(planner_utils, "args_for_tool", return_value={"x": 1}):
            planned = _head(scores).plan_objective(QUEST, 0, FREEFORM, OBS)
        tools = [c["tool"] for c in planned]
        # Rules offered quest.advance; exactly PROPOSAL_LIMIT more were added.
        self.assertEqual(len(planned), 4)
        self.assertEqual(tools[0], unoffered[0])

    def test_no_model_keeps_rule_order(self):
        class _Headless(NNPlanner):
            def _ensure_model(self):
                self._model = None

        headless = _Headless()
        headless._ensure_model()
        planned = headless.plan_objective(QUEST, 0, FREEFORM, OBS)
        self.assertEqual([c["tool"] for c in planned], ["quest.advance"])


if __name__ == "__main__":
    unittest.main()
