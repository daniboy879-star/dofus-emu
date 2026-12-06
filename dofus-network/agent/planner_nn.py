"""Planner with a learned tool choice instead of an if-chain.

`QuestPlanner.plan_objective` picks tools with hardcoded rules. This class keeps the same
interface but asks a small network which tool to use so the choice can be trained.

Learned: which tool. Plumbing: turning objective params into args (data movement).
Model optional: without it the deterministic planner is used.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

from agent.planner import QuestPlanner
from agent.policy_replay import PolicyReplay
from agent.policy_replay import ToolBiasTracker, apply_tool_bias  # noqa: F401  (re-exported: test_calibration / tools/test_fit_tool_bias import them from here)

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MODEL = Path(os.environ.get("DOFUS_TOOL_POLICY_MODEL") or (REPO_ROOT / "models" / "tool_policy.onnx"))
# Most model-proposed (not rule-offered) calls plan_objective may append per
# step. Bounds a confident-but-wrong head to three extra candidates; the
# plumbing guard (non-empty args_for_tool) decides which tools qualify.
PROPOSAL_LIMIT = 3


class NNPlanner(QuestPlanner, PolicyReplay):
    """Learned-tool-choice planner subclassing QuestPlanner.

    Uses the deployed tool-policy ONNX model (``tool_policy_31.onnx`` when present,
    else ``tool_policy.onnx``) to rank tools; falls back to deterministic
    QuestPlanner when no model is loadable.
    """

    def __init__(self, level_hint: int = 60, store: Any = None,
                 stack_mode: Optional[str] = None, *, model_path: Optional[Path] = None,
                 tool_penalty: Optional[dict] = None) -> None:
        super().__init__(level_hint=level_hint, store=store)
        self._explicit_replay_model = model_path is not None
        self._init_replay(model_path, stack_mode, tool_penalty)
        self._model = None
        self._model_path: Optional[Path] = None
        self._note = "rule (no model)"

    @property
    def note(self) -> str:
        return self._note

    @note.setter
    def note(self, value: str) -> None:
        self._note = value

    @property
    def stack_note(self) -> str:
        return f"offline stack={self.stack_mode}"

    def _ensure_model(self) -> None:
        """An explicit checkpoint is for replay; the host keeps its existing loader."""
        if self._explicit_replay_model:
            self._ensure_replay_model()
            return
        try:
            import onnxruntime as ort
        except ImportError:
            self._note = "rule (onnxruntime not installed)"
            return

        for candidate in (
            REPO_ROOT / "models" / "tool_policy_31.onnx",
            REPO_ROOT / "models" / "tool_policy.onnx",
        ):
            if candidate.is_file():
                try:
                    self._model = ort.InferenceSession(
                        str(candidate), providers=["CPUExecutionProvider"]
                    )
                    self._model_path = candidate
                    self._note = f"model ({candidate.name})"
                    return
                except Exception:  # noqa: BLE001
                    continue
        self._note = "rule (no loadable model)"

    def plan_objective(self, quest: Dict[str, Any], step_idx: int,
                       obj: Dict[str, Any], obs: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Plan the next action for a quest step.

        Gets candidates from QuestPlanner, then re-ranks them with the learned
        tool-policy ONNX model when one is loaded. The model's top-scoring
        tools (up to PROPOSAL_LIMIT) are also offered when the rules did not
        propose them, provided the shared arg plumbing can build real args for
        them (empty args = not applicable to this objective, so e.g. a hunt on
        a text-only objective stays impossible).
        Falls back to the deterministic QuestPlanner ordering when no model is
        available.
        """
        candidates = super().plan_objective(quest, step_idx, obj, obs)
        if self._model is None or not candidates:
            return candidates

        # Featurize the observation into a 42-dim vector for the model.
        try:
            features = self._obs_to_features(obs, step_idx=step_idx)
        except Exception:  # noqa: BLE001
            return candidates

        try:
            import numpy as np
            # The deployed artifact is float32; feeding float64 raised
            # InvalidArgument on every call and the except below silently
            # returned the rule order -- the head never actually ranked.
            x = np.asarray([features], dtype="float32")
            try:
                feed_name = self._model.get_inputs()[0].name
            except Exception:  # noqa: BLE001 -- test doubles may not expose inputs
                feed_name = "features"
            logits = self._model.run(None, {feed_name: x})[0][0]
            tool_scores = {name: float(logits[i]) for i, name in enumerate(self._tools)}
        except Exception:  # noqa: BLE001
            return candidates

        def _tool_of(call: Any) -> str:
            if isinstance(call, dict):
                return call.get("tool") or call.get("name") or ""
            return getattr(call, "tool", "") or ""

        def _args_of(call: Any) -> Any:
            if isinstance(call, dict):
                return call.get("args") or {}
            return getattr(call, "args", {}) or {}

        # Retired at this layer: the deliver branch's farm.start fallback.
        # Its args are plumbing-identical (args_for_tool), so when a model is
        # loaded the rule call is dropped and the proposal below re-offers
        # farm.start exactly when the head itself rates it (measured on
        # val.jsonl: top-3 and at/above quest.advance on 91.6% of
        # farm-labelled deliver rows). QuestPlanner keeps the branch -- it is
        # the simulator's teacher and the rule-only fallback.
        try:
            from agent.features import DELIVER_TYPES
            from agent.planner_utils import args_for_tool as _args_for_tool

            if isinstance(obj, dict) and obj.get("type_id") in DELIVER_TYPES:
                farm_args = _args_for_tool("farm.start", quest, obj, obs)
                if farm_args:
                    candidates = [
                        c for c in candidates
                        if not (_tool_of(c) == "farm.start" and _args_of(c) == farm_args)
                    ]
        except Exception:  # noqa: BLE001 -- filter is best-effort; rule candidates stand
            pass

        # Model-first proposal: offer the model's top tools even when the rules
        # did not candidate them -- args still come from the shared plumbing, and
        # only when that plumbing can build them for this objective.
        try:
            from agent.planner_utils import args_for_tool

            offered = {_tool_of(c) for c in candidates}
            # Only tools the model rates at least as highly as the best rule
            # option are proposed: a tie at the bottom of the ranking must not
            # invent candidates the model is indifferent about.
            best_offered = max(
                (tool_scores.get(name, -1e9) for name in offered), default=-1e9)
            added = 0
            for tool_name, _tool_score in sorted(tool_scores.items(), key=lambda kv: -kv[1]):
                if added >= PROPOSAL_LIMIT or _tool_score < best_offered:
                    break
                if not tool_name or tool_name in offered:
                    continue
                proposed = args_for_tool(tool_name, quest, obj, obs)
                if proposed:
                    candidates = [*candidates, {"tool": tool_name, "args": proposed}]
                    added += 1
        except Exception:  # noqa: BLE001 -- proposal is best-effort; rule candidates stand
            pass

        # Re-rank candidates by model score, keeping QuestPlanner's structure.
        def score(call: Any) -> float:
            return tool_scores.get(_tool_of(call), -1e9)

        return sorted(candidates, key=score, reverse=True)

    def _obs_to_features(self, obs: Dict[str, Any], step_idx: int = 0) -> List[float]:
        """Build the deployed tool-policy model's 42-dim feature vector.

        Layout is PINNED by the shipped artifact (tool_policy_31.onnx /
        tool_policy.onnx): indices 0-15 objective type by raw type id, 16-23
        zone, 24-33 player stats, 34-41 tool hints. ``features.py``'s
        ``objective_features`` is also 42 wide but a DIFFERENT layout
        (OBJECTIVE_TYPES order + quest-level/step/history slots) feeding the
        local-policy head; swapping featurisers without retraining the
        artifact would silently permute its inputs. Unifying the two means
        retraining tool_policy on the features.py layout first -- until then
        this duplication is load-bearing, not drift.
        """
        feats = [0.0] * 42

        # --- one-hot: objective type (indices 0-15) ---
        obj_type = int(obs.get("objective_type", 0))
        if 0 <= obj_type < 16:
            feats[obj_type] = 1.0

        # --- one-hot: map zone / subarea (indices 16-23) ---
        zone = int(obs.get("zone", 0))
        if 16 <= zone < 24:
            feats[zone] = 1.0

        # --- continuous: player stats (indices 24-33) ---
        feats[24] = float(obs.get("hp", 0)) / max(1.0, float(obs.get("max_hp", 1)))   # HP ratio
        feats[25] = float(obs.get("ap", 0)) / 6.0                                       # AP ratio
        feats[26] = float(obs.get("mp", 0)) / 6.0                                       # MP ratio
        feats[27] = min(1.0, float(obs.get("level", 1)) / 200.0)                        # level ratio
        feats[28] = min(1.0, float(obs.get("kamas", 0)) / 1_000_000.0)                  # kamas
        feats[29] = float(obs.get("weight", 0)) / max(1.0, float(obs.get("weight_max", 1)))  # load
        feats[30] = 1.0 if obs.get("in_fight") else 0.0                                 # in fight
        feats[31] = 1.0 if obs.get("connected") else 0.0                               # connected
        feats[32] = float(obs.get("distance_to_target", 0)) / 100.0                    # distance
        feats[33] = float(obs.get("step_idx", step_idx)) / 1000.0                      # step progress

        # --- one-hot: tool context hints (indices 34-41) ---
        hint = str(obs.get("hint", "")).lower()
        hint_map = {
            "fight": 34, "nav": 35, "quest": 36, "inv": 37,
            "hdv": 38, "farm": 39, "chat": 40, "safe": 41,
        }
        for word, idx in hint_map.items():
            if word in hint:
                feats[idx] = 1.0

        return feats

    @property
    def _tools(self) -> List[str]:
        """Tool names in model output order (31 tools, matches capabilities.json)."""
        try:
            import json
            cap_path = REPO_ROOT / "data" / "capabilities.json"
            with open(cap_path, "r", encoding="utf-8") as fh:
                caps = json.load(fh)
            return [c["id"] for c in caps["capabilities"]]
        except Exception:  # noqa: BLE001
            return [f"tool_{i}" for i in range(31)]
