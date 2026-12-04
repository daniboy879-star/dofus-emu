"""The one featuriser. Training and serving must not be able to disagree.

There were two copies of this before — one in `ai/train_planner_student.py`, one
implied by `agent/planner_nn.py` — and they drifted: the corpus was built with 26
numbers, the runtime fed 26 numbers, and the action head still had five outputs while
the registry had eighteen. Every one of those mismatches is silent at training time
and fatal at serving time.

So: one module, one length, one tool order. The tool list is read from
`data/capabilities.json` rather than written down here, because a second copy of the
action space is the same bug waiting for a later date.

Why these features: they are exactly what a policy may legitimately see at decision
time — the objective, the tracker, the state, and the recent history of its own
attempts. Nothing hidden (no quest table lookahead, no ground truth about whether the
action will work). A feature the agent could not have known in the game is a leak,
and a leak makes a validation score meaningless.
"""

from __future__ import annotations

import json
import logging
import os
import re
import unicodedata
from collections import deque
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from agent.jsonio import loads as fast_loads

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parent.parent
REGISTRY = REPO_ROOT / "data" / "capabilities.json"

QUEST_LEVEL_SCALE = float(os.environ.get("DOFUS_SCALE_QUEST_LEVEL", "200.0"))
STEP_INDEX_SCALE = float(os.environ.get("DOFUS_SCALE_STEP_INDEX", "8.0"))
INVENTORY_SCALE = float(os.environ.get("DOFUS_SCALE_INVENTORY", "20.0"))
TRAVEL_HOPS_SCALE = float(os.environ.get("DOFUS_SCALE_TRAVEL_HOPS", "3.0"))
LEVEL_SCALE = float(os.environ.get("DOFUS_SCALE_LEVEL", "200.0"))
OBJECTIVES_SCALE = float(os.environ.get("DOFUS_SCALE_OBJECTIVES", "50.0"))
QUESTS_COMPLETED_SCALE = float(os.environ.get("DOFUS_SCALE_QUESTS_COMPLETED", "20.0"))
QUESTS_ACTIVE_SCALE = float(os.environ.get("DOFUS_SCALE_QUESTS_ACTIVE", "5.0"))
STREAK_SCALE = float(os.environ.get("DOFUS_SCALE_STREAK", "5.0"))


def _load_objective_types() -> List[int]:
    default = [0, 1, 2, 3, 4, 5, 6, 9, 10, 12, 14, 16, 17]
    try:
        if REGISTRY.exists():
            data = fast_loads(REGISTRY.read_bytes())
            if isinstance(data, dict) and "objective_types" in data:
                types = [int(t) for t in data["objective_types"] if isinstance(t, (int, float))]
                if types:
                    return sorted(set(types))
    except Exception as exc:
        logger.debug("ignored %s", exc, exc_info=True)
    return default


OBJECTIVE_TYPES = _load_objective_types()

# Objective type -> what it needs (decoded from objective text). See module doc.
TALK_TYPES = {1, 9}
MAP_TYPES = {4}
AREA_TYPES = {5}  # no nameable destination; handled by structure (see planner)
KILL_TYPES = {0, 6, 14, 16, 45}   # 45 = QuestObjectiveWinMonsterInDungeon
DELIVER_TYPES = {2, 3, 12}
CRAFT_TYPES = {17}
FIGHT_TYPES = {6, 45}             # fight-in-place objectives
OPEN_KILL_TYPES = KILL_TYPES - FIGHT_TYPES

