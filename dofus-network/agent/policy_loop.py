"""Gated decision loop sitting between observation and execution."""
from dataclasses import dataclass
from typing import Any, Callable
from agent.feature_schema import is_control_tool
from agent.predicates import mask_candidates


def compute_relational_features(
    obs: dict[str, Any],
    target: dict[str, Any] | None = None,
    last_failure_class: str = "none",
    steps_since_world_change: int = 0,
) -> dict[str, Any]:
    """Compute relational grounding features from raw observation + target state."""
    t = target or {}
    cur_map = obs.get("map_id") or obs.get("map")
    tgt_map = t.get("map_id")
    npcs = obs.get("npcs") or []
    tgt_npc = t.get("npc_id")
    ui = obs.get("ui") if isinstance(obs.get("ui"), dict) else {}
    resources = obs.get("resources") or obs.get("interactives") or []

    dialog = obs.get("dialog") if isinstance(obs.get("dialog"), dict) else {}
    dialog_open = bool(
        ui.get("dialog_open")
        or obs.get("dialog_open")
        or obs.get("in_dialog")
        or dialog.get("open")
        or obs.get("dialog_options")
    )
    return {
        "on_target_map": bool(cur_map is not None and tgt_map is not None and cur_map == tgt_map),
        "target_npc_visible": bool(tgt_npc is not None and any(
            (n.get("id") == tgt_npc if isinstance(n, dict) else n == tgt_npc) for n in npcs
        )),
        "dialog_open": dialog_open,
        "interactive_in_range": bool(len(resources) > 0),
        "last_failure_class": str(last_failure_class or "none"),
        "steps_since_world_change": int(steps_since_world_change),
    }


@dataclass
class DecisionResult:
    chosen: dict[str, Any]
    confidence: float
    source: str  # "ranker" | "ranker_suppressed" | "state_seeking_fallback" | "conformal_fallback"
    relational_features: dict[str, Any]
    all_annotated: list[dict[str, Any]]
    conformal: dict[str, Any] | None = None
    mask_only_top: dict[str, Any] | None = None
    mask_only_scores: list[dict[str, Any]] | None = None


def _mask_only_score(cand: dict[str, Any]) -> float:
    """Mask-only baseline score: fraction of passed predicates (decision layer).

    Previously computed inside ``agent.predicates.mask_candidates``; the
    legality layer emits only hard invariants, scoring lives here.
    """
    pv = cand.get("pre_vector") or {}
    total = len(pv)
    passed = sum(1 for v in pv.values() if v)
    if total:
        return float(passed / total)
    return 1.0 if cand.get("blocked") is None else 0.0


