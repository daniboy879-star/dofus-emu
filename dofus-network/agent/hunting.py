"""Which monster group to fight, and how to get the character into it."""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_STATE = REPO_ROOT / "models" / "hunt_policy.json"

START_BUDGET = 1.0
MIN_BUDGET = 0.5
MAX_BUDGET = 2.5
WIN_GAIN = 1.15
LOSS_DROP = 0.7

DIRECTIONS = ("right", "bottom", "left", "top")
OPPOSITE = {"left": "right", "right": "left", "top": "bottom", "bottom": "top"}


def _num(value: Any, default: float = 0.0) -> float:
    try:
        if value is None or isinstance(value, bool):
            return default
        out = float(value)
        if out != out or out in (float("inf"), float("-inf")):
            return default
        return out
    except (TypeError, ValueError):
        return default


def my_level(snapshot: Dict[str, Any]) -> float:
    character = snapshot.get("character") or {}
    for value in (
        character.get("level"),
        (snapshot.get("characterBaseInformations") or {}).get("level"),
        (character.get("stats") or {}).get("level"),
    ):
        level = _num(value, 0.0)
        if level > 0:
            return level
    return 0.0


def my_hp_fraction(snapshot: Dict[str, Any]) -> Optional[float]:
    top = -1.0
    for key in ("lifePoints", "hp"):
        value = snapshot.get(key)
        if value is not None:
            top = _num(value, -1.0)
            break
    else:
        top = _num((snapshot.get("character") or {}).get("lifePoints"), -1.0)
    maximum = _num(snapshot.get("effectiveMaxLifePoints"), 0.0)
    if maximum <= 0:
        maximum = _num((snapshot.get("character") or {}).get("maxLifePoints"), 0.0)
    if top < 0 or maximum <= 0:
        return None
    return max(0.0, min(1.0, top / maximum))


def group_id(group: Dict[str, Any]) -> Optional[int]:
    for key in ("contextualId", "group_id"):
        value = group.get(key)
        if value is None:
            continue
        try:
            return int(value)
        except (TypeError, ValueError):
            continue
    return None


def group_threat(group: Dict[str, Any]) -> float:
    total = _num(group.get("total_level"), 0.0)
    if total > 0:
        return total
    members = group.get("members") or []
    levels = [_num((m or {}).get("level"), 0.0) for m in members if isinstance(m, dict)]
    known = [lv for lv in levels if lv > 0]
    if known and len(known) == len(levels):
        return float(sum(known))
    count = _num(group.get("member_count"), 0.0) or float(len(members))
    if count <= 0:
        count = float(len(group.get("monster_ids") or []))
    highest = _num(group.get("max_level"), 0.0)
    if count > 0 and highest > 0:
        return count * highest
    return count


def group_summary(group: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "group_id": group_id(group),
        "cell": group.get("cell"),
        "members": int(_num(group.get("member_count"), len(group.get("monster_ids") or []))),
        "total_level": group_threat(group),
        "max_level": group.get("max_level"),
    }


def _scored_groups(groups: Iterable[Any]) -> List[Tuple[float, int, Dict[str, Any]]]:
    scored: List[Tuple[float, int, Dict[str, Any]]] = []
    for group in groups or []:
        if not isinstance(group, dict):
            continue
        gid = group_id(group)
        if gid is None:
            continue
        threat = group_threat(group)
        if threat <= 0:
            continue
        scored.append((threat, gid, group))
    return scored


def choose_group(
    groups: Iterable[Any], level: float, budget: float = START_BUDGET
) -> Tuple[Optional[Dict[str, Any]], str]:
    scored = _scored_groups(groups)
    if not scored:
        return None, "no monster group on this map"
    allowed = max(0.0, level) * max(0.01, budget)
    affordable = [entry for entry in scored if entry[0] <= allowed]
    if not affordable:
        weakest = min(entry[0] for entry in scored)
        return None, (
            "every group here is over budget (weakest is %.0f, budget is %.0f "
            "= level %.0f x %.2f)" % (weakest, allowed, level, budget)
        )
    affordable.sort(key=lambda entry: (-entry[0], entry[1]))
    threat, _, group = affordable[0]
    return group, "threat %.0f within budget %.0f (level %.0f x %.2f)" % (threat, allowed, level, budget)


def weakest_group(groups: Iterable[Any]) -> Optional[Dict[str, Any]]:
    scored = _scored_groups(groups)
    if not scored:
        return None
    scored.sort(key=lambda entry: (entry[0], entry[1]))
    return scored[0][2]


