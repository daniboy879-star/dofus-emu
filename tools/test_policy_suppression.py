#!/usr/bin/env python3
"""Tests for ranker suppression and disabled-ranker guard in policy_loop.select_action."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "dofus-network"))

from agent.policy_loop import select_action


def _fallback(obs, target, rel_feats):
    return {"tool": "state.snapshot", "args": {}}


def test_ranker_disabled_never_calls_model():
    calls = {"n": 0}

    def ranker_fn(rel_feats, legal_candidates):
        calls["n"] += 1
        return [(c, 0.9) for c in legal_candidates]

    candidates = [
        {"tool": "quest.advance", "args": {"npc_id": 1}, "pre": {"ok": True}},
        {"tool": "farm.start", "args": {"skill_id": 1}, "pre": {"ok": True}},
    ]
    obs = {"in_fight": False, "map_id": 10, "npcs": [{"id": 1}], "ui": {"dialog_open": True}}
    target = {"kind": "quest", "map_id": 10, "npc_id": 1}

    res = select_action(
        obs=obs,
        target=target,
        candidates=candidates,
        ranker_fn=ranker_fn,
        fallback_fn=_fallback,
        ranker_disabled=True,
    )

    assert calls["n"] == 0, f"ranker_fn called {calls['n']} times with ranker_disabled=True"
    assert res.source == "state_seeking_fallback", res.source
    assert res.chosen["tool"] == "state.snapshot"


def test_ranker_suppressed_on_disabled_tool():
    calls = {"n": 0}

    def ranker_fn(rel_feats, legal_candidates):
        calls["n"] += 1
        # Always prefer quest.advance with high confidence
        scored = []
        for c in legal_candidates:
            score = 0.95 if c.get("tool") == "quest.advance" else 0.1
            scored.append((c, score))
        return scored

    candidates = [
        {"tool": "quest.advance", "args": {"npc_id": 1}, "pre": {"ok": True}},
        {"tool": "farm.start", "args": {"skill_id": 1}, "pre": {"ok": True}},
    ]
    obs = {"in_fight": False, "map_id": 10, "npcs": [{"id": 1}], "ui": {"dialog_open": True}}
    target = {"kind": "quest", "map_id": 10, "npc_id": 1}

    res = select_action(
        obs=obs,
        target=target,
        candidates=candidates,
        ranker_fn=ranker_fn,
        fallback_fn=_fallback,
        ranker_disabled=False,
        ranker_disabled_tools=["quest.advance"],
    )

    assert calls["n"] == 1, f"expected 1 ranker call, got {calls['n']}"
    assert res.source == "ranker_suppressed", res.source
    assert res.chosen["tool"] == "state.snapshot"


def test_control_tool_not_weak_suppressed():
    """Control tools (state.snapshot, ui.*) must not be suppressed as weak tools."""

    def ranker_fn(rel_feats, legal_candidates):
        scored = []
        for c in legal_candidates:
            score = 0.99 if c.get("tool") == "ui.close_window" else 0.1
            scored.append((c, score))
        return scored

    candidates = [
        {"tool": "ui.close_window", "args": {"window": "inventory"}, "pre": {"ok": True}},
        {"tool": "quest.advance", "args": {"npc_id": 1}, "pre": {"ok": True}},
    ]
    obs = {"in_fight": False, "map_id": 10, "open_windows": 1}
    target = {"kind": "quest", "map_id": 10, "npc_id": 1}

    res = select_action(
        obs=obs,
        target=target,
        candidates=candidates,
        ranker_fn=ranker_fn,
        fallback_fn=_fallback,
        ranker_disabled=False,
        ranker_disabled_tools=["ui.close_window", "state.snapshot"],
    )

    # Control tool should not be suppressed by weak-tool disable list.
    assert res.source == "ranker", res.source
    assert res.chosen["tool"] == "ui.close_window"


if __name__ == "__main__":
    test_ranker_disabled_never_calls_model()
    test_ranker_suppressed_on_disabled_tool()
    test_control_tool_not_weak_suppressed()
    print("OK test_policy_suppression.py")
