"""Commitment-aware credit allocation (CACA) for delayed live outcomes.

A commitment is a dispatched action's promise: (id, tau, args, goal, Phi, psi, T_exp, sigma).
Only final states teach (w_learn). Attribution is at-most-once via event dedup; 0 matches
=> unclaimed, 2+ => AMBIGUOUS (no teaching), 1 => CREDITED. Never fail before T_exp.
"""
from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

PENDING, CREDITED, EXPIRED, AMBIGUOUS = "PENDING", "CREDITED", "EXPIRED", "AMBIGUOUS"
FINAL = frozenset({CREDITED, EXPIRED, AMBIGUOUS})

DELTA_MAX_S: Dict[str, float] = {
    "nav.goto": 120.0, "quest.advance": 90.0, "fight.join": 300.0, "farm.start": 600.0,
    "hdv.buy": 180.0, "shop.buy": 180.0, "hdv.list": 180.0,
    "inv.equip": 60.0, "ui.tap": 60.0, "ui.icons": 60.0, "tap.interactive": 60.0,
}
DEFAULT_DELTA_S = 60.0
WORLD_KEYS = frozenset({
    "map_id", "cell", "x", "y", "in_fight", "in_dialog", "dialog_message",
    "dialog_replies", "objective_id", "quest_id", "level", "hp", "inventory_size", "kamas",
})
DEFAULT_WEIGHTS = (0.5, 0.3, 0.2)
DEFAULT_GAMMA = 0.99
DEFAULT_C_NOOP = 0.05


def _num(value: Any, default: Optional[float] = None) -> Optional[float]:
    try:
        n = float(value)
    except (TypeError, ValueError):
        return default
    return n if n == n else default


def _nested(state: Any, *path: str) -> Any:
    cur = state
    for part in path:
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
    return cur


def goal_potential(state: Any, goal: Optional[Dict[str, Any]] = None,
                   weights: Sequence[float] = DEFAULT_WEIGHTS) -> float:
    """Signed progress potential Phi(s, g) in [-1, +1]. Unknown denominators are skipped."""
    if not isinstance(state, dict):
        return 0.0
    goal = goal if isinstance(goal, dict) else {}
    w_step, w_prog, w_hops = (tuple(weights) + (0.0, 0.0, 0.0))[:3]
    step = _num(state.get("step_idx"), _num(_nested(state, "current_objective", "step"), 0.0)) or 0.0
    s_max = _num(goal.get("S_max"), _num(state.get("S_max"), 0.0)) or 0.0
    progress = _num(state.get("obj_counter"), _num(state.get("objectives_completed"), 0.0)) or 0.0
    c_max = _num(goal.get("C_max"), _num(state.get("C_max"), 0.0)) or 0.0
    hops = _num(state.get("hops_to_target"), _num(state.get("hops"), None))
    h_max = _num(goal.get("H_max"), _num(state.get("H_max"), 1.0)) or 0.0
    phi = 0.0
    if s_max > 0:
        phi += w_step * step / s_max
    if c_max > 0:
        phi += w_prog * progress / c_max
    if hops is not None and h_max > 0:
        phi -= w_hops * min(max(0.0, hops), h_max) / h_max
    return max(-1.0, min(1.0, phi))