# Client objective-parameter table (desktop/client/www/build/script.js), mirrored so
# parameter meaning stays aligned with the bundle; agent/regression.py guards drift.
OBJECTIVE_PARAMETERS: Dict[str, Tuple[Tuple[str, str], ...]] = {
    "QuestObjectiveBringItemToNpc": (("table", "Npcs"), ("table", "Items")),
    "QuestObjectiveBringSoulToNpc": (("table", "Npcs"), ("table", "Monsters")),
    "QuestObjectiveCraftXItem": (("table", "Items"),),
    "QuestObjectiveDiscoverMap": (("getText", "GetText"),),
    "QuestObjectiveDiscoverSubArea": (("table", "SubAreas"),),
    "QuestObjectiveDuelSpecificPlayer": (("getText", "GetText"),),
    "QuestObjectiveFightMonster": (("table", "Monsters"),),
    "QuestObjectiveFightMonstersOnMap": (("table", "Monsters"),),
    "QuestObjectiveFreeForm": (("getText", "GetText"),),
    "QuestObjectiveGoToNpc": (("table", "Npcs"),),
    "QuestObjectiveMultiFightMonster": (("table", "Monsters"),),
    "QuestObjectiveValidChallenge": (("table", "Monsters"),),
    "QuestObjectiveWinMonsterInDungeon": (("table", "Monsters"),),
    "QuestObjectiveWinMonsterInDungeonValidChallenge": (("table", "Monsters"), ("table", "Challenge")),
    "QuestObjectiveWinMonsterInDungeonXTimes": (("table", "Monsters"),),
    "QuestObjectiveWinPvpAgainstBreed": (("table", "Breeds"),),
    "QuestObjective": (("getText", "GetText"),),
}

MONSTER_PARAMETER_TYPES = frozenset(
    name for name, params in OBJECTIVE_PARAMETERS.items()
    if any(pid == "Monsters" for _, pid in params))


def declares_monster_target(obj: Dict[str, Any]) -> Optional[bool]:
    """Whether the client says this objective's parameter is a creature. None => unknown."""
    name = obj.get("type") if isinstance(obj, dict) else None
    if isinstance(name, str) and name in OBJECTIVE_PARAMETERS:
        return name in MONSTER_PARAMETER_TYPES
    return None


ERROR_SLOTS = ["none", "structural", "transport", "action", "other"]


def tool_registry() -> List[str]:
    """Legal tools in registry order (label encoding)."""
    with REGISTRY.open("r", encoding="utf-8") as fh:
        payload = json.load(fh)
    tools = [c["id"] for c in payload.get("capabilities") or [] if c.get("id")]
    if not tools:
        raise RuntimeError("capability registry is empty: %s" % REGISTRY)
    return tools


TOOLS: List[str] = tool_registry()
TOOL_INDEX: Dict[str, int] = {name: i for i, name in enumerate(TOOLS)}

# Shipped 49K tool policy order (frozen feature scale); unlearned tools map to neutral.
LEARNED_TOOLS: List[str] = [
    "knowledge.search", "nav.goto", "nav.follow", "quest.list", "quest.advance",
    "farm.start", "farm.stop", "fight.join", "fight.pass", "inv.list", "inv.sell",
    "hdv.scan", "hdv.list", "chat.say", "state.snapshot", "safe.stop",
    "knowledge.remember", "knowledge.forget", "fight.state", "fight.plan",
    "fight.estimate",
]
LEARNED_TOOL_INDEX: Dict[str, int] = {name: i for i, name in enumerate(LEARNED_TOOLS)}


def _params(obj: Dict[str, Any]) -> Dict[str, Any]:
    raw = obj.get("params")
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            return json.loads(raw.replace("'", '"'))
        except ValueError:
            return {}
    return {}


def objective_type(obj: Dict[str, Any]) -> int:
    """`type_id` as int, preserving falsy type 0 (never use `or -1`)."""
    t = obj.get("type_id")
    if t is None:
        return -1
    try:
        return int(t)
    except (TypeError, ValueError):
        return -1


_MAP_INDEX: Optional[Tuple[Dict[int, int], Dict[int, int]]] = None


