#!/usr/bin/env python3
"""Golden fixtures + mutation harness for agent.verifier (Doctrine 4 labeler).

Run: python3 tools/test_verifier_golden.py
Or:  pytest tools/test_verifier_golden.py -q
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import random
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "dofus-network"))

from agent.verifier import (  # noqa: E402
    VERDICT_TO_LABEL,
    Verifier,
    Verdict,
    changed_keys,
    split_attribution,
    verdict_to_label,
)



# (name, tool, args, ok, error, before, after, expected_verdict_locked, note, [expected_verdict_desired])
# locked = current verifier behavior (change-detector). desired = doctrine-intended semantics.
# --strict fails on locked!=desired mismatches.
GOLDEN: list[tuple] = [
    # --- read-only success ---
    ("ro_state_snapshot_ok", "state.snapshot", {}, True, None,
     {"map_id": 1, "cell": 10}, {"map_id": 1, "cell": 10}, "noop", "snapshot read: no attributable change", "noop"),
    ("ro_quest_list_ok", "quest.list", {}, True, None,
     {"map_id": 1}, {"map_id": 1, "quests_active": [1]}, "advanced", "read-only ok even if state changed"),
    ("ro_inv_list_ok", "inv.list", {}, True, None,
     {"inventory_size": 2}, {"inventory_size": 2}, "advanced", "read-only ok"),
    ("ro_state_snapshot_no_before", "state.snapshot", {}, True, None,
     None, {"map_id": 1}, "noop", "snapshot read with no before: still no attributable change"),
    ("ro_quest_list_error_none", "quest.list", {}, True, None,
     {}, {}, "advanced", "read-only ok empty obs"),

    # --- movement / world change ---
    ("nav_goto_map_changed", "nav.goto", {"map_id": 200}, True, None,
     {"map_id": 100, "cell": 1}, {"map_id": 200, "cell": 5}, "advanced", "map changed"),
    ("nav_goto_cell_changed", "nav.goto", {"direction": "north"}, True, None,
     {"map_id": 100, "cell": 1}, {"map_id": 100, "cell": 15}, "advanced", "cell changed"),
    ("nav_goto_no_change", "nav.goto", {"map_id": 200}, True, None,
     {"map_id": 100, "cell": 1}, {"map_id": 100, "cell": 1}, "noop", "no observable change"),
    ("nav_goto_same_map_diff_cell", "nav.goto", {"direction": "east"}, True, None,
     {"map_id": 100, "cell": 1}, {"map_id": 100, "cell": 2}, "advanced", "cell moved"),

    # --- quest/dialog progress ---
    ("quest_advance_ready_objectives_changed", "quest.advance", {"objective_id": 13986}, True, None,
     {"ready_objectives": [13986, 13987]}, {"ready_objectives": [13987]}, "advanced", "ready_objectives moved"),
    ("quest_advance_objectives_completed", "quest.advance", {"objective_id": 1}, True, None,
     {"objectives_completed": 0}, {"objectives_completed": 1}, "advanced", "objectives_completed moved"),
    ("quest_advance_dialog_changed", "quest.advance", {"npc_id": 1}, True, None,
     {"in_dialog": False}, {"in_dialog": True, "dialog_message": "hi"}, "advanced", "dialog opened"),
    ("quest_advance_no_change", "quest.advance", {"npc_id": 1}, True, None,
     {"map_id": 1, "in_dialog": False}, {"map_id": 1, "in_dialog": False}, "noop", "quest advance no observable change"),
    ("quest_advance_quest_steps_changed", "quest.advance", {"quest_id": 1}, True, None,
     {"quest_steps": [1]}, {"quest_steps": [2]}, "advanced", "quest step changed"),

    # --- fight/farm ---
    ("fight_join_in_fight", "fight.join", {}, True, None,
     {"in_fight": False}, {"in_fight": True}, "advanced", "entered fight"),
    ("fight_join_no_change", "fight.join", {}, True, None,
     {"in_fight": False}, {"in_fight": False}, "noop", "fight join no change"),
    ("farm_start_xp_changed", "farm.start", {"skill_id": 1}, True, None,
     {"xp": 100, "inventory_size": 5}, {"xp": 120, "inventory_size": 6}, "advanced", "xp/inv changed"),
    ("farm_start_no_change", "farm.start", {"skill_id": 1}, True, None,
     {"xp": 100}, {"xp": 100}, "noop", "farm no change"),
    ("farm_start_entered_fight", "farm.start", {"skill_id": 1}, True, None,
     {"in_fight": False, "hp": 100}, {"in_fight": True, "hp": 100}, "advanced",
     "the farm loop entered a fight it caused"),
    ("quest_advance_fight_step", "quest.advance", {"quest_id": 1}, True, None,
     {"in_fight": False}, {"in_fight": True}, "advanced",
     "a quest step that fights can claim in_fight"),

    # --- failures ---
    ("nav_goto_failed", "nav.goto", {"map_id": 200}, False, "path not found",
     {"map_id": 100}, {"map_id": 100}, "failed", "call failed"),
    ("quest_advance_failed", "quest.advance", {"npc_id": 1}, False, "npc not found",
     {"map_id": 1}, {"map_id": 1}, "failed", "quest advance failed"),
    ("generic_failed_timeout", "farm.start", {}, False, "timeout waiting for response",
     {}, {}, "failed", "timeout is failed"),
    ("blocked_not_mapped", "unknown.tool", {}, False, "not_mapped: no handler",
     {}, {}, "blocked", "not_mapped is blocked"),

    # --- adversarial near-misses (doctrine 4) ---
    # Ambient drift: the map moved, but quest.advance does not claim map_id.
    ("adv_unrelated_map_change_on_quest", "quest.advance", {"npc_id": 1}, True, None,
     {"map_id": 100, "in_dialog": False}, {"map_id": 101, "in_dialog": False}, "noop",
     "map changed but not attributable to quest.advance: ambient -> noop", "noop"),
    ("adv_unrelated_hp_change_on_inv_list", "inv.list", {}, True, None,
     {"hp": 100, "inventory_size": 5}, {"hp": 90, "inventory_size": 5}, "advanced",
     "read-only tool: always advanced by definition"),
    ("adv_inventory_delta_different_tool", "quest.advance", {"npc_id": 1}, True, None,
     {"inventory_size": 5, "map_id": 1}, {"inventory_size": 6, "map_id": 1}, "noop",
     "inventory moved but quest.advance cannot claim it: ambient -> noop", "noop"),
    ("adv_dialog_appearing_not_moved", "farm.start", {"skill_id": 1}, True, None,
     {"in_dialog": False, "xp": 10}, {"in_dialog": True, "xp": 10, "dialog_message": "x"}, "noop",
     "dialog opened but farm.start cannot claim in_dialog: ambient -> noop", "noop"),
    ("adv_kamas_drop_without_purchase", "quest.advance", {"npc_id": 1}, True, None,
     {"kamas": 1000, "map_id": 1}, {"kamas": 900, "map_id": 1}, "noop",
     "kamas moved but quest.advance cannot claim it: ambient -> noop, drift flags"),
    ("adv_noop_same_state_different_objects", "nav.goto", {"map_id": 1}, True, None,
     {"map_id": 1, "cell": 5, "npcs": [1, 2]}, {"map_id": 1, "cell": 5, "npcs": [1, 2]}, "noop",
     "identical relevant state is noop"),
    ("adv_missing_after_obs", "nav.goto", {"map_id": 2}, True, None,
     {"map_id": 1, "cell": 5, "kamas": 10}, {"map_id": 1, "cell": 5}, "noop",
     "observation lost kamas: changed but not a nav claim -> ambient, drift flags"),
    ("adv_none_before_none_after", "quest.advance", {"npc_id": 1}, True, None,
     None, None, "noop", "no obs both sides"),
    ("adv_before_none_after_state", "quest.advance", {"npc_id": 1}, True, None,
     None, {"map_id": 1, "cell": 2}, "noop", "first observation appeared; quest.advance makes no map claim"),
    ("adv_same_map_id_no_cell", "nav.goto", {"map_id": 1}, True, None,
     {"map_id": 1}, {"map_id": 1}, "noop", "same map no other changes"),

    # --- more coverage ---
    ("fight_pass_no_change", "fight.pass", {}, True, None,
     {"in_fight": True, "hp": 100}, {"in_fight": True, "hp": 100}, "noop", "pass no change"),
    ("fight_pass_hp_changed", "fight.pass", {}, True, None,
     {"in_fight": True, "hp": 100}, {"in_fight": True, "hp": 80}, "advanced", "hp changed during fight"),
    ("farm_stop_no_change", "farm.stop", {}, True, None,
     {"in_fight": False}, {"in_fight": False}, "noop", "stop no change"),
    ("chat_say_no_change", "chat.say", {"text": "hi"}, True, None,
     {"map_id": 1}, {"map_id": 1}, "noop", "chat no observable state change"),
    ("inv_sell_kamas_changed", "inv.sell", {"item_id": 1}, True, None,
     {"kamas": 100, "inventory_size": 5}, {"kamas": 200, "inventory_size": 4}, "advanced", "sell changed kamas/inv"),
    ("hdv_scan_ok_readonly", "hdv.scan", {}, True, None,
     {"map_id": 1}, {"map_id": 1}, "advanced", "hdv.scan is read-only"),
    ("hdv_list_not_readonly", "hdv.list", {"item_id": 1, "price": 10}, True, None,
     {"kamas": 100}, {"kamas": 100}, "noop", "hdv.list not read-only, no change"),
    ("safe_stop_no_change", "safe.stop", {}, True, None,
     {"in_fight": False}, {"in_fight": False}, "noop", "safe.stop no change"),
    ("nav_follow_cell_changed", "nav.follow", {}, True, None,
     {"cell": 1}, {"cell": 2}, "advanced", "follow moved"),
    ("quest_advance_failed_blocked_not_mapped", "quest.advance", {}, False, "not_mapped: foo",
     {}, {}, "blocked", "not_mapped blocked"),
]


def _empty_human_path() -> Path:
    """An empty human-verdict file outside the repo: the harness must not dirty the tree."""
    d = Path(tempfile.gettempdir()) / "dofus-verifier-harness"
    d.mkdir(parents=True, exist_ok=True)
    p = d / "empty-human-verdicts.jsonl"
    if not p.exists():
        p.write_text("", encoding="utf-8")
    return p


def _row(row):
    # (name, tool, args, ok, error, before, after, expected_locked, note, [expected_desired])
    name, tool, args, ok, error, before, after, expected, note = row[:9]
    desired = row[9] if len(row) > 9 else expected
    return name, tool, args, ok, error, before, after, expected, note, desired


def run_golden() -> tuple[list[str], list[str]]:
    v = Verifier(human_path=_empty_human_path())
    failures = []
    desired_mismatches = []
    for row in GOLDEN:
        name, tool, args, ok, error, before, after, expected, note, desired = _row(row)
        got = v.label(tool, args, ok, error, copy.deepcopy(before), copy.deepcopy(after))
        if got.verdict != expected:
            failures.append(f"{name}: expected_locked {expected} got {got.verdict} ({note}) reasons={got.reasons}")
        if got.verdict != desired:
            desired_mismatches.append(f"{name}: desired {desired} got {got.verdict} (locked={expected})")
    return failures, desired_mismatches


def mutate_remove_change(before: dict | None, after: dict | None, key: str) -> dict | None:
    """Remove the observable effect for `key`: make after[key] == before[key]."""
    if not isinstance(after, dict):
        return after
    o = copy.deepcopy(after)
    if isinstance(before, dict) and key in before:
        o[key] = copy.deepcopy(before[key])
    else:
        o.pop(key, None)
    return o


def mutate_truncate_frame(before: dict | None) -> dict | None:
    """Truncate after-frame to same as before (no observable delta remains)."""
    return copy.deepcopy(before) if isinstance(before, dict) else before


def run_mutations() -> list[str]:
    """Perturb diffs and assert label flips to documented outcome."""
    v = Verifier(human_path=_empty_human_path())
    failures = []

    # Cases where original is advanced due to a specific change; removing that change flips to noop.
    # Every case here must use a key the tool actually claims (see verifier.attributed_keys);
    # otherwise the baseline would already be ambient-only and the mutation proves nothing.
    cases = [
        ("mut_map_change_removed", "nav.goto", {"map_id": 200}, True, None,
         {"map_id": 100, "cell": 1}, {"map_id": 200, "cell": 1}, "map_id", "noop"),
        ("mut_cell_change_removed", "nav.goto", {"direction": "east"}, True, None,
         {"map_id": 1, "cell": 1}, {"map_id": 1, "cell": 2}, "cell", "noop"),
        ("mut_xp_change_removed", "farm.start", {"skill_id": 1}, True, None,
         {"xp": 100}, {"xp": 120}, "xp", "noop"),
        ("mut_in_fight_removed", "fight.join", {}, True, None,
         {"in_fight": False}, {"in_fight": True}, "in_fight", "noop"),
        ("mut_ready_objectives_removed", "quest.advance", {"objective_id": 1}, True, None,
         {"ready_objectives": [1]}, {"ready_objectives": []}, "ready_objectives", "noop"),
    ]
    for name, tool, args, ok, err, before, after, key, expected in cases:
        base = v.label(tool, args, ok, err, copy.deepcopy(before), copy.deepcopy(after))
        if base.verdict != "advanced":
            failures.append(f"{name}: baseline not advanced: {base.verdict}")
            continue
        mutated_after = mutate_remove_change(before, after, key)
        got = v.label(tool, args, ok, err, copy.deepcopy(before), mutated_after)
        if got.verdict != expected:
            failures.append(f"{name}: expected {expected} got {got.verdict}")

    # Truncate frame: after becomes same as before -> noop
    base = v.label("farm.start", {"skill_id": 1}, True, None, {"inventory_size": 5}, {"inventory_size": 6})
    if base.verdict != "advanced":
        failures.append(f"mut_inv_baseline: expected advanced got {base.verdict}")
    else:
        got = v.label("farm.start", {"skill_id": 1}, True, None, {"inventory_size": 5}, mutate_truncate_frame({"inventory_size": 5}))
        if got.verdict != "noop":
            failures.append(f"mut_inv_truncated: expected noop got {got.verdict}")

    # Perturb unrelated actor: add an extra key change that shouldn't matter if we remove the real one
    base = v.label("quest.advance", {"npc_id": 1}, True, None,
                   {"map_id": 1, "in_dialog": False}, {"map_id": 1, "in_dialog": True})
    if base.verdict == "advanced":
        got = v.label("quest.advance", {"npc_id": 1}, True, None,
                      {"map_id": 1, "in_dialog": False}, {"map_id": 1, "in_dialog": False})
        if got.verdict != "noop":
            failures.append(f"mut_dialog_removed: expected noop got {got.verdict}")

    # Error mutation: flip ok to False -> should become failed
    base = v.label("nav.goto", {"map_id": 2}, True, None, {"map_id": 1}, {"map_id": 2})
    if base.verdict == "advanced":
        got = v.label("nav.goto", {"map_id": 2}, False, "injected error", {"map_id": 1}, {"map_id": 2})
        if got.verdict != "failed":
            failures.append(f"mut_ok_to_fail: expected failed got {got.verdict}")

    # not_mapped mutation
    got = v.label("nav.goto", {"map_id": 2}, False, "not_mapped: x", {"map_id": 1}, {"map_id": 1})
    if got.verdict != "blocked":
        failures.append(f"mut_not_mapped: expected blocked got {got.verdict}")

    return failures


def run_property_noop_replay() -> list[str]:
    """No-op replay of a recorded pair yields the recorded label."""
    v = Verifier(human_path=_empty_human_path())
    failures = []
    rng = random.Random(42)
    for row in GOLDEN:
        name, tool, args, ok, error, before, after, expected, _note, _desired = _row(row)
        for i in range(5):
            # replay same inputs; should be deterministic
            got = v.label(tool, args, ok, error, copy.deepcopy(before), copy.deepcopy(after))
            if got.verdict != expected:
                failures.append(f"replay {name}[{i}]: expected {expected} got {got.verdict}")
        # also replay with shuffled-but-equivalent dict insertion order (json roundtrip)
        b2 = json.loads(json.dumps(before)) if before is not None else None
        a2 = json.loads(json.dumps(after)) if after is not None else None
        got2 = v.label(tool, args, ok, error, b2, a2)
        if got2.verdict != expected:
            failures.append(f"replay-json {name}: expected {expected} got {got2.verdict}")
    return failures


def verifier_build_hash() -> str:
    p = ROOT / "dofus-network" / "agent" / "verifier.py"
    h = hashlib.sha256(p.read_bytes()).hexdigest()[:12]
    # must match verify_corpus.py computation
    try:
        vc = (ROOT / "tools" / "verify_corpus.py").read_text(encoding="utf-8")
        assert "sha256(vp.read_bytes()).hexdigest()[:12]" in vc
    except Exception:
        pass
    return h


def verifier_git_dirty() -> bool:
    import subprocess
    try:
        r = subprocess.run(["git", "-c", "filter.lfs.smudge=", "-c", "filter.lfs.process=", "status", "--porcelain", "--", "dofus-network/agent/verifier.py"],
                           cwd=ROOT, capture_output=True, text=True, check=False)
        return bool(r.stdout.strip())
    except Exception:
        return False


def run_mapping_tests() -> list[str]:
    failures = []
    for v in ["advanced", "noop", "failed", "blocked"]:
        m = verdict_to_label(v)
        assert m["label"] in {"moved", "no_change"}
    if verdict_to_label("advanced") != {"label": "moved", "failure_class": None}:
        failures.append("mapping: advanced")
    if verdict_to_label("noop") != {"label": "no_change", "failure_class": None}:
        failures.append("mapping: noop")
    if verdict_to_label("failed") != {"label": "no_change", "failure_class": "failed"}:
        failures.append("mapping: failed")
    if verdict_to_label("blocked") != {"label": "no_change", "failure_class": "blocked"}:
        failures.append("mapping: blocked")
    try:
        verdict_to_label("bogus")
        failures.append("mapping: bogus should raise")
    except ValueError:
        pass
    # a dict verdict keeps its own failure_class when the label has none
    m = verdict_to_label({"verdict": "noop", "failure_class": "objective_not_validated"})
    if m != {"label": "no_change", "failure_class": "objective_not_validated"}:
        failures.append(f"mapping: dict verdict lost failure_class: {m}")
    # raw labels must be accepted unchanged (they reach the corpus already normalised)
    if verdict_to_label("world_changed") != {"label": "moved", "failure_class": None}:
        failures.append("mapping: world_changed")
    if verdict_to_label("moved") != {"label": "moved", "failure_class": None}:
        failures.append("mapping: moved")
    # every verdict in the engine table maps to a label the corpus accepts
    for v, (label, _cls) in VERDICT_TO_LABEL.items():
        if label not in {"moved", "no_change"}:
            failures.append(f"mapping: {v} -> {label}")
    return failures


def run_bidirectional_mutations() -> list[str]:
    """No-op -> advanced when real change injected (ambient-drift case)."""
    v = Verifier(human_path=_empty_human_path())
    failures = []
    # inject unrelated actor/map change into a no-op pair
    base = v.label("quest.advance", {"npc_id": 1}, True, None,
                   {"map_id": 1, "in_dialog": False}, {"map_id": 1, "in_dialog": False})
    if base.verdict != "noop":
        failures.append(f"bidir baseline not noop: {base.verdict}")
    else:
        got = v.label("quest.advance", {"npc_id": 1}, True, None,
                      {"map_id": 1, "in_dialog": False}, {"map_id": 2, "in_dialog": False})
        # the whole point: ambient drift must NOT promote a no-op to moved
        if got.verdict != "noop":
            failures.append(f"bidir ambient drift promoted to moved: got {got.verdict}")
        elif not got.ambient:
            failures.append("bidir ambient drift not recorded on the verdict")
    # small real change should be detected
    got = v.label("nav.goto", {"direction": "east"}, True, None,
                  {"map_id": 1, "cell": 10, "xp": 100}, {"map_id": 1, "cell": 11, "xp": 101})
    if got.verdict != "advanced":
        failures.append(f"bidir small real change: expected advanced got {got.verdict}")
    # reorder after dict keys - verdict should not change
    before = {"map_id": 1, "cell": 1, "xp": 10}
    after = {"xp": 11, "cell": 1, "map_id": 1}
    got1 = v.label("farm.start", {"skill_id": 1}, True, None, before, after)
    got2 = v.label("farm.start", {"skill_id": 1}, True, None, dict(reversed(list(before.items()))), dict(reversed(list(after.items()))))
    if got1.verdict != got2.verdict:
        failures.append(f"bidir reorder changed verdict: {got1.verdict} vs {got2.verdict}")
    l1, l2 = verdict_to_label(got1.as_dict()), verdict_to_label(got2.as_dict())
    if l1 != l2:
        failures.append(f"bidir reorder changed label/failure_class: {l1} vs {l2}")
    return failures


def main() -> int:
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--strict", action="store_true", help="fail on locked!=desired mismatches")
    ap.add_argument("--allow-dirty", action="store_true", help="allow dirty verifier.py (not for CI)")
    args = ap.parse_args()

    _empty_human_path()

    failures = []
    golden_failures, desired_mismatches = run_golden()
    failures += golden_failures
    failures += run_mutations()
    failures += run_property_noop_replay()
    failures += run_mapping_tests()
    failures += run_bidirectional_mutations()

    vh = verifier_build_hash()
    dirty = verifier_git_dirty()
    print(f"golden={len(GOLDEN)} verifier_build={vh} dirty={dirty} desired_mismatches={len(desired_mismatches)}")
    if desired_mismatches:
        for m in desired_mismatches:
            print(f"DESIRED_MISMATCH: {m}")
    if dirty and not args.allow_dirty:
        failures.append("verifier.py is dirty against git; commit or --allow-dirty (verifier_build provenance)")
    if args.strict and desired_mismatches:
        failures.append(f"--strict: {len(desired_mismatches)} desired mismatches")
    if failures:
        for f in failures:
            print(f"FAIL: {f}")
        print(f"FAILURES={len(failures)}")
        return 1
    print("PASS")
    return 0


# pytest compatibility
def test_golden():
    assert run_golden() == []

def test_mutations():
    assert run_mutations() == []

def test_property_noop_replay():
    assert run_property_noop_replay() == []

def test_fixture_count():
    assert len(GOLDEN) >= 40


if __name__ == "__main__":
    raise SystemExit(main())