def goal_identity(goal: Any, observation: Any = None,
                  args: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Stable identity of the objective an action was aimed at."""
    out: Dict[str, Any] = {}
    args = args if isinstance(args, dict) else {}
    for key in ("quest_id", "item_id", "map_id", "monster_id"):
        if args.get(key) is not None:
            out[key] = args[key]
    if isinstance(observation, dict):
        current = observation.get("current_objective")
        if isinstance(current, dict):
            for src, dst in (("quest_id", "quest_id"), ("objective_id", "objective_id")):
                if current.get(src) is not None:
                    out.setdefault(dst, current[src])
    if isinstance(goal, str) and goal.strip():
        out["text"] = goal.strip()[:120]
    return out


def _canonical(payload: Any) -> str:
    try:
        return json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str, separators=(",", ":"))
    except (TypeError, ValueError):
        return repr(payload)


def event_uid(kind: str, payload: Any, ts: float, dedup_s: float) -> str:
    """Dedup key: same facts in the same time bucket are one event."""
    bucket = int(ts / max(1e-6, float(dedup_s)))
    return hashlib.sha1(("%s|%s|%d" % (kind, _canonical(payload), bucket)).encode("utf-8")).hexdigest()[:24]


@dataclass
class Commitment:
    id: str
    tool: str
    args: Dict[str, Any]
    tau: float
    delta_max: float
    seq: int = 0
    goal: Dict[str, Any] = field(default_factory=dict)
    phi: float = 0.0
    promise: str = ""
    sigma: str = PENDING
    w_learn: bool = True
    resolved_at: Optional[float] = None
    reward: Optional[float] = None
    event_uid: str = ""
    note: str = ""

    @property
    def t_exp(self) -> float:
        return self.tau + self.delta_max

    @property
    def pending(self) -> bool:
        return self.sigma == PENDING

    def as_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id, "tool": self.tool, "args": dict(self.args),
            "tau": round(self.tau, 3), "t_exp": round(self.t_exp, 3),
            "goal": dict(self.goal), "phi": round(self.phi, 4),
            "promise": self.promise, "sigma": self.sigma, "w_learn": self.w_learn,
            "reward": self.reward, "event": self.event_uid, "note": self.note,
        }


@dataclass
class Event:
    uid: str
    ts: float
    kind: str
    changed: Tuple[str, ...]
    before: Dict[str, Any]
    after: Dict[str, Any]
    reward: float = 0.0
    steps: int = 0
    payload: Dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> Dict[str, Any]:
        return {"uid": self.uid, "ts": round(self.ts, 3), "kind": self.kind,
                "changed": list(self.changed), "reward": self.reward}


@dataclass
class Attribution:
    event: Event
    status: str
    commitment_id: str = ""
    rewarded: Tuple[str, ...] = ()
    reward: float = 0.0
    note: str = ""

    def as_dict(self) -> Dict[str, Any]:
        return {
            "event": self.event.uid, "status": self.status, "commitment": self.commitment_id,
            "rewarded": list(self.rewarded), "reward": round(self.reward, 4), "note": self.note,
        }


class CommitmentLedger:
    """Bounded PENDING set, at-most-once events, final states only teach."""

    def __init__(self, max_items: int = 8, dedup_s: float = 1.0,
                 gamma: float = DEFAULT_GAMMA, c_noop: float = DEFAULT_C_NOOP,
                 max_consumed: int = 4096) -> None:
        self.max_items = max(1, int(max_items))
        self.dedup_s = max(1e-6, float(dedup_s))
        self.gamma = float(gamma)
        self.c_noop = float(c_noop)
        self.max_consumed = max(64, int(max_consumed))
        self.items: List[Commitment] = []
        self.history: List[Commitment] = []
        self.consumed: Dict[str, float] = {}
        self.unclaimed = 0
        self.duplicates = 0
        self.evicted = 0
        self._seq = 0

    def register(self, tool: str, args: Optional[Dict[str, Any]] = None, *, goal: Any = None,
                 state: Any = None, phi: Optional[float] = None, promise: str = "",
                 delta_max: Optional[float] = None, now: Optional[float] = None) -> Commitment:
        now = time.time() if now is None else float(now)
        self.advance(now)
        if len(self.items) >= self.max_items:
            victim = min(self.items, key=lambda item: (item.t_exp, item.tau))
            self._expire(victim, now, note="ledger_full")
            self.evicted += 1
        self._seq += 1
        args = dict(args or {})
        identity = goal_identity(goal, state, args)
        value = goal_potential(state, identity) if phi is None else float(phi)
        commitment = Commitment(
            id="c%d" % self._seq, tool=str(tool), args=args, tau=now, seq=self._seq,
            delta_max=float(delta_max if delta_max is not None else DELTA_MAX_S.get(tool, DEFAULT_DELTA_S)),
            goal=identity, phi=max(-1.0, min(1.0, value)), promise=str(promise or ""),
        )
        self.items.append(commitment)
        return commitment

    def _finalize(self, commitment: Commitment, sigma: str, now: float,
                  reward: Optional[float], w_learn: bool, note: str = "") -> None:
        commitment.sigma = sigma
        commitment.resolved_at = now
        commitment.reward = reward
        commitment.w_learn = bool(w_learn) and sigma in (CREDITED, EXPIRED)
        commitment.note = note or commitment.note
        self.items = [item for item in self.items if item is not commitment]
        self.history.append(commitment)
        if len(self.history) > 4096:
            del self.history[:len(self.history) - 4096]

    def _expire(self, commitment: Commitment, now: float, note: str = "") -> None:
        if commitment.sigma != PENDING:
            return
        self._finalize(commitment, EXPIRED, now, -abs(self.c_noop), True, note=note or "deadline passed")

    def advance(self, now: Optional[float] = None) -> List[Commitment]:
        now = time.time() if now is None else float(now)
        expired: List[Commitment] = []
        for commitment in list(self.items):
            if commitment.sigma == PENDING and now > commitment.t_exp:
                self._expire(commitment, now)
                expired.append(commitment)
        return expired

    @staticmethod
    def _world_moved(event: Event) -> bool:
        return event.reward > 0 or bool(set(event.changed) & WORLD_KEYS)

    def promise_met(self, commitment: Commitment, event: Event) -> bool:
        tool = commitment.tool
        if tool == "nav.goto":
            try:
                from agent.verifier import promise_state
                return promise_state(tool, commitment.args, event.before, event.after) == "met"
            except Exception:
                return False
        if tool == "quest.advance":
            return event.reward > 0 or bool(set(event.changed) & {"dialog_message", "dialog_replies", "objective_id", "quest_id", "level"})
        if tool in ("fight.join", "farm.start"):
            return any(_num(event.payload.get(key), 0.0) > 0 for key in ("kills", "drops", "bought", "qty")) or "in_fight" in event.changed
        return self._world_moved(event)

    def observe(self, event: Event) -> Attribution:
        if event.uid in self.consumed:
            self.duplicates += 1
            return Attribution(event=event, status="duplicate", note="event already consumed")
        self.advance(event.ts)
        matches = [c for c in self.items if c.sigma == PENDING and c.tau <= event.ts <= c.t_exp and self.promise_met(c, event)]
        self.consumed[event.uid] = event.ts
        if len(self.consumed) > self.max_consumed:
            for uid, _ in sorted(self.consumed.items(), key=lambda pair: pair[1])[:len(self.consumed) - self.max_consumed]:
                self.consumed.pop(uid, None)
        if not matches:
            self.unclaimed += 1
            return Attribution(event=event, status="unclaimed", note="no pending commitment promised this")
        if len(matches) > 1:
            for commitment in matches:
                self._finalize(commitment, AMBIGUOUS, event.ts, None, False, note="collision: %d candidates" % len(matches))
            return Attribution(event=event, status="ambiguous", rewarded=tuple(c.id for c in matches), note="ambiguous attribution")
        commitment = matches[0]
        steps = int(event.steps) if event.steps else max(0, self._seq - commitment.seq)
        phi_after = goal_potential(event.after, commitment.goal)
        reward = float(event.reward) + (self.gamma ** max(0, steps)) * phi_after - commitment.phi
        self._finalize(commitment, CREDITED, event.ts, reward, True, note="credited by %s" % event.uid)
        return Attribution(event=event, status="credited", commitment_id=commitment.id, rewarded=(commitment.id,), reward=reward)

    def ingest(self, before: Any, after: Any, *, ts: Optional[float] = None, verdict: Optional[str] = None,
               payload: Optional[Dict[str, Any]] = None, kind: str = "observation", steps: int = 0) -> Attribution:
        now = time.time() if ts is None else float(ts)
        before = before if isinstance(before, dict) else {}
        after = after if isinstance(after, dict) else {}
        try:
            from agent.verifier import changed_keys
            changed = tuple(changed_keys(before, after))
        except Exception:
            changed = ()
        payload = dict(payload or {})
        body = {
            "changed": list(changed), "map_id": after.get("map_id"),
            "objective": _nested(after, "current_objective", "objective_id"),
            "quest": _nested(after, "current_objective", "quest_id"),
        }
        body.update({key: payload[key] for key in ("kills", "drops", "qty", "bought") if key in payload})
        event = Event(
            uid=event_uid(kind, body, now, self.dedup_s), ts=now, kind=kind, changed=changed,
            before=before, after=after, reward=1.0 if verdict == "advanced" else 0.0,
            steps=max(0, int(steps)), payload=payload,
        )
        return self.observe(event)

    def pending(self, now: Optional[float] = None) -> List[Commitment]:
        now = time.time() if now is None else float(now)
        self.advance(now)
        return [c for c in self.items if c.sigma == PENDING]

    def stats(self) -> Dict[str, Any]:
        by_sigma: Dict[str, int] = {}
        for commitment in self.history:
            by_sigma[commitment.sigma] = by_sigma.get(commitment.sigma, 0) + 1
        return {
            "pending": sum(1 for c in self.items if c.sigma == PENDING), "registered": self._seq,
            "finalized": len(self.history), "by_sigma": by_sigma,
            "duplicates": self.duplicates, "unclaimed": self.unclaimed, "evicted": self.evicted,
        }

    def teaching_rows(self) -> List[Dict[str, Any]]:
        return [c.as_dict() for c in self.history if c.w_learn]
