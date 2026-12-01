"""Shared ranker feature schema. train_ranker and ranker_loader must both import this."""
from __future__ import annotations

import hashlib
import json
from typing import Any


def is_control_tool(tool: str) -> bool:
    """Control tools are never weak-disabled; only global/lane disable applies."""
    t = str(tool or "")
    return t == "state.snapshot" or t.startswith("ui.")

FAILURE_CLASS_VOCAB = (
    "none",
    "objective_validated",
    "objective_already_done",
    "wrong_step",
    "no_reply",
    "npc_not_found",
    "dialog_not_open",
    "resource_already_harvested",
    "resource_on_cooldown",
    "skill_level_short",
    "fight_closed",
    "fight_full",
    "other",
)
FAILURE_MAP = {name: i for i, name in enumerate(FAILURE_CLASS_VOCAB)}

FEATURE_NAMES = [
    "tool_id",
    "on_target_map",
    "target_npc_visible",
    "dialog_open",
    "interactive_in_range",
    "last_failure_class_id",
    "steps_since_world_change",
    "pre_true_count",
    "pre_false_count",
    "tool_matches_target_kind",
    "arg_matches_target_map",
    "arg_matches_target_npc",
    "arg_matches_expected_reply",
    "arg_matches_target_cell",
    "legal_candidate_count",
    "is_single_legal_choice",
    "resource_harvestable",
    "resource_cooldown_s",
    "skill_level_margin",
    "quest_step_matches",
    "objective_done",
]