class HuntPolicy:
    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = Path(path) if path is not None else DEFAULT_STATE
        self.budget = START_BUDGET
        self.wins = 0
        self.losses = 0
        self.last_fight_id: Optional[int] = None
        self.last_map: Optional[int] = None
        self.avoid: Optional[str] = None
        self.forced_pending = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "budget": round(self.budget, 4),
            "wins": self.wins,
            "losses": self.losses,
            "last_fight_id": self.last_fight_id,
            "last_map": self.last_map,
            "avoid": self.avoid,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any], path: Optional[Path] = None) -> "HuntPolicy":
        policy = cls(path)
        if not isinstance(data, dict):
            return policy
        policy.budget = min(MAX_BUDGET, max(MIN_BUDGET, _num(data.get("budget"), START_BUDGET)))
        policy.wins = int(_num(data.get("wins"), 0))
        policy.losses = int(_num(data.get("losses"), 0))
        raw = data.get("last_fight_id")
        policy.last_fight_id = None if raw is None else int(_num(raw, 0))
        raw = data.get("last_map")
        policy.last_map = None if raw is None else int(_num(raw, 0))
        avoid = data.get("avoid")
        policy.avoid = avoid if avoid in DIRECTIONS else None
        return policy

    @classmethod
    def load(cls, path: Optional[Path] = None) -> "HuntPolicy":
        target = Path(path) if path is not None else DEFAULT_STATE
        try:
            return cls.from_dict(json.loads(target.read_text(encoding="utf-8")), target)
        except (OSError, ValueError):
            return cls(target)

    def save(self) -> bool:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.to_dict(), indent=1, sort_keys=True), encoding="utf-8")
            tmp.replace(self.path)
            return True
        except OSError:
            return False

    def observe(self, won: bool, forced: bool = False) -> float:
        if won:
            self.wins += 1
            self.budget = min(MAX_BUDGET, self.budget * WIN_GAIN)
        else:
            self.losses += 1
            if not forced:
                self.budget = max(MIN_BUDGET, self.budget * LOSS_DROP)
        return self.budget

    def sync(self, snapshot: Dict[str, Any]) -> Optional[bool]:
        end = snapshot.get("last_fight_end")
        if not isinstance(end, dict):
            return None
        raw = end.get("fight_id")
        if raw is None:
            return None
        try:
            fight_id = int(raw)
        except (TypeError, ValueError):
            return None
        won = end.get("won")
        if not isinstance(won, bool):
            return None
        if self.last_fight_id == fight_id:
            return None
        self.last_fight_id = fight_id
        forced = self.forced_pending
        self.forced_pending = False
        self.observe(won, forced=forced)
        self.save()
        return won

    def travel_order(self) -> List[str]:
        blocked = self.avoid
        return [d for d in DIRECTIONS if d != blocked] + ([blocked] if blocked else [])

    def note_travel(self, direction: str, arrived_map: Any) -> None:
        self.avoid = OPPOSITE.get(direction)
        try:
            self.last_map = None if arrived_map is None else int(arrived_map)
        except (TypeError, ValueError):
            self.last_map = None
        self.save()


def _data_of(result: Any) -> Dict[str, Any]:
    try:
        from agent.executor import payload_of

        inner = payload_of(result)
        if inner:
            return inner
    except Exception as exc:
        logger.debug("[hunting] page read failed: %s", exc)
    data = getattr(result, "data", None)
    return data if isinstance(data, dict) else {}


def _page_read(executor: Any, tool: str, args: Optional[Dict[str, Any]] = None) -> Any:
    read = getattr(executor, "directive", None)
    if callable(read):
        return read(tool, args or {})
    return executor.execute(tool, args or {})


def _join(executor: Any, gid: Any) -> Tuple[Optional[bool], str]:
    try:
        joined = executor.execute("fight.join", {"group_id": gid})
    except Exception as exc:  # noqa: BLE001
        return None, "fight.join raised %s: %s" % (type(exc).__name__, exc)
    ok = bool(getattr(joined, "ok", False))
    data = _data_of(joined)
    engaged = bool(ok and (data.get("in_fight") or data.get("via")))
    detail = "fight.join -> ok=%s %s" % (ok, getattr(joined, "error", None) or "")
    return engaged, detail


