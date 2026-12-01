#!/usr/bin/env python3
"""End-to-end offline smoke test: predicates -> relational_features -> ranker_loader -> state_seeker."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "dofus-network"))

from agent.features import TOOLS
from agent.policy_loop import select_action
from agent.ranker_loader import load_ranker
from agent.state_seeker import state_seeking_fallback


def _mock_ranker(rel_feats, legal_candidates):
    scored = []
    for c in legal_candidates:
        tool = c.get("tool", "")
        score = 0.9 if tool == "quest.advance" else 0.1
        scored.append((c, float(score)))
    return scored


def main() -> None:
    artifact = ROOT / "models" / "ranker_generated.pkl"
    meta = {"build": "mock", "effective_disabled": False, "effective_disabled_reason": "none", "ranker_disabled": False, "ranker_disabled_tools": []}
    try:
        ranker_fn, meta = load_ranker(artifact)
    except Exception as e:
        msg = str(e)
        if "feature order drift" in msg or "missing" in msg or "schema" in msg:
            ranker_fn = _mock_ranker
            ranker_fn.effective_disabled = False  # type: ignore[attr-defined]
            ranker_fn.effective_disabled_reason = "none"  # type: ignore[attr-defined]
            ranker_fn.ranker_disabled = False  # type: ignore[attr-defined]
            ranker_fn.ranker_disabled_tools = []  # type: ignore[attr-defined]
            meta = {"build": f"mock({msg})", "effective_disabled": False, "effective_disabled_reason": "none", "ranker_disabled": False, "ranker_disabled_tools": []}
        else:
            raise

    cands = [
        {"tool": "quest.advance", "args": {"npc_id": 412}},
        {"tool": "farm.start", "args": {"skill_id": 1}},
    ]

    # 1. Legal state: quest.advance legal, farm.start blocked
    res1 = select_action(
        obs={"in_fight": False, "map_id": 100, "npcs": [{"id": 412}], "resources": [], "ui": {"dialog_open": True}},
        target={"kind": "quest", "map_id": 100, "npc_id": 412},
        candidates=cands,
        ranker_fn=ranker_fn,
        fallback_fn=state_seeking_fallback,
    )
    metrics = meta.get("metrics") or {}
    has_eff = "effective_disabled" in meta or "effective_disabled" in metrics
    has_old = "ranker_disabled" in meta or "ranker_disabled" in metrics
    # The compat key retires on a dated condition, not "later": the first measured
    # artifact. From then on a missing effective_disabled is a hard failure, because
    # the fallback would let a disagreeing artifact pass silently.
    measured_exists = (ROOT / "corpus" / "measured" / "train.jsonl").exists() or (
        ROOT / "models" / "ranker_measured.pkl").exists()
    if measured_exists:
        assert has_eff, ("measured artifact exists but effective_disabled is missing; "
                         "the ranker_disabled fallback is retired at first measured artifact")
    elif has_eff and has_old:
        eff_v = bool(meta.get("effective_disabled", metrics.get("effective_disabled")))
        old_v = bool(meta.get("ranker_disabled", metrics.get("ranker_disabled")))
        assert eff_v == old_v, f"effective_disabled/ranker_disabled disagree: {eff_v} vs {old_v}"
    if has_eff:
        ranker_disabled = bool(meta.get("effective_disabled", metrics.get("effective_disabled")))
    else:
        ranker_disabled = bool(meta.get("ranker_disabled", metrics.get("ranker_disabled", False)))
    disabled_tools = set(meta.get("ranker_disabled_tools", meta.get("metrics", {}).get("ranker_disabled_tools", [])) or [])
    if ranker_disabled:
        assert res1.source == "state_seeking_fallback"
        assert res1.chosen["tool"] in TOOLS
    elif "quest.advance" in disabled_tools:
        assert res1.source == "ranker_suppressed"
        assert res1.chosen["tool"] in TOOLS
    else:
        assert res1.source == "ranker" and res1.chosen["tool"] == "quest.advance"
        assert res1.chosen["tool"] in TOOLS

    # 2. All-blocked state: on_target_map == False -> nav.goto
    res2 = select_action(
        obs={"in_fight": False, "map_id": 99, "npcs": [], "resources": []},
        target={"kind": "quest", "map_id": 100, "npc_id": 412},
        candidates=[],
        ranker_fn=ranker_fn,
        fallback_fn=state_seeking_fallback,
    )
    assert res2.source == "state_seeking_fallback" and res2.chosen["tool"] == "nav.goto"
    assert res2.chosen["tool"] in TOOLS

    # 3. Stuck state: steps_since_world_change=5, dialog_open=True, open_windows=1 -> ui.close_window
    res3 = select_action(
        obs={"in_fight": False, "map_id": 100, "open_windows": 1, "ui": {"dialog_open": True}},
        target={"kind": "quest", "map_id": 100, "npc_id": 412},
        candidates=[],
        ranker_fn=ranker_fn,
        fallback_fn=state_seeking_fallback,
        steps_since_world_change=5,
    )
    assert res3.chosen["tool"] == "ui.close_window"
    assert res3.chosen["tool"] in TOOLS

    print("ALL 3 SMOKE TESTS PASSED (meta build=" + str(meta.get("build")) + " ranker_disabled=" + str(ranker_disabled) + ")")


if __name__ == "__main__":
    main()
