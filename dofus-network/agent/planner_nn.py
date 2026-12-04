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