def engage(
    executor: Any,
    policy: Optional[HuntPolicy] = None,
    snapshot: Optional[Dict[str, Any]] = None,
    allow_travel: bool = True,
) -> Dict[str, Any]:
    report: Dict[str, Any] = {"action": "none", "engaged": False, "group": None, "reason": "", "detail": ""}
    policy = policy if policy is not None else HuntPolicy.load()
    if snapshot is None:
        snapshot = executor.snapshot()
    if not isinstance(snapshot, dict) or not snapshot:
        report["reason"] = "no snapshot from the client"
        return report

    policy.sync(snapshot)

    if snapshot.get("in_fight"):
        report["action"] = "already_fighting"
        report["engaged"] = True
        report["reason"] = "already in a fight"
        return report
    if not snapshot.get("in_world"):
        report["reason"] = "client is not in the world"
        return report

    armed = False
    try:
        arm = executor.execute("farm.start", {})
        armed = bool(getattr(arm, "ok", False))
    except Exception as exc:  # noqa: BLE001
        report["detail"] = "farm.start raised %s: %s" % (type(exc).__name__, exc)

    try:
        listing = _page_read(executor, "debug.groups")
        if not getattr(listing, "ok", False):
            report["action"] = "listing_failed"
            report["reason"] = "could not list groups: %s" % (getattr(listing, "error", None) or "unknown error")
            return report
        groups = _data_of(listing).get("groups") or []
    except Exception as exc:  # noqa: BLE001
        report["action"] = "listing_failed"
        report["reason"] = "could not list groups: %s: %s" % (type(exc).__name__, exc)
        return report

    level = my_level(snapshot)
    if level <= 0:
        report["reason"] = "character level is unreadable, so no group can be priced"
        return report

    group, why = choose_group(groups, level, policy.budget)
    report["reason"] = why
    if group is not None:
        report["group"] = group_summary(group)
        report["action"] = "join"
        engaged, detail = _join(executor, group_id(group))
        report["detail"] = detail
        if engaged is None:
            return report
        report["engaged"] = engaged
        if engaged:
            policy.forced_pending = False
        else:
            report["action"] = "join_failed"
        return report

    if not allow_travel:
        report["action"] = "waiting"
        report["detail"] = "armed=%s, travelling disabled" % armed
        return report

    report["action"] = "travel"
    attempts: List[str] = []
    for direction in policy.travel_order():
        try:
            moved = executor.execute("nav.goto", {"direction": direction})
        except Exception as exc:  # noqa: BLE001
            attempts.append("%s raised %s: %s" % (direction, type(exc).__name__, exc))
            continue
        data = _data_of(moved)
        to_map = data.get("to_map")
        if not bool(getattr(moved, "ok", False)) or to_map is None:
            attempts.append(
                "nav.goto %s -> ok=%s %s"
                % (direction, bool(getattr(moved, "ok", False)), getattr(moved, "error", None) or data.get("error") or "no destination")
            )
            continue
        arrived = _map_after(executor, to_map)
        if arrived is None:
            policy.note_travel(direction, to_map)
            report["engaged"] = True
            report["detail"] = "nav.goto %s -> map %s via %s (unconfirmed: the client did not answer a snapshot)" % (
                direction,
                to_map,
                data.get("via") or "walk",
            )
            return report
        if int(arrived) == int(to_map):
            policy.note_travel(direction, arrived)
            report["engaged"] = True
            report["detail"] = "nav.goto %s -> map %s via %s" % (direction, arrived, data.get("via") or "walk")
            return report
        attempts.append("nav.goto %s asked for map %s and stayed on %s" % (direction, to_map, arrived))

    report["action"] = "travel_failed"
    report["attempts"] = attempts
    stuck = [line for line in attempts if "stayed on" in line]
    report["detail"] = stuck[0] if stuck else (attempts[-1] if attempts else "no exit answered")

    fallback = weakest_group(groups)
    if fallback is None:
        return report
    report["group"] = group_summary(fallback)
    report["action"] = "forced_join"
    report["reason"] = "nothing within budget and nowhere to go; taking the weakest group anyway"
    engaged, detail = _join(executor, group_id(fallback))
    report["detail"] = detail
    if engaged is None:
        return report
    report["engaged"] = engaged
    policy.forced_pending = bool(engaged)
    if not engaged:
        report["action"] = "join_failed"
    return report


def _map_after(executor: Any, expected: Any, polls: int = 3, pause: float = 1.0) -> Optional[int]:
    last: Optional[int] = None
    for index in range(max(1, polls)):
        if index:
            time.sleep(pause)
        try:
            snapshot = executor.snapshot()
        except Exception:  # noqa: BLE001
            return last
        if not isinstance(snapshot, dict):
            return last
        position = snapshot.get("position") or {}
        current = snapshot.get("map_id")
        if current is None:
            current = position.get("map_id")
        if current is None:
            return last
        try:
            last = int(current)
        except (TypeError, ValueError):
            return last
        try:
            if expected is not None and last == int(expected):
                return last
        except (TypeError, ValueError):
            return last
    return last


def describe(report: Dict[str, Any]) -> str:
    action = report.get("action") or "none"
    group = report.get("group") or {}
    if action == "join":
        what = "group %s (%s monsters, level %s)" % (group.get("group_id"), group.get("members"), group.get("total_level"))
    elif action == "travel":
        what = report.get("detail") or "travelling"
    elif action == "already_fighting":
        what = "already in a fight"
    else:
        what = report.get("reason") or report.get("detail") or "nothing to do"
    detail = report.get("detail") or ""
    if detail and detail not in what:
        return "%s: %s (%s)" % (action, what, detail)
    return "%s: %s" % (action, what)
