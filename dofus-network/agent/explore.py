"""Epsilon-greedy exploration over the planner's own next plan (not invented actions).

Live logs have one action per state (~0.2-0.5% effective sample for policy changes);
a randomized arm yields ~50% of eligible rows. The alternative is the planner's next
plan after retiring the chosen quest (available on ~84% of live turns), so both arms
are planner-produced and only objective ordering varies.

Propensities are recorded, not assumed: the alternative is computed before the coin,
so each row carries honest has_alternative/p_explore (epsilon when offered, 0 when
not, absent when ineligible: fight/dialog/tutorial/no quest). Default off; constructed
only with --explore-objectives.
"""
from __future__ import annotations

import random
from typing import Any

from agent.runtime import ToolCall


class ExplorationPolicy:
    """epsilon-greedy between the teacher's plan and the planner's own next plan."""

    def __init__(self, inner: Any, epsilon: float = 0.1, seed: int | None = None) -> None:
        eps = float(epsilon)
        if not 0.0 < eps <= 0.5:
            raise ValueError("exploration epsilon must be in (0, 0.5], got %r" % (epsilon,))
        self.inner = inner
        self.epsilon = eps
        self.rng = random.Random(seed)
        self.steps = self.explored = self.skipped = self.offered = 0
        self.last_event: dict[str, Any] | None = None

    def choose(self, goal: str, observation: dict[str, Any], tools: list[str] | None = None) -> ToolCall | None:
        call = self.inner.choose(goal, observation, tools)
        self.steps += 1
        self.last_event = None
        if call is None or not self._offered(observation):
            return call
        alt = self._alternative(goal, observation, tools, call)
        self.offered += 1
        base = {"eligible": True, "has_alternative": alt is not None,
                "p_explore": self.epsilon if alt is not None else 0.0, "arm": "teacher"}
        if alt is None:
            self.skipped += 1
            call.meta = base
            return call
        base.update(teacher_tool=call.tool, teacher_args=dict(call.args or {}))
        if self.rng.random() >= self.epsilon:
            call.meta = base
            return call
        self.explored += 1
        self.last_event = alt.meta = dict(base, explored=True, arm="explore", epsilon=self.epsilon)
        return alt

    def note_result(self, tool: str, ok: bool, note: str, observation: dict[str, Any]) -> None:
        fn = getattr(self.inner, "note_result", None)
        if callable(fn):
            fn(tool, ok, note, observation)

    def _offered(self, observation: Any) -> bool:
        if not isinstance(observation, dict) or observation.get("in_fight") or observation.get("in_dialog"):
            return False
        tut = observation.get("tutorial")
        if isinstance(tut, dict) and tut.get("active"):
            return False
        p = self._planner()
        return getattr(p, "current_quest", None) is not None and callable(getattr(p, "fork", None))

    def _planner(self) -> Any:
        return getattr(self.inner, "planner", self.inner)

    def _alternative(self, goal: str, observation: dict[str, Any],
                     tools: list[str] | None, call: ToolCall) -> ToolCall | None:
        p = self._planner()
        twin = p.fork()
        try:
            twin._skipped.add(int(p.current_quest))
        except (TypeError, ValueError):
            return None
        try:
            alt = twin.choose(goal, observation, tools)
        except Exception:  # noqa: BLE001 - a fork must never take the run down
            return None
        if alt is None or (alt.tool, alt.args) == (call.tool, call.args):
            return None
        return alt
