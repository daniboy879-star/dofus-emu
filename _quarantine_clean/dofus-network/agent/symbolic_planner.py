"""Symbolic planning skeleton grounded in agent predicates and state seeking.

This module defines a PDDL/HTN/SMT-style planning interface for the Dofus agent.
It is intentionally a skeleton: the interfaces are stable enough for callers and
tests to target, while the solver backends can be replaced incrementally.

Grounding:
- ``agent.predicates`` provides dispatch-time predicate evaluation and candidate
  masking. Action applicability and goal checks reuse that vocabulary.
- ``agent.state_seeker`` provides the deterministic fallback ladder when no
  symbolic plan is available or search exhausts its budget.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence

from agent.predicates import evaluate_predicates, mask_candidates
from agent.state_seeker import LADDER, state_seeking_fallback

Observation = dict[str, Any]
State = Mapping[str, Any]
Args = dict[str, Any]
PredicateVector = dict[str, bool]
Effect = Callable[[Observation], Observation]


@dataclass(frozen=True)
class Precondition:
    """PDDL-style predicate precondition.

    ``name`` is a predicate identifier. When ``tool`` is provided, evaluation is
    delegated to ``evaluate_predicates(tool, args, observation)`` and this
    precondition checks the named predicate in the returned vector. Otherwise it
    checks ``observation[name]`` (or ``state_key``) for truthiness/equality.
    """

    name: str
    expected: Any = True
    tool: Optional[str] = None
    args: Args = field(default_factory=dict)
    state_key: Optional[str] = None
    description: str = ""

    def holds(self, observation: Optional[Observation], state: Optional[State] = None) -> bool:
        obs = observation if isinstance(observation, dict) else {}
        if self.tool is not None:
            pre_vec, _blocked = evaluate_predicates(self.tool, self.args, obs)
            if self.name in pre_vec:
                return pre_vec[self.name] == bool(self.expected)
            # A predicate absent from the tool-specific vector is treated as not
            # explicitly constrained by predicates.py; fall back to state/obs.
        key = self.state_key or self.name
        source: Mapping[str, Any] = state if isinstance(state, Mapping) else obs
        if self.expected is True:
            return bool(source.get(key))
        if self.expected is False:
            return not bool(source.get(key))
        return source.get(key) == self.expected


@dataclass(frozen=True)
class Goal:
    """PDDL/HTN goal description.

    A goal is satisfied when all required predicates hold and all ``state_equals``
    entries match the observation/state. ``target`` carries the state-seeker
    target payload so symbolic planning and fallback share the same intent.
    """

    name: str
    predicates: tuple[Precondition, ...] = ()
    state_equals: Mapping[str, Any] = field(default_factory=dict)
    target: Mapping[str, Any] = field(default_factory=dict)
    priority: int = 0
    description: str = ""

    def is_satisfied(self, observation: Optional[Observation], state: Optional[State] = None) -> bool:
        obs = observation if isinstance(observation, dict) else {}
        source: Mapping[str, Any] = state if isinstance(state, Mapping) else obs
        for pred in self.predicates:
            if not pred.holds(obs, source):
                return False
        for key, expected in self.state_equals.items():
            if source.get(key) != expected:
                return False
        return True


@dataclass(frozen=True)
class EffectSpec:
    """Declarative effect skeleton used by PDDL/SMT-style planners.

    The skeleton keeps effects data-oriented; ``apply`` can be used by graph
    search to simulate successors when a concrete transition model is unavailable.
    """

    set_values: Mapping[str, Any] = field(default_factory=dict)
    delete_keys: tuple[str, ...] = ()
    description: str = ""

    def apply(self, observation: Observation) -> Observation:
        nxt = dict(observation)
        for key in self.delete_keys:
            nxt.pop(key, None)
        nxt.update(self.set_values)
        return nxt


@dataclass
class ActionSchema:
    """PDDL-style action schema with HTN/SMT extension points.

    - PDDL: ``preconditions`` + ``effects`` over observation predicates/state.
    - HTN: ``methods`` can decompose this abstract action into subgoals/actions.
    - SMT: ``constraints`` can carry solver-specific constraints/cost terms.
    """

    name: str
    tool: str
    args: Args = field(default_factory=dict)
    preconditions: tuple[Precondition, ...] = ()
    effects: tuple[EffectSpec, ...] = ()
    cost: float = 1.0
    methods: tuple["MethodSchema", ...] = ()
    constraints: tuple["Constraint", ...] = ()
    description: str = ""

    def applicable(self, observation: Optional[Observation], state: Optional[State] = None) -> bool:
        obs = observation if isinstance(observation, dict) else {}
        pre_vec, blocked = evaluate_predicates(self.tool, self.args, obs)
        if blocked is not None:
            return False
        # Tool-specific predicate vector is advisory/grounding; explicit schema
        # preconditions decide semantic applicability.
        for pred in self.preconditions:
            if not pred.holds(obs, state):
                return False
        # Keep pre_vec referenced so callers can inspect grounding in debugger/tests.
        _ = pre_vec
        return True

    def simulate(self, observation: Observation) -> Observation:
        nxt = dict(observation)
        for effect in self.effects:
            nxt = effect.apply(nxt)
        return nxt


@dataclass(frozen=True)
class Constraint:
    """SMT-style constraint placeholder."""

    name: str
    expression: str
    weight: float = 1.0
    hard: bool = True
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class MethodSchema:
    """HTN method skeleton: decompose a task/goal into ordered subtasks."""

    name: str
    task: str
    subtasks: tuple[str, ...] = ()
    preconditions: tuple[Precondition, ...] = ()
    description: str = ""


@dataclass
class PlanStep:
    action: ActionSchema
    args: Args = field(default_factory=dict)
    reason: str = ""

    def as_call(self) -> dict[str, Any]:
        return {"tool": self.action.tool, "args": dict(self.args), "why": self.reason}


@dataclass
class PlanResult:
    goal: Goal
    steps: list[PlanStep] = field(default_factory=list)
    status: str = "pending"  # pending|ok|fallback|unsatisfied|empty
    solver: str = "none"     # pddl|htn|smt|bfs|graph|state_seeker|none
    cost: float = 0.0
    notes: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.status in {"ok", "fallback"}

    def as_calls(self) -> list[dict[str, Any]]:
        return [step.as_call() for step in self.steps]


def default_action_schemas() -> list[ActionSchema]:
    """Small grounded action catalog; extend/replace per domain."""
    return [
        ActionSchema(
            name="snapshot",
            tool="state.snapshot",
            description="Observe current state.",
            effects=(EffectSpec(description="refresh observation"),),
        ),
        ActionSchema(
            name="close_window",
            tool="ui.close_window",
            preconditions=(Precondition(name="open_windows", expected=True, state_key="open_windows"),),
            effects=(EffectSpec(set_values={"open_windows": []}),),
        ),
        ActionSchema(
            name="nav_goto",
            tool="nav.goto",
            description="Move toward a map/cell target.",
        ),
        ActionSchema(
            name="quest_advance",
            tool="quest.advance",
            description="Advance quest/dialog interaction.",
        ),
    ]


def _action_key(action: ActionSchema) -> tuple[str, str]:
    return (action.tool, repr(sorted(action.args.items())))


def _legal_actions(
    actions: Sequence[ActionSchema],
    observation: Observation,
) -> list[ActionSchema]:
    """Filter actions by predicates.py legality and schema applicability."""
    candidates = [{"tool": a.tool, "args": dict(a.args), "_action": a} for a in actions]
    legal, _annotated = mask_candidates(candidates, observation)
    legal_actions: list[ActionSchema] = []
    for cand in legal:
        action = cand.get("_action")
        if isinstance(action, ActionSchema) and action.applicable(observation):
            legal_actions.append(action)
    # Stable fallback ordering follows the state-seeker ladder where possible.
    ladder_index = {tool: i for i, tool in enumerate(LADDER)}
    legal_actions.sort(key=lambda a: (ladder_index.get(a.tool, len(LADDER)), a.cost, a.name))
    return legal_actions


def bfs_plan(
    goal: Goal,
    observation: Observation,
    actions: Sequence[ActionSchema],
    *,
    max_depth: int = 4,
    max_expansions: int = 256,
) -> PlanResult:
    """Simple BFS/graph fallback over symbolic action schemas.

    The graph nodes are simulated observations obtained by applying declarative
    effects. This is a skeleton search: it is useful when effects are modeled,
    and otherwise degrades to shallow legal-action selection.
    """
    obs = dict(observation) if isinstance(observation, dict) else {}
    if goal.is_satisfied(obs):
        return PlanResult(goal=goal, status="ok", solver="bfs", notes=["goal already satisfied"])

    legal = _legal_actions(actions, obs)
    if not legal:
        return PlanResult(goal=goal, status="unsatisfied", solver="bfs", notes=["no legal actions"])

    # Graph/BFS frontier: (observation, path).
    start_key = repr(sorted(obs.items()))
    seen: set[str] = {start_key}
    queue: deque[tuple[Observation, list[PlanStep]]] = deque([(obs, [])])
    expansions = 0

    while queue and expansions < max_expansions:
        current, path = queue.popleft()
        if len(path) >= max_depth:
            continue
        for action in _legal_actions(actions, current):
            expansions += 1
            nxt = action.simulate(current)
            step = PlanStep(action=action, args=dict(action.args), reason=f"bfs:{action.name}")
            npath = path + [step]
            if goal.is_satisfied(nxt):
                return PlanResult(
                    goal=goal,
                    steps=npath,
                    status="ok",
                    solver="bfs",
                    cost=sum(s.action.cost for s in npath),
                )
            key = repr(sorted(nxt.items()))
            if key in seen:
                continue
            seen.add(key)
            queue.append((nxt, npath))
            if expansions >= max_expansions:
                break

    # If effect simulation cannot progress, return a first legal grounded action as
    # a graph fallback seed. The caller can execute and replan.
    seed = legal[0]
    return PlanResult(
        goal=goal,
        steps=[PlanStep(action=seed, args=dict(seed.args), reason="bfs-seed")],
        status="fallback",
        solver="graph",
        cost=seed.cost,
        notes=["bfs exhausted or effects underspecified; returned legal seed"],
    )


def plan(
    goal: Goal,
    observation: Optional[Observation],
    *,
    actions: Optional[Sequence[ActionSchema]] = None,
    state: Optional[State] = None,
    rel_feats: Optional[dict[str, Any]] = None,
    max_depth: int = 4,
    max_expansions: int = 256,
    allow_state_seeker_fallback: bool = True,
) -> PlanResult:
    """Plan a path from observation/state to ``goal``.

    Strategy (skeleton):
    1. PDDL/HTN/SMT hooks: accept structured actions/constraints/methods.
    2. BFS/graph fallback: search over declarative effects when available.
    3. State-seeker fallback: deterministic grounded action from
       ``agent.state_seeker.state_seeking_fallback`` when symbolic search fails.
    """
    obs = dict(observation) if isinstance(observation, dict) else {}
    action_schemas = list(actions) if actions is not None else default_action_schemas()

    if goal.is_satisfied(obs, state):
        return PlanResult(goal=goal, status="ok", solver="pddl", notes=["goal already satisfied"])

    # Placeholder for future PDDL/HTN/SMT solvers. The interface is present:
    # ActionSchema.methods/constraints can be consumed by specialized backends.
    bfs_result = bfs_plan(goal, obs, action_schemas, max_depth=max_depth, max_expansions=max_expansions)
    if bfs_result.ok and bfs_result.steps:
        return bfs_result

    if not allow_state_seeker_fallback:
        bfs_result.notes.append("state_seeker fallback disabled")
        return bfs_result

    fallback_rel = dict(rel_feats) if isinstance(rel_feats, dict) else {}
    target = dict(goal.target)
    fb = state_seeking_fallback(obs, target, fallback_rel)
    tool = str(fb.get("tool") or "state.snapshot")
    args = dict(fb.get("args") or {})
    fallback_action = ActionSchema(name=f"fallback:{tool}", tool=tool, args=args, description="state_seeker fallback")
    step = PlanStep(action=fallback_action, args=args, reason="state_seeking_fallback")
    return PlanResult(
        goal=goal,
        steps=[step],
        status="fallback",
        solver="state_seeker",
        cost=fallback_action.cost,
        notes=list(bfs_result.notes) + ["used state_seeking_fallback"],
    )


__all__ = [
    "ActionSchema",
    "Constraint",
    "EffectSpec",
    "Goal",
    "MethodSchema",
    "PlanResult",
    "PlanStep",
    "Precondition",
    "bfs_plan",
    "default_action_schemas",
    "plan",
]