def select_action(
    obs: dict[str, Any],
    target: dict[str, Any],
    candidates: list[dict[str, Any]],
    ranker_fn: Callable[[dict[str, Any], list[dict[str, Any]]], list[tuple[dict[str, Any], float]]],
    fallback_fn: Callable[[dict[str, Any], dict[str, Any], dict[str, Any]], dict[str, Any]],
    last_failure_class: str = "none",
    steps_since_world_change: int = 0,
    min_confidence: float = 0.50,
    ranker_disabled: bool | None = None,
    ranker_disabled_tools: set[str] | list[str] | tuple[str, ...] | None = None,
    conformal_gate: Any = None,
) -> DecisionResult:
    rel_feats = compute_relational_features(
        obs=obs,
        target=target,
        last_failure_class=last_failure_class,
        steps_since_world_change=steps_since_world_change,
    )
    rel_feats["target"] = target
    rel_feats["obs"] = obs
    legal, all_annotated = mask_candidates(candidates, obs)
    rel_feats["legal_alternatives"] = len(legal)
    planned_tool = target.get("action") or target.get("tool")
    if planned_tool:
        planned_args = target.get("args") if isinstance(target.get("args"), dict) else {}
        rel_feats["target_action_legal"] = any(
            c.get("tool") == planned_tool and (c.get("args") or {}) == planned_args
            for c in legal
        )

    mask_only_scores = [
        {
            "tool": c.get("tool", ""),
            "args": c.get("args", {}),
            "mask_only_score": _mask_only_score(c),
            "is_legal": bool(c.get("is_legal", False)),
        }
        for c in all_annotated
    ]
    legal_mask_scored = [s for s in mask_only_scores if s["is_legal"]]
    mask_only_top = max(legal_mask_scored, key=lambda s: s["mask_only_score"]) if legal_mask_scored else None

    if ranker_disabled is None:
        # Single canonical field; ranker_disabled kept for backward compat.
        ranker_disabled = bool(getattr(ranker_fn, "effective_disabled", getattr(ranker_fn, "ranker_disabled", False)))
    if ranker_disabled_tools is None:
        ranker_disabled_tools = getattr(ranker_fn, "ranker_disabled_tools", [])
    # Control tools (state.snapshot, ui.*) can never be weak-disabled; only global/lane disable applies.
    disabled_tools = {str(t) for t in (ranker_disabled_tools or []) if t and not is_control_tool(t)}

    def safe_fallback() -> dict[str, Any]:
        raw = fallback_fn(obs, target, rel_feats)
        if not isinstance(raw, dict) or not raw.get("tool"):
            raw = {"tool": "state.snapshot", "args": {}}
        _, annotated = mask_candidates([raw], obs)
        chosen = annotated[0]
        if not any((c.get("tool"), c.get("args") or {}) == (chosen.get("tool"), chosen.get("args") or {}) for c in all_annotated):
            all_annotated.append(chosen)
        if not chosen.get("is_legal", False):
            # A fallback is not a permission to bypass the predicate mask.
            _, snapshot = mask_candidates([{"tool": "state.snapshot", "args": {}}], obs)
            return snapshot[0] if snapshot else {"tool": "state.snapshot", "args": {}, "pre_vector": {}, "is_legal": True}
        for cand in all_annotated:
            if (cand.get("tool"), cand.get("args") or {}) == (chosen.get("tool"), chosen.get("args") or {}):
                return cand
        return chosen

    # Explicit guard: when ranker is globally/lane disabled, never call model for scoring.
    if legal and not ranker_disabled:
        scored = ranker_fn(rel_feats, legal)
        ranked = sorted(scored, key=lambda x: x[1], reverse=True)
        best_cand, best_score = ranked[0]
        best_tool = str(best_cand.get("tool", ""))

        if best_tool in disabled_tools:
            fallback_cand = safe_fallback()
            return DecisionResult(
                chosen=fallback_cand,
                confidence=float(best_score),
                source="ranker_suppressed",
                relational_features=rel_feats,
                all_annotated=all_annotated,
                mask_only_top=mask_only_top,
                mask_only_scores=mask_only_scores,
            )

        if conformal_gate is not None:
            if hasattr(conformal_gate, "gate_ranked_candidates"):
                gate_decision = conformal_gate.gate_ranked_candidates(ranked)
            else:
                gate_decision = conformal_gate(ranked)
            accepted = bool(getattr(gate_decision, "accepted", False))
            gate_chosen = getattr(gate_decision, "chosen", None)
            gate_info = {
                "accepted": accepted,
                "threshold": float(getattr(gate_decision, "threshold", float("nan"))),
                "reason": str(getattr(gate_decision, "reason", "")),
                "prediction_set_size": len(getattr(gate_decision, "prediction_set", []) or []),
            }
            if accepted and gate_chosen is not None:
                return DecisionResult(
                    chosen=gate_chosen,
                    confidence=float(best_score),
                    source="ranker",
                    relational_features=rel_feats,
                    all_annotated=all_annotated,
                    conformal=gate_info,
                    mask_only_top=mask_only_top,
                    mask_only_scores=mask_only_scores,
                )
            fallback_cand = safe_fallback()
            return DecisionResult(
                chosen=fallback_cand,
                confidence=float(best_score),
                source="conformal_fallback",
                relational_features=rel_feats,
                all_annotated=all_annotated,
                conformal=gate_info,
                mask_only_top=mask_only_top,
                mask_only_scores=mask_only_scores,
            )

        if best_score >= min_confidence:
            return DecisionResult(
                chosen=best_cand,
                confidence=best_score,
                source="ranker",
                relational_features=rel_feats,
                all_annotated=all_annotated,
                mask_only_top=mask_only_top,
                mask_only_scores=mask_only_scores,
            )

    fallback_cand = safe_fallback()
    return DecisionResult(
        chosen=fallback_cand,
        confidence=1.0,
        source="state_seeking_fallback",
        relational_features=rel_feats,
        all_annotated=all_annotated,
        mask_only_top=mask_only_top,
        mask_only_scores=mask_only_scores,
    )
