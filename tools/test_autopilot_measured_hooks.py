#!/usr/bin/env python3
"""Offline smoke test for Gate 3 measured hooks in agent.autopilot."""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
DN = REPO / "dofus-network"
for p in (str(DN), str(REPO)):
    if p not in sys.path:
        sys.path.insert(0, p)

from agent.autopilot import Autopilot, build_parser  # noqa: E402
from agent.runtime import ToolCall  # noqa: E402


class DummyExecutor:
    def __init__(self):
        self.store = None

    def execute(self, tool, args, **kwargs):
        class R:
            ok = True
            error = None
            data = {"snapshot": {"map_id": 1, "cell": 2, "in_world": True}}

        return R()

    def snapshot(self, instance=None):
        return {"map_id": 1, "cell": 2, "in_world": True}


class DummyRuntime:
    def __init__(self):
        self.instance = "default"
        self.policy = type("P", (), {"choose": lambda *a, **k: ToolCall("state.snapshot", {}, "g"), "store": None})()
        self.executor = DummyExecutor()
        self.last_observation = None
        self.last_observation_ts = 0.0

    def current_observation(self):
        if self.last_observation is None:
            return None, None, "call"
        return self.last_observation, 0.0, "carried"

    def note_observation(self, observation):
        self.last_observation = dict(observation)
        self.last_observation_ts = 1.0
        return True

    def observe(self, observation, goal=None, source="live"):
        self.last_observation = dict(observation)
        self.last_observation_ts = 1.0
        return observation


def test_parser_flags():
    parser = build_parser()
    args = parser.parse_args(["--goal", "x", "--measured-out", "out.jsonl", "--ranker-disabled", "--gate3-measured"])
    assert args.measured_out == "out.jsonl"
    assert args.ranker_disabled is True
    assert args.gate3_measured is True


def test_env_flags(monkeypatch=None):
    old_r = os.environ.get("RANKER_DISABLED")
    old_g = os.environ.get("GATE3_MEASURED")
    try:
        os.environ["RANKER_DISABLED"] = "1"
        os.environ["GATE3_MEASURED"] = "1"
        parser = build_parser()
        args = parser.parse_args(["--goal", "x"])
        assert args.ranker_disabled is True
        assert args.gate3_measured is True
    finally:
        if old_r is None:
            os.environ.pop("RANKER_DISABLED", None)
        else:
            os.environ["RANKER_DISABLED"] = old_r
        if old_g is None:
            os.environ.pop("GATE3_MEASURED", None)
        else:
            os.environ["GATE3_MEASURED"] = old_g


def test_autopilot_measured_hooks():
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "transitions.jsonl"
        pilot = Autopilot(
            runtime=DummyRuntime(),
            goals=["test goal"],
            measured_out=out,
            ranker_disabled=True,
            gate3_measured=True,
            measured_build_hash="test-build",
        )
        assert pilot._gate3_measured is True
        assert pilot._ranker_disabled is True
        assert pilot._measured_logger is not None
        assert pilot._target_enricher is not None
        assert isinstance(pilot._measured_probes, dict)

        # Decision hook: enrich target, select_action(ranker_disabled=True), log masked candidates.
        call = ToolCall("quest.advance", {"quest_id": 1, "objective_id": 2}, "test goal")
        measured_call, decision_result, decision_id = pilot._measured_decision(
            {"map_id": 1, "in_dialog": True}, "test goal", call
        )
        assert decision_id
        assert decision_result is not None
        assert getattr(decision_result, "source", None) in {
            "ranker", "ranker_suppressed", "state_seeking_fallback", "conformal_fallback"
        }
        assert measured_call.tool in {"quest.advance", "state.snapshot", "ui.close_window", "nav.goto"}

        # Inbound primus hook feeds open probes; open a probe explicitly for deterministic smoke.
        probe_id = "probe-smoke"
        pilot._measured_open_probe(probe_id, {"in_dialog": True}, {"quest_id": 1, "objective_id": 2})
        assert probe_id in pilot._measured_probes
        pilot._measured_ingest_inbound({"_messageType": "QuestObjectiveValidatedMessage", "objectiveId": 2})
        probe = pilot._measured_probes[probe_id]
        assert len(probe.frames) >= 1

        # Flush should write executed + masked-out rows
        pilot._measured_pending[probe_id] = {
            "decision_id": probe_id,
            "state": {"map_id": 1},
            "target": {"quest_id": 1},
            "decision_result": decision_result,
            "call": measured_call,
            "goal": "test goal",
        }
        assert pilot._measured_last_failure_class == "none"
        assert pilot._measured_steps_since_world_change == 0
        pilot._measured_flush(probe_id, "world_changed", {"changed_keys": ["quest"]}, activity="smoke")
        assert out.exists()
        rows = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines() if line.strip()]
        assert any(r.get("executed") is True for r in rows)
        assert all(r.get("provenance") == "measured" for r in rows)

        # t-1 state: the flushed outcome is the next decision's input, not a constant.
        assert pilot._measured_last_failure_class != "none", pilot._measured_last_failure_class
        prev = pilot._measured_last_failure_class
        _, decision_result2, _ = pilot._measured_decision(
            {"map_id": 1, "in_dialog": True}, "test goal", call)
        rel = getattr(decision_result2, "relational_features", {}) or {}
        assert rel.get("last_failure_class") == prev, rel.get("last_failure_class")
        assert rel.get("steps_since_world_change") == pilot._measured_steps_since_world_change

        # A later no-change decision increments the stale counter instead of resetting it.
        # No probe attached: the flush path must still advance t-1 state.
        probe2 = "probe-smoke-2"
        pilot._measured_pending[probe2] = {
            "decision_id": probe2,
            "seq": pilot._measured_decision_index,
            "state": {"map_id": 1},
            "target": {"quest_id": 1},
            "decision_result": decision_result2,
            "call": measured_call,
            "goal": "test goal",
        }
        pilot._measured_flush(probe2, "noop", {"changed_keys": []}, activity="smoke")
        assert pilot._measured_steps_since_world_change >= 1

        # An older decision flushing late cannot overwrite a newer outcome.
        stale = "probe-stale"
        pilot._measured_pending[stale] = {
            "decision_id": stale,
            "seq": 0,
            "state": {"map_id": 1},
            "target": {"quest_id": 1},
            "decision_result": decision_result,
            "call": measured_call,
            "goal": "test goal",
        }
        before = pilot._measured_last_failure_class
        pilot._measured_flush(stale, "noop", {"changed_keys": []}, activity="smoke")
        assert pilot._measured_last_failure_class == before


def main():
    test_parser_flags()
    test_env_flags()
    test_autopilot_measured_hooks()
    print("ok")


if __name__ == "__main__":
    main()