def map_index() -> Tuple[Dict[int, int], Dict[int, int]]:
    """map id -> (subarea id, area id), built once from the knowledge base."""
    global _MAP_INDEX
    if _MAP_INDEX is None:
        sub_of: Dict[int, int] = {}
        area_of: Dict[int, int] = {}
        path = REPO_ROOT / "data" / "cache" / "subareas_full.json"
        if path.exists():
            for sub in fast_loads(path.read_bytes()):
                try:
                    sid = int(sub["id"])
                except (KeyError, TypeError, ValueError):
                    continue
                for m in sub.get("mapIds") or []:
                    try:
                        mid = int(m)
                    except (TypeError, ValueError):
                        continue
                    sub_of[mid] = sid
                    area_of[mid] = sub.get("areaId")
        _MAP_INDEX = (sub_of, area_of)
    return _MAP_INDEX


def travel_hops(here: Optional[int], there: Optional[int]) -> int:
    """Coarse monotone distance: same 0, subarea 1, area 2, else 3."""
    if here is None or there is None:
        return 1
    try:
        here, there = int(here), int(there)
    except (TypeError, ValueError):
        return 1
    if here == there:
        return 0
    sub_of, area_of = map_index()
    a, b = sub_of.get(here), sub_of.get(there)
    if a is not None and a == b:
        return 1
    aa, ab = area_of.get(here), area_of.get(there)
    if aa is not None and aa == ab:
        return 2
    return 3


def required_map(obj: Dict[str, Any]) -> Optional[int]:
    """Map the objective must be done on, or None. `map_id: 0` means no map."""
    m = obj.get("map_id")
    try:
        m = int(m) if m is not None else None
    except (TypeError, ValueError):
        return None
    return m if m else None


# -- map index ---------------------------------------------------------------

_NEIGHBOUR_FIELDS = (
    ("top", "topNeighbourId"),
    ("bottom", "bottomNeighbourId"),
    ("left", "leftNeighbourId"),
    ("right", "rightNeighbourId"),
)

_MAP_GRAPH: Optional[tuple] = None


def _load_map_index_entries() -> list:
    """Raw `(key, entry)` rows from `data/maps/_index.json` (one read)."""
    path = REPO_ROOT / "data" / "maps" / "_index.json"
    if not path.exists():
        return []
    try:
        with path.open("r", encoding="utf-8") as fh:
            raw = json.load(fh)
    except (OSError, ValueError):
        return []
    if isinstance(raw, dict):
        return list(raw.items())
    if isinstance(raw, list):
        return [(e.get("id"), e) for e in raw if isinstance(e, dict)]
    return []


def map_graph() -> tuple[set, Dict[int, Dict[str, int]]]:
    """(ids, id -> {direction: neighbour}) from `data/maps/_index.json`."""
    global _MAP_GRAPH
    if _MAP_GRAPH is None:
        ids: set = set()
        edges: Dict[int, Dict[str, int]] = {}
        for key, entry in _load_map_index_entries():
            try:
                mid = int(key)
            except (TypeError, ValueError):
                continue
            ids.add(mid)
            neighbours = entry.get("neighbours") if isinstance(entry, dict) else None
            if not isinstance(neighbours, dict):
                continue
            row: Dict[str, int] = {}
            for direction, field in _NEIGHBOUR_FIELDS:
                try:
                    dest = int(neighbours.get(field))
                except (TypeError, ValueError):
                    continue
                if dest > 0 and dest != mid:
                    row[direction] = dest
            if row:
                edges[mid] = row
        _MAP_GRAPH = (ids, edges)
    return _MAP_GRAPH


MAP_WIDTH = 14
_MAP_WALK: Optional[Dict[int, str]] = None


def _map_walk_table() -> Dict[int, str]:
    """`map id -> walkability bitstring`, same source/snapshot as `map_graph`."""
    global _MAP_WALK
    if _MAP_WALK is None:
        table: Dict[int, str] = {}
        for key, entry in _load_map_index_entries():
            if not isinstance(entry, dict):
                continue
            walk = entry.get("walk")
            if not isinstance(walk, str) or not walk:
                continue
            try:
                table[int(key)] = walk
            except (TypeError, ValueError):
                continue
        _MAP_WALK = table
    return _MAP_WALK


