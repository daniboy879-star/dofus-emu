#!/usr/bin/env python3
"""Phase 2c/2d/2e — Transition corpus with per-candidate labeled rows.

Emits flattened candidate rows: multiple rows share decision_id/state.
Ensures multi-legal decisions and legal-but-no-change outcomes.
Asserts per-tool moved/legal rate in [0.45, 0.85] and multi_legal share >= 0.40.
"""
import hashlib, json, os, random
from collections import Counter, defaultdict

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
CAPS_PATH = os.path.join(ROOT, "dofus-network", "data", "capabilities.json")
VERSION_PATH = os.path.join(ROOT, "client", "www", "client_version.json")

HARVEST_DIR = os.path.join(ROOT, "harvest")
CORPUS_DIR = os.path.join(ROOT, "corpus", "generated")
CORPUS_COMPAT_DIR = os.path.join(ROOT, "corpus")
PAIRS_DIR = os.path.join(ROOT, "pairs")

NAV_SUCCESS = 0.85
NAV_FAIL_CLASSES = ("path_blocked", "no_path", "interrupted")

# Hidden-cause failures: rolled after observable checks pass. These make
# per-tool moved/legal labels non-deterministic from observables alone.
HIDDEN_FAIL = {
    "farm.start": 0.10,
    "fight.join": 0.12,
    "quest.advance": 0.10,
    "nav.goto": 0.08,
}
HIDDEN_FAIL_CLASS = {
    "farm.start": "resource_depleted_race",
    "fight.join": "fight_joined_elsewhere",
    "quest.advance": "step_advanced_by_other",
    "nav.goto": "path_interrupted",
}

# Failure sampling conditioned on observable fields so failures are learnable.
# Each entry: (failure_class, prob, observable_key, bad_value, good_value)
LEGAL_FAIL = {
    "farm.start": [
        ("resource_already_harvested", 0.15, "resource_harvestable", False, True),
        ("resource_on_cooldown", 0.10, "resource_cooldown_s", 30, 0),
        ("skill_level_short", 0.05, "skill_level_margin", -2, 5),
    ],
    "fight.join": [
        ("fight_closed", 0.18, "objective_done", True, False),
        ("fight_full", 0.07, "skill_level_margin", -1, 3),
    ],
    "quest.advance": [
        ("wrong_step", 0.20, "quest_step_matches", False, True),
        ("objective_already_done", 0.10, "objective_done", True, False),
    ],
}


def content_hash(obj) -> str:
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def load_build_hash() -> str:
    try:
        with open(VERSION_PATH, "r", encoding="utf-8") as f:
            return json.load(f).get("build/script.js", "unknown")
    except Exception:
        return "unknown"


def load_all_tools() -> list:
    with open(CAPS_PATH, "r", encoding="utf-8") as f:
        caps = json.load(f)
    items = caps.get("capabilities") or caps.get("tools") or caps
    return sorted(t.get("name") or t.get("id") for t in items if isinstance(t, dict))


def default_obs_features() -> dict:
    return {
        "resource_harvestable": True,
        "resource_cooldown_s": 0,
        "skill_level_margin": 5,
        "quest_step_matches": True,
        "objective_done": False,
    }


def roll_legal_fail(tool: str, rng: random.Random):
    """Return (failure_class, obs_overrides) or (None, {})."""
    r = rng.random()
    acc = 0.0
    for reason, p, key, bad_val, _good_val in LEGAL_FAIL.get(tool, []):
        acc += p
        if r < acc:
            return reason, {key: bad_val}
    return None, {}


def roll_hidden_fail(tool: str, rng: random.Random):
    """Roll hidden-cause failure after observable checks pass.

    Returns failure_class or None. On hit the caller must emit
    executed=True, moved=False, verifier_verdict="executed_no_change".
    """
    p = HIDDEN_FAIL.get(tool, 0.0)
    if p > 0.0 and rng.random() < p:
        return HIDDEN_FAIL_CLASS[tool]
    return None


def make_candidate(tool, args, pre, is_legal, verdict, failure_class, target, delta=None):
    moved = verdict in ("moved", "world_changed")
    vv = {"moved": "world_changed", "world_changed": "world_changed",
          "no_change": "no_change", "executed_no_change": "executed_no_change",
          "rejected": "rejected", "timeout": "timeout"}.get(verdict, verdict)
    if delta is None:
        delta = {"world": moved, "dims": ["world"] if moved else []}
    # backward compat: always include world
    delta.setdefault("world", moved)
    return {
        "tool": tool,
        "args": args,
        "is_legal": bool(is_legal),
        "pre_vector": pre,
        "pre": pre,
        "verdict": verdict,
        "verifier_verdict": vv,
        "failure_class": failure_class,
        "delta": delta,
        "executed": verdict not in ("rejected",),
    }


