#!/usr/bin/env python3
"""Live-readiness regression checks for agent.autopilot."""
from __future__ import annotations

import os
import subprocess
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
        self.policy = type(
            "P", (), {"choose": lambda *a, **k: ToolCall("state.snapshot", {}, "g"), "store": None}
        )()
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


def test_no_bridge_exit_code_3():
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        env = dict(os.environ)
        env["LOCALAPPDATA"] = str(tmp / "localappdata")
        env["AUTOPILOT_BRIDGE_WAIT_S"] = "0"
        env["XDG_DATA_HOME"] = str(tmp / "xdg")
        env["HOME"] = str(tmp / "home")
        (tmp / "home").mkdir(parents=True, exist_ok=True)
        cmd = [
            sys.executable, "-m", "agent.autopilot",
            "--goal", "test", "--steps", "1",
            "--log", str(tmp / "a.jsonl"),
            "--stop-file", str(tmp / "STOP"),
            "--instance", "test-no-bridge",
        ]
        proc = subprocess.run(cmd, cwd=str(DN), env=env, capture_output=True, text=True, timeout=60)
        out = (proc.stdout or "") + "\n" + (proc.stderr or "")
        assert proc.returncode == 3, f"expected exit 3, got {proc.returncode}\n{out}"
        assert "no client bridge answering" in out.lower() or "fatal" in out.lower(), out
        assert "C:\\Users" not in out and "%LOCALAPPDATA%" not in out, out


def test_login_grace_default_and_env_parsed():
    old = os.environ.get("AUTOPILOT_LOGIN_GRACE_S")
    old_wait = os.environ.get("AUTOPILOT_BRIDGE_WAIT_S")
    try:
        os.environ["AUTOPILOT_LOGIN_GRACE_S"] = "0"
        pilot = Autopilot(runtime=DummyRuntime(), goals=["g"], dry_run=True)
        assert pilot.dry_run is True
        os.environ["AUTOPILOT_LOGIN_GRACE_S"] = "not-a-number"
        pilot2 = Autopilot(runtime=DummyRuntime(), goals=["g"], dry_run=True)
        assert pilot2.dry_run is True
        # Invalid wait env must not crash defensive parsing.
        os.environ["AUTOPILOT_BRIDGE_WAIT_S"] = "not-a-number"
        pilot2._warn_if_no_bridge()  # dry-run returns early; should not crash
    finally:
        if old is None:
            os.environ.pop("AUTOPILOT_LOGIN_GRACE_S", None)
        else:
            os.environ["AUTOPILOT_LOGIN_GRACE_S"] = old
        if old_wait is None:
            os.environ.pop("AUTOPILOT_BRIDGE_WAIT_S", None)
        else:
            os.environ["AUTOPILOT_BRIDGE_WAIT_S"] = old_wait


def test_measured_flags_parsed_from_env():
    old = {
        "RANKER_DISABLED": os.environ.get("RANKER_DISABLED"),
        "GATE3_MEASURED": os.environ.get("GATE3_MEASURED"),
        "MEASURED_OUT": os.environ.get("MEASURED_OUT"),
    }
    try:
        os.environ["RANKER_DISABLED"] = "1"
        os.environ["GATE3_MEASURED"] = "1"
        os.environ["MEASURED_OUT"] = "out.jsonl"
        parser = build_parser()
        args = parser.parse_args(["--goal", "x"])
        assert args.ranker_disabled is True
        assert args.gate3_measured is True
        assert args.measured_out == "out.jsonl"
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def test_measured_decision_builds_target_with_args_kind():
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "measured.jsonl"
        pilot = Autopilot(
            runtime=DummyRuntime(), goals=["test goal"],
            measured_out=out, ranker_disabled=True, gate3_measured=True,
            measured_build_hash="test-build",
        )
        call = ToolCall("quest.advance", {"quest_id": 7, "objective_id": 9, "npc_id": 3}, "g")
        measured_call, _dr, decision_id = pilot._measured_decision(
            {"map_id": 1, "in_dialog": True}, "test goal", call
        )
        assert decision_id and measured_call is not None
        target = pilot._measured_pending[decision_id]["target"]
        assert target.get("kind") == "quest"
        args = target.get("args")
        assert isinstance(args, dict)
        assert args.get("quest_id") == 7 and args.get("objective_id") == 9
        # defensive: malformed call args should not crash
        bad = ToolCall("quest.advance", None, "g")  # type: ignore[arg-type]
        mc2, _dr2, did2 = pilot._measured_decision({"map_id": 1}, "g", bad)
        assert did2 and mc2 is not None


def test_measured_ingest_tolerates_malformed_messages():
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "measured.jsonl"
        pilot = Autopilot(
            runtime=DummyRuntime(), goals=["g"],
            measured_out=out, ranker_disabled=True, gate3_measured=True,
            measured_build_hash="test-build",
        )
        pilot._measured_ingest_inbound(None)  # type: ignore[arg-type]
        pilot._measured_ingest_inbound("bad")  # type: ignore[arg-type]
        pilot._measured_ingest_inbound(123)  # type: ignore[arg-type]
        pilot._measured_ingest_inbound({"no_type": True})
        pilot._measured_scan_inbound({"nested": [{"_messageType": "X"}]})
        pilot._measured_scan_inbound([{"_messageType": "Y", "a": 1}, "bad"])


def test_dry_run_with_fake_bridge_does_not_crash():
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        env = dict(os.environ)
        env["LOCALAPPDATA"] = str(tmp / "localappdata")
        env["AUTOPILOT_BRIDGE_WAIT_S"] = "0"
        env["XDG_DATA_HOME"] = str(tmp / "xdg")
        env["HOME"] = str(tmp / "home")
        (tmp / "home").mkdir(parents=True, exist_ok=True)
        cmd = [
            sys.executable, "-m", "agent.autopilot",
            "--goal", "test", "--steps", "1", "--dry-run",
            "--log", str(tmp / "a.jsonl"),
            "--stop-file", str(tmp / "STOP"),
            "--instance", "test-dry-run-no-bridge",
        ]
        proc = subprocess.run(cmd, cwd=str(DN), env=env, capture_output=True, text=True, timeout=60)
        out = (proc.stdout or "") + "\n" + (proc.stderr or "")
        assert proc.returncode != 3, f"dry-run should not fail with no-bridge exit 3\n{out}"


def main():
    test_no_bridge_exit_code_3()
    test_login_grace_default_and_env_parsed()
    test_measured_flags_parsed_from_env()
    test_measured_decision_builds_target_with_args_kind()
    test_measured_ingest_tolerates_malformed_messages()
    test_dry_run_with_fake_bridge_does_not_crash()
    print("ok")


if __name__ == "__main__":
    main()