def map_walk(map_id: Any) -> Optional[str]:
    """Cached walkability bits for a map, or None when cache has no geometry."""
    try:
        return _map_walk_table().get(int(map_id))
    except (TypeError, ValueError):
        return None


def walkable_border_cells(walk: Optional[str], direction: str, width: int = MAP_WIDTH) -> List[int]:
    """Walkable cells on `direction` edge (empty => no crossable cell there)."""
    if not isinstance(walk, str) or not walk:
        return []
    total = len(walk)
    checks = {
        "left": lambda i: i % width == 0,
        "right": lambda i: i % width == width - 1,
        "top": lambda i: i <= 2 * width,
        "bottom": lambda i: i >= total - 2 * width,
    }
    on_edge = checks.get(direction)
    if on_edge is None:
        return []
    return [i for i in range(total) if on_edge(i) and walk[i] == "1"]


def known_map(map_id: Any) -> bool:
    """Whether `data/maps/_index.json` knows this map (route plannable)."""
    try:
        return int(map_id) in map_graph()[0]
    except (TypeError, ValueError):
        return False


@lru_cache(maxsize=8192)
def _cached_route(here: int, target: int) -> Optional[Tuple[int, str, int]]:
    ids, edges = map_graph()
    if here not in ids or target not in ids:
        return None
    here_edges = edges.get(here)
    if here_edges:
        for direction, dest in here_edges.items():
            if dest == target:
                return dest, direction, 1
    seen = {here: (0, None)}
    queue = deque([here])
    while queue:
        node = queue.popleft()
        hops, origin = seen[node]
        for direction, dest in (edges.get(node) or {}).items():
            if dest in seen:
                continue
            hop = (dest, direction) if node == here else origin
            step = (hops + 1, hop)
            seen[dest] = step
            if dest == target:
                return hop[0], hop[1], hops + 1
            queue.append(dest)
        if len(seen) > 20000:
            break
    return None


def _coerce_int(v: Any) -> Optional[int]:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def route_first_hop(here: Any, target: Any) -> Optional[Tuple[int, str, int]]:
    """First crossing of shortest indexed route: (map id, direction, crossings), or None."""
    h, t = _coerce_int(here), _coerce_int(target)
    if h is None or t is None or h == t:
        return None
    return _cached_route(h, t)


def route_distance(here: Any, target: Any) -> Optional[int]:
    """Crossings along shortest indexed route; 0 on target, None unknown."""
    h, t = _coerce_int(here), _coerce_int(target)
    if h is None or t is None:
        return None
    if h == t:
        return 0
    route = route_first_hop(here, target)
    return None if route is None else route[2]


# -- objective details -------------------------------------------------------

_DIRECTIONS = (
    ("right", r"\b(?:droite?|right|derecha|rechts)\b"),
    ("left", r"\b(?:gauche|left|izquierda|links)\b"),
    ("top", r"\b(?:haut|top|up|arriba|oben)\b"),
    ("bottom", r"\b(?:bas|bottom|down|abajo|unten)\b"),
)
_EDGE_WORDS = r"(?:rebord|bord|borde|orilla|edge|border|rand|seite)"
_CELL_RE = re.compile(r"\b(?:cell(?:ule)?|case|casilla)\s*(?:n[°o.\s]*)?(\d{1,4})\b", re.IGNORECASE)


