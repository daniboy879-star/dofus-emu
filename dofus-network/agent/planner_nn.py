"""Planner with a learned tool choice instead of an if-chain.

`QuestPlanner.plan_objective` picks tools with hardcoded rules. This class keeps the same
interface but asks a small network which tool to use so the choice can be trained.

Learned: which tool. Plumbing: turning objective params into args (data movement).
Model optional: without it the deterministic planner is used.
"""

from __future__ import annotations

import hashlib, json, logging, math, os, time
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np

from agent import consult_gate
from agent.calibration import HierarchicalLogOddsTracker
from agent.continuous_routing import sigmoid, termination_prob
from agent.features import DELIVER_TYPES, FIGHT_TYPES, HISTORY_TOKEN_OBS, required_map
from agent.objective_ledger import ObjectiveLedger
from agent.planner import TALK_TYPES, QuestPlanner, _params, args_for_tool

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MODEL = Path(os.environ.get("DOFUS_TOOL_POLICY_MODEL") or (REPO_ROOT / "models" / "tool_policy.onnx"))


def apply_tool_bias(scores: list, tools: list, bias: Dict[str, float],
                    live_penalty: Optional[Dict[str, float]] = None) -> list:
    """Subtract fitted per-tool cost (and optional live penalty) from logits.

    Bias is in post-scale logit units (fitted on the exported graph's logits),
    so apply it directly to graph output. live_penalty is an online sliding-window
    penalty added on top for host-local latency/failure spikes.
    """
    if not bias and not live_penalty:
        return list(scores)
    out = list(scores)
    idx = {name: i for i, name in enumerate(tools)}
    for src in (bias, live_penalty or {}):
        for name, cost in src.items():
            i = idx.get(name)
            if i is not None and (src is not live_penalty or cost):
                out[i] = float(out[i]) - float(cost)
    return out


class ToolBiasTracker:
    """Online sliding-window per-tool latency/failure tracker.

    Produces a per-tool penalty dict for ``apply_tool_bias``. Window is time-based
    so penalties adapt to current host conditions.
    """

    def __init__(self, window_seconds: float = 300.0, latency_penalty_per_sec: float = 0.5,
                 failure_penalty: float = 1.0, max_penalty: float = 3.0) -> None:
        self.window_seconds = window_seconds
        self.latency_penalty_per_sec = latency_penalty_per_sec
        self.failure_penalty = failure_penalty
        self.max_penalty = max_penalty
        self._events: Dict[str, list] = {}

    def record(self, tool: str, latency_s: float, failed: bool) -> None:
        now = time.time()
        ev = self._events.setdefault(tool, [])
        ev.append((now, float(latency_s), bool(failed)))
        cutoff = now - self.window_seconds
        if ev and ev[0][0] < cutoff:
            self._events[tool] = [e for e in ev if e[0] >= cutoff]

    def live_penalty(self, tools: Optional[List[str]] = None) -> Dict[str, float]:
        now = time.time()
        cutoff = now - self.window_seconds
        out: Dict[str, float] = {}
        for name in (tools if tools is not None else list(self._events.keys())):
            recent = [e for e in self._events.get(name, []) if e[0] >= cutoff]
            if not recent:
                continue
            n = len(recent)
            penalty = ((sum(e[1] for e in recent) / n) * self.latency_penalty_per_sec
                       + (sum(1 for e in recent if e[2]) / n) * self.failure_penalty)
            if penalty > 0:
                out[name] = min(penalty, self.max_penalty)
        return out

    def reset(self, tool: Optional[str] = None) -> None:
        if tool is None:
            self._events.clear()
        else:
            self._events.pop(tool, None)


class NNPlanner:
    """Learned-tool-choice planner wrapper around QuestPlanner.

    Uses the deployed tool-policy ONNX model (``tool_policy_31.onnx`` when present,
    else ``tool_policy.onnx``) to pick tools; falls back to deterministic
    QuestPlanner when no model is loadable.
    """

    def __init__(self, level_hint: int = 60, store: Any = None,
                 stack_mode: str = "off") -> None:
        self.level_hint = level_hint
        self.store = store
        self.stack_mode = stack_mode
        self._quest_planner = QuestPlanner(level_hint=level_hint, store=store)
        self._model = None
        self._model_path: Optional[Path] = None
        self._note = "rule (no model)"

    @property
    def note(self) -> str:
        return self._note

    @property
    def stack_note(self) -> str:
        return f"stack={self.stack_mode}"

    def _ensure_model(self) -> None:
        """Load the tool-policy ONNX model if available."""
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
        tool-policy ONNX model when one is loaded. Falls back to the deterministic
        QuestPlanner ordering when no model is available.
        """
        candidates = self._quest_planner.plan_objective(quest, step_idx, obj, obs)
        if self._model is None or not candidates:
            return candidates

        # Featurize the observation into a 42-dim vector for the model.
        try:
            features = self._obs_to_features(obs)
        except Exception:  # noqa: BLE001
            return candidates

        try:
            import numpy as np
            x = np.asarray([features], dtype="float64")
            logits = self._model.run(None, {"features": x})[0][0]
            tool_scores = {name: float(logits[i]) for i, name in enumerate(self._tools)}
        except Exception:  # noqa: BLE001
            return candidates

        # Re-rank candidates by model score, keeping QuestPlanner's structure.
        def score(call: Dict[str, Any]) -> float:
            tool = call.get("tool") or call.get("name") or ""
            return tool_scores.get(tool, -1e9)

        return sorted(candidates, key=score, reverse=True)

    def choose(self, goal: Any, observation: Dict[str, Any], tools: Any = None,
               objective: Optional[Dict[str, Any]] = None) -> Any:
        """Select the top-ranked ToolCall for the current goal and observation."""
        import json as _json
        from agent.runtime import ToolCall
        obs = observation or {}
        pos = obs.get("position") or {}
        state_key = (pos.get("map_id"), pos.get("cell"))
        if getattr(self, "_last_choose_state", None) != state_key:
            self._last_choose_state = state_key
            self._tried_at_state = set()
        goal_str = str(goal or "")
        quest = {"name": goal_str, "goal": goal_str}
        obj = objective if isinstance(objective, dict) else {"goal": goal_str, "text": goal_str}
        candidates = self.plan_objective(quest, 0, obj, obs)
        if not candidates:
            return None
        for cand in candidates:
            if isinstance(cand, ToolCall):
                tc = cand
            else:
                tool_name = cand.get("tool") or cand.get("name") or ""
                args = cand.get("args") or {}
                if not tool_name:
                    continue
                tc = ToolCall(tool=tool_name, args=args)
            sig = (tc.tool, _json.dumps(tc.args or {}, sort_keys=True, default=str))
            if sig not in self._tried_at_state:
                self._tried_at_state.add(sig)
                return tc
        return None

    def _obs_to_features(self, obs: Dict[str, Any]) -> List[float]:
        """Build a 42-dim feature vector from an observation dict.

        Mirrors the live featuriser in ``agent/features.py``: one-hot encodings
        for objective type, map context, and combat state, plus continuous
        player stats (HP ratio, kamas, level, AP/MP, etc.).
        """
        import numpy as np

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