def feature_order_hash() -> str:
    blob = json.dumps(FEATURE_NAMES, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()[:16]


FEATURE_ORDER_HASH = feature_order_hash()


def _coerce_float(value: Any, default: float = 0.0) -> float:
    try:
        if value is None or value is False:
            return 0.0 if value is False or value is None else float(value)
        if value is True:
            return 1.0
        return float(value)
    except Exception:
        return float(default)


def extract_candidate_observables(
    obs: dict[str, Any] | None,
    target: dict[str, Any] | None,
    cand: dict[str, Any] | None,
) -> dict[str, float]:
    """Extract candidate-observable features from obs/target/cand. Missing keys default to 0."""
    obs = obs if isinstance(obs, dict) else {}
    target = target if isinstance(target, dict) else {}
    cand = cand if isinstance(cand, dict) else {}
    args = cand.get("args") if isinstance(cand.get("args"), dict) else {}
    cand_obs = cand.get("observables") if isinstance(cand.get("observables"), dict) else {}
    obs_obs = obs.get("observables") if isinstance(obs.get("observables"), dict) else {}

    # resource_harvestable: explicit signal, or matching resource in obs
    resource_harvestable = 0.0
    for src in (cand_obs, cand, target, obs_obs, obs):
        if "resource_harvestable" in src:
            resource_harvestable = _coerce_float(src.get("resource_harvestable"))
            break
    if resource_harvestable == 0.0:
        resources = obs.get("resources") or obs.get("interactives") or []
        target_res = args.get("resource_id") or args.get("interactive_id") or target.get("resource_id")
        for r in resources:
            if not isinstance(r, dict):
                continue
            rid = r.get("id") or r.get("resource_id") or r.get("interactive_id")
            if target_res is not None and rid != target_res:
                continue
            if r.get("harvestable") is True or r.get("can_harvest") is True:
                resource_harvestable = 1.0
                break
            if r.get("harvestable") is False or r.get("on_cooldown") is True:
                resource_harvestable = 0.0
                if target_res is not None:
                    break

    # resource_cooldown_s
    resource_cooldown_s = 0.0
    for src in (cand_obs, cand, target, obs_obs, obs):
        for key in ("resource_cooldown_s", "cooldown_s", "resource_cooldown"):
            if key in src and src.get(key) is not None:
                resource_cooldown_s = max(0.0, _coerce_float(src.get(key)))
                break
        if resource_cooldown_s != 0.0:
            break
    if resource_cooldown_s == 0.0:
        resources = obs.get("resources") or obs.get("interactives") or []
        target_res = args.get("resource_id") or args.get("interactive_id") or target.get("resource_id")
        for r in resources:
            if not isinstance(r, dict):
                continue
            rid = r.get("id") or r.get("resource_id") or r.get("interactive_id")
            if target_res is not None and rid != target_res:
                continue
            for key in ("cooldown_s", "resource_cooldown_s", "cooldown", "cooldown_remaining"):
                if key in r and r.get(key) is not None:
                    resource_cooldown_s = max(0.0, _coerce_float(r.get(key)))
                    break
            if target_res is not None or resource_cooldown_s != 0.0:
                break

    # skill_level_margin
    skill_level_margin = 0.0
    for src in (cand_obs, cand, target, obs_obs, obs):
        if "skill_level_margin" in src and src.get("skill_level_margin") is not None:
            skill_level_margin = _coerce_float(src.get("skill_level_margin"))
            break
    if skill_level_margin == 0.0:
        skill_id = args.get("skill_id") or cand.get("skill_id") or target.get("skill_id")
        skills = obs.get("skills") or obs.get("job_skills") or []
        player_level = None
        required_level = None
        if isinstance(skills, dict):
            if skill_id is not None and skill_id in skills:
                s = skills.get(skill_id)
                if isinstance(s, dict):
                    player_level = s.get("level", s.get("skill_level"))
                    required_level = s.get("required_level", s.get("min_level"))
        elif isinstance(skills, list):
            for s in skills:
                if not isinstance(s, dict):
                    continue
                sid = s.get("id") or s.get("skill_id")
                if skill_id is not None and sid != skill_id:
                    continue
                player_level = s.get("level", s.get("skill_level", player_level))
                required_level = s.get("required_level", s.get("min_level", required_level))
                if skill_id is not None:
                    break
        if player_level is not None and required_level is not None:
            skill_level_margin = _coerce_float(player_level) - _coerce_float(required_level)
        elif "skill_level" in obs and "required_skill_level" in (target or {}):
            skill_level_margin = _coerce_float(obs.get("skill_level")) - _coerce_float(target.get("required_skill_level"))

    # quest_step_matches
    quest_step_matches = 0.0
    for src in (cand_obs, cand, target, obs_obs, obs):
        if "quest_step_matches" in src and src.get("quest_step_matches") is not None:
            quest_step_matches = _coerce_float(src.get("quest_step_matches"))
            break
    if quest_step_matches == 0.0:
        cur_step = obs.get("quest_step") or obs.get("step_id") or obs.get("current_step")
        tgt_step = target.get("quest_step") or target.get("step_id") or target.get("expected_step") or args.get("step_id")
        if cur_step is not None and tgt_step is not None:
            quest_step_matches = 1.0 if cur_step == tgt_step else 0.0

    # objective_done
    objective_done = 0.0
    for src in (cand_obs, cand, target, obs_obs, obs):
        for key in ("objective_done", "quest_objective_done", "is_objective_done"):
            if key in src and src.get(key) is not None:
                objective_done = _coerce_float(src.get(key))
                break
        if objective_done != 0.0:
            break

    return {
        "resource_harvestable": float(resource_harvestable),
        "resource_cooldown_s": float(resource_cooldown_s),
        "skill_level_margin": float(skill_level_margin),
        "quest_step_matches": float(quest_step_matches),
        "objective_done": float(objective_done),
    }


def build_feature_row(
    rel_feats: dict[str, Any],
    cand: dict[str, Any],
    target: dict[str, Any] | None,
    tool_vocab: dict[str, int],
    legal_count: int = 1,
    obs: dict[str, Any] | None = None,
) -> list[float]:
    target = target or {}
    rel_feats = rel_feats or {}
    obs = obs if isinstance(obs, dict) else (rel_feats.get("obs") if isinstance(rel_feats.get("obs"), dict) else (rel_feats.get("_obs") if isinstance(rel_feats.get("_obs"), dict) else {}))
    pre = cand.get("pre_vector") or cand.get("pre") or {}
    args = cand.get("args") or {}
    tool = cand.get("tool", "")
    domain = tool.split(".", 1)[0] if "." in tool else tool
    expected_replies = set(target.get("expected_reply_ids") or [])
    target_cells = {c for c in (target.get("npc_cell"), target.get("resource_cell")) if c is not None}
    pre_true = sum(1 for v in pre.values() if v)
    pre_false = sum(1 for v in pre.values() if not v)
    # bridge: mask_candidates may emit compact pre_vector; keep scale comparable
    if pre_true + pre_false <= 1:
        is_legal = cand.get("is_legal", all(pre.values()) if pre else False)
        pre_true, pre_false = (5, 0) if is_legal else (0, 5)

    observables = extract_candidate_observables(obs, target, cand)
    for key in ("resource_harvestable", "resource_cooldown_s", "skill_level_margin", "quest_step_matches", "objective_done"):
        if key in rel_feats and rel_feats.get(key) is not None:
            observables[key] = _coerce_float(rel_feats.get(key))

    return [
        float(tool_vocab.get(tool, -1)),
        float(rel_feats.get("on_target_map", False)),
        float(rel_feats.get("target_npc_visible", False)),
        float(rel_feats.get("dialog_open", False)),
        float(rel_feats.get("interactive_in_range", False)),
        float(FAILURE_MAP.get(rel_feats.get("last_failure_class", "none"), FAILURE_MAP["other"])),
        float(rel_feats.get("steps_since_world_change", 0)),
        float(pre_true),
        float(pre_false),
        float(domain == target.get("kind")),
        float("map_id" in args and args.get("map_id") == target.get("map_id")),
        float("npc_id" in args and args.get("npc_id") == target.get("npc_id")),
        float("reply_id" in args and args.get("reply_id") in expected_replies),
        float("cell_id" in args and args.get("cell_id") in target_cells),
        float(legal_count),
        float(legal_count == 1),
        float(observables.get("resource_harvestable", 0.0)),
        float(observables.get("resource_cooldown_s", 0.0)),
        float(observables.get("skill_level_margin", 0.0)),
        float(observables.get("quest_step_matches", 0.0)),
        float(observables.get("objective_done", 0.0)),
    ]