def _fold(text: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKD", text.lower()) if not unicodedata.combining(ch))


def objective_text(obj: Dict[str, Any]) -> str:
    text = obj.get("text")
    return text if isinstance(text, str) else ""


def direction_hint(obj: Dict[str, Any]) -> Optional[str]:
    """Screen-edge direction named by objective text, if any."""
    text = _fold(objective_text(obj))
    if not text:
        return None
    for direction, pattern in _DIRECTIONS:
        if re.search(_EDGE_WORDS + r"\s+(?:de\s+|du\s+|la\s+|le\s+|the\s+)?" + pattern, text):
            return direction
        if re.search(pattern + r"\s+(?:de\s+l['\u2019]|of\s+the\s+)?" + _EDGE_WORDS, text):
            return direction
    hits = [d for d, pat in _DIRECTIONS if re.search(pat, text)]
    return hits[0] if len(hits) == 1 else None


def _err_slot(note: Optional[str]) -> str:
    if not note:
        return "none"
    try:
        from agent.controller import error_class
        cls = error_class(note)
    except Exception:  # noqa: BLE001
        cls = "other"
    return cls if cls in ERROR_SLOTS else "other"


def objective_features(obj: Dict[str, Any], quest_level: int, step_index: int,
                       state: Dict[str, Any], ctx: Optional[Dict[str, Any]] = None) -> List[float]:
    """FEATURE_COUNT numbers, in FEATURE_NAMES order."""
    ctx = ctx or {}
    p = _params(obj)
    t = objective_type(obj)
    vec: List[float] = [1.0 if t == known else 0.0 for known in OBJECTIVE_TYPES]
    vec.append(1.0 if t not in OBJECTIVE_TYPES else 0.0)
    vec.extend([
        1.0 if p.get("parameter0") is not None else 0.0,
        1.0 if p.get("parameter1") is not None else 0.0,
        min(1.0, len(p) / 3.0),
        1.0 if obj.get("map_id") else 0.0,
        1.0 if obj.get("coords") else 0.0,
        min(1.0, quest_level / QUEST_LEVEL_SCALE),
        min(1.0, step_index / STEP_INDEX_SCALE),
    ])

    inv = state.get("inventory") or {}
    needed = p.get("parameter1") if t == 3 else p.get("parameter0") if t in (2, 3, 12) else None
    has_needed = 1.0 if (needed is not None and (inv.get(needed) or inv.get(str(needed)))) else 0.0
    target_map = required_map(obj)
    on_target = 1.0 if target_map and state.get("map_id") and int(state["map_id"]) == int(target_map) else 0.0

    vec.append(min(1.0, len(inv) / INVENTORY_SCALE))
    vec.append(has_needed)
    vec.append(on_target)
    vec.append(min(1.0, travel_hops(state.get("map_id"), target_map) / TRAVEL_HOPS_SCALE))
    vec.append(1.0 if state.get("map_id") else 0.0)
    vec.append(min(1.0, (state.get("level") or 1) / LEVEL_SCALE))
    vec.append(min(1.0, (state.get("objectives_completed") or 0) / OBJECTIVES_SCALE))
    vec.append(min(1.0, (state.get("quests_completed") or 0) / QUESTS_COMPLETED_SCALE))
    vec.append(min(1.0, len(state.get("quests_active") or {}) / QUESTS_ACTIVE_SCALE))

    streak = float(ctx.get("streak") or 0)
    last_ok = ctx.get("last_ok")
    vec.append(min(1.0, streak / STREAK_SCALE))
    vec.append(1.0 if last_ok is None else (1.0 if last_ok else 0.0))
    last_tool = ctx.get("last_tool")
    vec.append((LEARNED_TOOL_INDEX.get(last_tool, 0) / 17.0) if last_tool else 0.0)
    slot = _err_slot(ctx.get("last_note"))
    vec.extend(1.0 if slot == name else 0.0 for name in ERROR_SLOTS)
    kind = ctx.get("obs_kind") or "fresh"
    vec.append(1.0 if kind == "stale" else 0.0)
    vec.append(1.0 if kind == "partial" else 0.0)
    capacity = int(state.get("inventory_capacity") or 0)
    vec.append(1.0 if capacity and len(inv) >= capacity else 0.0)
    kamas_scale = float(os.environ.get("DOFUS_KAMAS_SCALE", 10000.0))
    vec.append(min(1.0, (state.get("kamas") or 0) / kamas_scale))
    return vec


FEATURE_NAMES: List[str] = (
    ["type_%d" % t for t in OBJECTIVE_TYPES] + ["type_other"]
    + ["has_param0", "has_param1", "n_params", "obj_map", "obj_coords"]
    + ["quest_level", "step_index"]
    + ["inv_stacks", "has_needed", "on_target", "hops_to_target", "map_known", "level"]
    + ["objectives_done", "quests_done", "active_count"]
    + ["fail_streak", "last_ok", "last_tool"]
    + ["err_%s" % s for s in ERROR_SLOTS]
    + ["obs_stale", "obs_partial"]
    + ["inv_full", "kamas"]
)

FEATURE_COUNT = len(FEATURE_NAMES)


def objective_features_world(state: Dict[str, Any]) -> List[float]:
    from agent.world_context import world_feature_vector
    return world_feature_vector(state)


# --- decision-history block (opt-in; shipped 42-wide head stays 42) -------

HISTORY_STEPS = 8
HISTORY_TOKEN = len(LEARNED_TOOLS) + 1 + len(ERROR_SLOTS) + 1
HISTORY_DIM = HISTORY_STEPS * HISTORY_TOKEN
OBS_SUMMARY_NAMES = ("on_target", "hops_to_target", "obs_stale", "map_known", "has_needed")
OBS_SUMMARY_INDEX = tuple(FEATURE_NAMES.index(n) for n in OBS_SUMMARY_NAMES)
HISTORY_TOKEN_OBS = HISTORY_TOKEN + len(OBS_SUMMARY_NAMES)
LAST_FRESH_DIM = 3


def last_fresh_dims(records: Sequence[Dict[str, Any]]) -> List[float]:
    """[on_target, hops_to_target, age_fraction] of newest fresh obs in window."""
    window = list(records)[-HISTORY_STEPS:]
    for back, rec in enumerate(reversed(window)):
        summary = rec.get("summary")
        if not summary or len(summary) < 3:
            continue
        if float(summary[2]) <= 0.5:
            return [float(summary[0]), float(summary[1]), back / float(HISTORY_STEPS)]
    return [0.0, 0.0, 1.0]


HISTORY_DIM_OBS = HISTORY_STEPS * HISTORY_TOKEN_OBS
HISTORY_DIM_OBS_DERIVED = HISTORY_DIM_OBS + LAST_FRESH_DIM


def obs_summary(x: Sequence[float]) -> List[float]:
    """The observation part of one 42-wide state vector, for the history token."""
    return [float(x[i]) for i in OBS_SUMMARY_INDEX]


def history_token(tool: Optional[str], ok: Optional[bool], err_slot: str,
                  previous_tool: Optional[str] = None,
                  summary: Optional[Sequence[float]] = None) -> List[float]:
    """One past action as a fixed-width token. Unknown tool is all-zero."""
    vec = [0.0] * len(LEARNED_TOOLS)
    idx = LEARNED_TOOL_INDEX.get(tool or "")
    if idx is not None:
        vec[idx] = 1.0
    vec.append(1.0 if ok else 0.0)
    slot = err_slot if err_slot in ERROR_SLOTS else "other"
    vec.extend(1.0 if slot == name else 0.0 for name in ERROR_SLOTS)
    vec.append(1.0 if (tool and tool == previous_tool) else 0.0)
    if summary is not None:
        vec.extend(float(v) for v in list(summary)[:len(OBS_SUMMARY_NAMES)])
    return vec


def history_tokens(records: Sequence[Dict[str, Any]], obs: bool = False, derived: bool = False) -> List[float]:
    """Last HISTORY_STEPS records, oldest first, left-padded with zeros."""
    window = list(records)[-HISTORY_STEPS:]
    tokens: List[float] = []
    prev: Optional[str] = None
    for rec in window:
        tokens.extend(history_token(rec.get("tool"), rec.get("ok"), rec.get("err") or "none", prev,
                                    rec.get("summary") if obs else None))
        prev = rec.get("tool")
    span = HISTORY_STEPS * HISTORY_TOKEN_OBS if obs else HISTORY_DIM
    block = [0.0] * (span - len(tokens)) + tokens
    if derived:
        block.extend(last_fresh_dims(window))
    return block


def objective_features_history(obj: Dict[str, Any], quest_level: int, step_index: int,
                               state: Dict[str, Any], ctx: Optional[Dict[str, Any]] = None,
                               records: Optional[Sequence[Dict[str, Any]]] = None,
                               obs: bool = False, derived: bool = False) -> List[float]:
    """42 base features followed by the history block."""
    return objective_features(obj, quest_level, step_index, state, ctx) + history_tokens(records or [], obs=obs, derived=derived)


def feature_count_history(obs: bool = False, derived: bool = False) -> int:
    if derived:
        return FEATURE_COUNT + HISTORY_DIM_OBS_DERIVED
    return FEATURE_COUNT + (HISTORY_DIM_OBS if obs else HISTORY_DIM)


def self_check() -> None:
    """Fail loudly if the vector and the names ever disagree."""
    probe = objective_features({"type_id": 1, "params": "{}"}, 60, 0,
                               {"inventory": {}, "map_id": None, "level": 60}, {})
    if len(probe) != FEATURE_COUNT:
        raise RuntimeError("features are %d wide, names say %d" % (len(probe), FEATURE_COUNT))


class ObsTracker:
    """Turns observation stream into history features. Both simulator and agent use it
    so corpus/runtime cannot drift. Staleness is inferred heuristically."""

    def __init__(self) -> None:
        self.prev: Optional[Dict[str, Any]] = None
        self.prev_objectives: Optional[int] = None
        self.streak = 0
        self.last_ok: Optional[bool] = None
        self.last_tool: Optional[str] = None
        self.last_note: Optional[str] = None
        self.kind = "fresh"
        self.history: deque = deque(maxlen=HISTORY_STEPS)
        self.pending_summary: Optional[List[float]] = None

    def note_observation(self, x: Sequence[float]) -> None:
        """Capture observation summary of the vector about to be scored."""
        try:
            self.pending_summary = obs_summary(x)
        except (IndexError, TypeError, ValueError):
            self.pending_summary = None

    def observe(self, obs: Dict[str, Any]) -> str:
        kind = "fresh"
        if self.prev is not None:
            same_position = obs.get("map_id") == self.prev.get("map_id")
            same_progress = obs.get("objectives_completed") == self.prev.get("objectives_completed")
            same_active = obs.get("quests_active") == self.prev.get("quests_active")
            if same_position and same_progress and same_active:
                kind = "stale"
            elif not (obs.get("inventory") or {}) and (self.prev.get("inventory") or {}):
                kind = "partial"
        self.prev = dict(obs)
        self.kind = kind
        return kind

    def record(self, tool: str, ok: bool, note: str, obs: Dict[str, Any]) -> None:
        self.last_tool = tool
        self.last_ok = ok
        self.last_note = note
        self.streak = 0 if ok else self.streak + 1
        self.prev_objectives = obs.get("objectives_completed")
        self.history.append({"tool": tool, "ok": bool(ok), "err": _err_slot(note), "summary": self.pending_summary})

    def records(self) -> List[Dict[str, Any]]:
        """Window the history block reads, oldest first."""
        return list(self.history)

    def ctx(self) -> Dict[str, Any]:
        return {"streak": self.streak, "last_ok": self.last_ok, "last_tool": self.last_tool,
                "last_note": self.last_note, "obs_kind": self.kind}


self_check()