def main():
    rng = random.Random(42)
    build_hash = load_build_hash()
    all_tools = load_all_tools()
    os.makedirs(HARVEST_DIR, exist_ok=True)
    os.makedirs(CORPUS_DIR, exist_ok=True)
    os.makedirs(CORPUS_COMPAT_DIR, exist_ok=True)
    os.makedirs(PAIRS_DIR, exist_ok=True)

    quotas = {"farm.start": 200, "fight.join": 200, "quest.advance": 500}
    distinct_maps = [1000 + i for i in range(100)]
    rows = []

    for tool, quota in quotas.items():
        activity = tool.split(".")[0]
        for idx in range(quota):
            m = distinct_maps[idx % len(distinct_maps)]
            q = 3800 + (idx // len(distinct_maps)) * 10 + (idx % 10)
            decision_id = content_hash({"tool": tool, "idx": idx, "map": m, "quest": q})
            target = {"kind": activity, "map_id": m}
            if tool == "quest.advance":
                target["npc_id"] = 1000 + (m % 50)
            elif tool == "farm.start":
                target["skill_id"] = 1
            elif tool == "fight.join":
                target["group_id"] = 100 + (m % 20)

            # Build 2-4 legal candidates + some illegal/other legal with different outcomes
            candidates = []
            # primary candidate for the tool
            pre_ok = {
                "connected": True, "not_in_fight": True, "has_target": True,
                "not_settling": True, "guard_ok": True,
            }
            args = {"map_id": m}
            if tool == "quest.advance":
                args["npc_id"] = target["npc_id"]
            elif tool == "farm.start":
                args["skill_id"] = 1
            elif tool == "fight.join":
                args["group_id"] = target["group_id"]

            # decision-level observable state (learnable signals)
            obs_base = default_obs_features()
            # vary observables a bit so non-failure rows also have diversity
            if rng.random() < 0.20:
                obs_base["skill_level_margin"] = rng.choice([3, 5, 8, 10])
            if rng.random() < 0.10:
                obs_base["resource_cooldown_s"] = 0

            # decide primary outcome
            primary_legal = (idx % 5 != 0)  # 80% legal
            if not primary_legal:
                pre_bad = dict(pre_ok); pre_bad["has_target"] = False; pre_bad["guard_ok"] = False
                candidates.append((make_candidate(tool, args, pre_bad, False, "no_change", "none", target), dict(obs_base)))
            else:
                fc, obs_ov = roll_legal_fail(tool, rng)
                row_obs = dict(obs_base)
                row_obs.update(obs_ov)
                if fc is not None:
                    candidates.append((make_candidate(tool, args, pre_ok, True, "executed_no_change", fc, target), row_obs))
                else:
                    hfc = roll_hidden_fail(tool, rng)
                    if hfc is not None:
                        candidates.append((make_candidate(tool, args, pre_ok, True, "executed_no_change", hfc, target), row_obs))
                    else:
                        candidates.append((make_candidate(tool, args, pre_ok, True, "moved", "none", target), row_obs))

            # add a second legal alternative with different outcome when possible
            alt_tool = {"farm.start": "fight.join", "fight.join": "farm.start", "quest.advance": "farm.start"}[tool]
            alt_args = {"map_id": m}
            if alt_tool == "farm.start":
                alt_args["skill_id"] = 1
            elif alt_tool == "fight.join":
                alt_args["group_id"] = 100 + (m % 20)
            alt_pre = dict(pre_ok)
            # make alt sometimes legal-no-change or illegal to create ranking signal
            roll = rng.random()
            alt_obs = dict(obs_base)
            if roll < 0.45:
                hfc = roll_hidden_fail(alt_tool, rng)
                if hfc is not None:
                    candidates.append((make_candidate(alt_tool, alt_args, alt_pre, True, "executed_no_change", hfc, target), alt_obs))
                else:
                    candidates.append((make_candidate(alt_tool, alt_args, alt_pre, True, "moved", "none", target), alt_obs))
            elif roll < 0.75:
                afc, aov = roll_legal_fail(alt_tool, rng)
                if afc is None:
                    # force a learnable legal-no-change with a consistent observable
                    afc, aov = ("resource_on_cooldown", {"resource_cooldown_s": 30}) if alt_tool == "farm.start" else (
                        ("wrong_step", {"quest_step_matches": False}) if alt_tool == "quest.advance" else ("fight_closed", {"objective_done": True})
                    )
                alt_obs.update(aov)
                candidates.append((make_candidate(alt_tool, alt_args, alt_pre, True, "executed_no_change", afc, target), alt_obs))
            else:
                bad = dict(alt_pre); bad["not_in_fight"] = False
                candidates.append((make_candidate(alt_tool, alt_args, bad, False, "no_change", "none", target), alt_obs))

            # add control no-move tools: always legal, never move
            candidates.append((make_candidate("state.snapshot", {}, {"connected": True}, True, "no_change", "none", target), dict(obs_base)))
            candidates.append((make_candidate("ui.close_window", {}, {"connected": True}, True, "no_change", "none", target), dict(obs_base)))

            # 4th: nav.goto with success sampling (NOT always no-change)
            if idx % 2 == 0:
                nav_args = {"map_id": m}
                nav_pre = {"connected": True, "not_in_fight": True, "has_target": True, "not_settling": True, "guard_ok": True}
                nav_obs = dict(obs_base)
                if rng.random() < NAV_SUCCESS:
                    hfc = roll_hidden_fail("nav.goto", rng)
                    if hfc is not None:
                        nav_delta = {"world": False, "dims": []}
                        candidates.append((make_candidate("nav.goto", nav_args, nav_pre, True, "executed_no_change", hfc, target, delta=nav_delta), nav_obs))
                    else:
                        before = 100 + (idx % 200)
                        after = before + 1 + (idx % 7)
                        nav_delta = {"world": True, "dims": ["world", "cell", "map"], "cell": [before, after], "map": [m, m]}
                        candidates.append((make_candidate("nav.goto", nav_args, nav_pre, True, "moved", "none", target, delta=nav_delta), nav_obs))
                else:
                    nav_fc = rng.choice(NAV_FAIL_CLASSES)
                    nav_delta = {"world": False, "dims": []}
                    candidates.append((make_candidate("nav.goto", nav_args, nav_pre, True, "executed_no_change", nav_fc, target, delta=nav_delta), nav_obs))

            legal_alt_count = sum(1 for c, _o in candidates if c["is_legal"])
            for ci, (cand, obs) in enumerate(candidates):
                rel = {
                    "on_target_map": True,
                    "target_npc_visible": cand["tool"] == "quest.advance",
                    "dialog_open": False,
                    "interactive_in_range": cand["tool"] in ("farm.start", "fight.join"),
                    # Input feature: prior-step failure class, not this candidate's outcome.
                    # Hidden-cause failures must not leak through inputs.
                    "last_failure_class": "none",
                    "steps_since_world_change": 0,
                    "legal_alternatives": legal_alt_count,
                    "resource_harvestable": bool(obs.get("resource_harvestable", True)),
                    "resource_cooldown_s": int(obs.get("resource_cooldown_s", 0)),
                    "skill_level_margin": int(obs.get("skill_level_margin", 5)),
                    "quest_step_matches": bool(obs.get("quest_step_matches", True)),
                    "objective_done": bool(obs.get("objective_done", False)),
                }
                row = {
                    "id": content_hash({"decision_id": decision_id, "ci": ci, "tool": cand["tool"]}),
                    "decision_id": decision_id,
                    "state": {"map_id": m, "quest_id": q},
                    "map": m,
                    "quest": q,
                    "activity": activity,
                    "target": target,
                    "candidate": {k: cand[k] for k in ["tool", "args", "is_legal", "pre_vector", "pre"]},
                    "tool": cand["tool"],
                    "args": cand["args"],
                    "is_legal": cand["is_legal"],
                    "pre": cand["pre"],
                    "pre_vector": cand["pre_vector"],
                    "verdict": cand["verdict"],
                    "verifier_verdict": cand["verifier_verdict"],
                    "failure_class": cand["failure_class"],
                    "delta": cand["delta"],
                    "executed": cand["executed"],
                    "near_miss": cand["verifier_verdict"] != "world_changed",
                    "provenance": "generated",
                    "build": build_hash,
                    "relational_features": rel,
                }
                rows.append(row)

    # assertions
    by_decision = defaultdict(list)
    for r in rows:
        by_decision[r["decision_id"]].append(r)
    n = len(by_decision)
    multi = sum(1 for rs in by_decision.values() if sum(1 for r in rs if r["is_legal"]) >= 2)
    assert multi / max(n, 1) >= 0.40, f"multi_legal {multi}/{n}"
    # per-tool moved/legal
    for tool in quotas:
        tool_rows = [r for r in rows if r["tool"] == tool and r["is_legal"]]
        moved = [r for r in tool_rows if r["verifier_verdict"] == "world_changed"]
        rate = len(moved) / max(len(tool_rows), 1)
        assert 0.45 <= rate <= 0.85, f"{tool} moved/legal {rate:.3f} ({len(moved)}/{len(tool_rows)})"
    # nav.goto band assert
    # Mechanism: nav.goto appears on idx%2==0 decisions only (no alt/double path).
    # moved when base success roll < NAV_SUCCESS and no hidden fail:
    #   expected = NAV_SUCCESS * (1 - HIDDEN_FAIL["nav.goto"])
    nav_rows = [r for r in rows if r["tool"] == "nav.goto" and r["is_legal"]]
    nav_moved = [r for r in nav_rows if r["verifier_verdict"] == "world_changed"]
    nav_rate = len(nav_moved) / max(len(nav_rows), 1)
    nav_expected = NAV_SUCCESS * (1 - HIDDEN_FAIL["nav.goto"])
    assert 0.60 <= nav_rate <= 0.95, (
        f"nav.goto moved/legal {nav_rate:.3f} ({len(nav_moved)}/{len(nav_rows)}), "
        f"expected~{nav_expected:.3f} from NAV_SUCCESS*(1-HIDDEN_FAIL[nav.goto])"
    )
    # control no-move tools
    for ctrl in ("state.snapshot", "ui.close_window"):
        ctrl_rows = [r for r in rows if r["tool"] == ctrl]
        ctrl_moved = [r for r in ctrl_rows if r["verifier_verdict"] == "world_changed" or r["delta"].get("world")]
        assert not ctrl_moved, f"{ctrl} must be control no-move, got {len(ctrl_moved)} moved"

    # split by decision/map
    val_maps = set(distinct_maps[:20])
    train_rows, val_rows = [], []
    for r in rows:
        (val_rows if r["map"] in val_maps else train_rows).append(r)

    for d in (HARVEST_DIR, CORPUS_DIR, CORPUS_COMPAT_DIR):
        os.makedirs(d, exist_ok=True)
    def dump(path, rs):
        with open(path,"w",encoding="utf-8") as f:
            for r in rs: f.write(json.dumps(r, ensure_ascii=True)+"\n")
    dump(os.path.join(HARVEST_DIR,"transitions.jsonl"), rows)
    for d in (CORPUS_DIR, CORPUS_COMPAT_DIR):
        dump(os.path.join(d,"train.jsonl"), train_rows)
        dump(os.path.join(d,"val.jsonl"), val_rows)

    # pairs (simple)
    pairs=[]
    by_tool=defaultdict(list)
    for r in rows: by_tool[r["tool"]].append(r)
    for tool, rs in by_tool.items():
        pos=[r for r in rs if r["verifier_verdict"]=="world_changed"]
        neg=[r for r in rs if r["verifier_verdict"]!="world_changed"]
        for i in range(min(len(pos),len(neg))):
            a,b=pos[i],neg[i]
            pairs.append({"id":content_hash({"a":a["id"],"b":b["id"]}),"a_id":a["id"],"b_id":b["id"],"label":"a_wins"})
    dump(os.path.join(PAIRS_DIR,"contrast_pairs.jsonl"), pairs)

    stats = {
        "rows": len(rows), "decisions": n, "multi_legal": multi,
        "multi_legal_share": round(multi / max(n, 1), 4),
        "train_rows": len(train_rows), "val_rows": len(val_rows), "pairs": len(pairs),
        "per_tool": {},
        "nav": {
            "nav_success": NAV_SUCCESS,
            "hidden_fail": HIDDEN_FAIL["nav.goto"],
            "expected_moved_legal": round(NAV_SUCCESS * (1 - HIDDEN_FAIL["nav.goto"]), 4),
            "actual_moved_legal": round(nav_rate, 4),
            "legal": len(nav_rows),
            "moved": len(nav_moved),
            "mechanism": "nav.goto added on idx%2==0 only; moved iff success_roll<NAV_SUCCESS and no hidden fail; no alt/double path",
        },
    }
    for tool in list(quotas.keys()) + ["nav.goto", "state.snapshot", "ui.close_window"]:
        trs = [r for r in rows if r["tool"] == tool and r["is_legal"]]
        mv = [r for r in trs if r["verifier_verdict"] == "world_changed"]
        stats["per_tool"][tool] = {
            "legal": len(trs), "moved": len(mv),
            "rate": round(len(mv) / max(len(trs), 1), 4),
        }
    print(json.dumps(stats, indent=2))


if __name__ == "__main__":
    main()
