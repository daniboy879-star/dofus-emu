"""A fallback proposal must pass through the real action lifecycle."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from agent.autopilot import Autopilot
from agent.jsonio import iter_rows


class _Runtime:
    def __init__(self):
        self.instance = "fallback-fixture"
        self.policy = SimpleNamespace(
            choose=lambda goal, obs, tools: None,
            last_no_call="the fixture policy cannot express this goal")
        self.obs = {
            "in_world": True, "map_id": 10340, "cell": 300,
            "position": {"map_id": 10340, "cell": 300},
            "map_info": {"npcs": [{"cell": 315}]},
        }
        self.calls = []
        self.executor = SimpleNamespace(execute=self.execute)

    def current_observation(self):
        return dict(self.obs), 0.0, "cache"

    def observe(self, obs, source="live"):
        return None

    def note_observation(self, obs):
        return None

    def execute(self, tool, args, **kwargs):
        self.calls.append((tool, dict(args)))
        if tool == "nav.goto" and "cell" in args:
            self.obs["cell"] = args["cell"]
            self.obs["position"] = dict(self.obs["position"], cell=args["cell"])
        return SimpleNamespace(
            ok=True, error=None,
            data={"response": {"result": {"ok": True}},
                  "snapshot": dict(self.obs)})


class AutopilotFallbackTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="autopilot-fallback-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.runtime = _Runtime()
        self.pilot = Autopilot(
            runtime=self.runtime, goals=["auto"],
            log_path=self.root / "autopilot.jsonl", stop_file=self.root / "STOP",
            max_steps=2, steps_per_goal=4, minutes=0,
            interval=0.0, think_s=0.0, preflight=False, dry_run=False)
        self.pilot.controller.state_dir = self.root

    def rows(self):
        return list(iter_rows(self.pilot.log_path))

    def test_a_proposal_consumes_no_step_and_has_no_success_record(self):
        self.assertTrue(self.pilot._play_fallback(self.runtime.obs, "auto"))
        self.assertEqual(self.runtime.calls, [])
        self.assertEqual(self.pilot._index, 0)
        self.assertEqual(self.pilot._step_total, 0)
        self.assertEqual(self.rows(), [])
        self.assertEqual(self.pilot._forced_call.tool, "nav.goto")
        self.assertEqual(self.pilot._forced_call.args, {"cell": 315})

    def test_the_loop_dispatches_and_verifies_the_proposed_action_once(self):
        with patch("agent.autopilot._pause_owner", return_value=True), \
                patch("agent.autopilot._rest_owner", return_value=True):
            summary = self.pilot._run()
        self.assertEqual(self.runtime.calls, [("nav.goto", {"cell": 315})])
        steps = [row for row in self.rows() if "kind" not in row]
        self.assertEqual([row["tool"] for row in steps], ["-", "nav.goto"])
        self.assertEqual(steps[1]["verdict"], "advanced")
        self.assertTrue(steps[1]["ok"])
        self.assertEqual(summary["steps"], 2)
        self.assertEqual(summary["world_changes"], 1)
        self.assertIsNone(self.pilot._forced_call)
        self.assertEqual(self.pilot._forced_reason, "")

    def test_stop_between_proposal_and_dispatch_records_no_imaginary_action(self):
        propose = self.pilot._play_fallback

        def propose_then_stop(obs, goal):
            queued = propose(obs, goal)
            self.pilot.stop_file.write_text("stop", encoding="utf-8")
            return queued

        self.pilot._play_fallback = propose_then_stop
        summary = self.pilot._run()
        self.assertEqual(self.runtime.calls, [])
        steps = [row for row in self.rows() if "kind" not in row]
        self.assertEqual([row["tool"] for row in steps], ["-"])
        self.assertEqual(summary["steps"], 1)
        self.assertIn("stop file", summary["reason"])
        self.assertIsNone(self.pilot._forced_call)
        self.assertEqual(self.pilot._forced_reason, "")

    def test_an_unplannable_order_does_not_become_an_autonomous_goal(self):
        self.assertFalse(self.pilot._play_fallback(self.runtime.obs, "open inventory"))
        self.assertIsNone(self.pilot._forced_call)
        self.assertEqual(self.rows(), [])


if __name__ == "__main__":
    unittest.main()
