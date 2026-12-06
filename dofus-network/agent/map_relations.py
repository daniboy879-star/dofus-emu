"""Relational features for candidate map crossings (shared by train and serve).

The map-relationship head scores *crossings*, not maps. That distinction is forced
by the data, not a stylistic choice: the live transition corpus covers only 23
distinct maps (2,442 labelled `nav.goto` rows), so a model given map identity has
nothing to generalise from. A model given the *relationship* between the map it
stands on, the map it wants, and the border it is considering can be trained on
the 2,703-map routing graph and still say something useful on a map it has never
seen.

Both the dataset builder (`tools/build_map_relation_dataset.py`) and the runtime
scorer (`agent/map_attention.py`) import the functions here, so the feature order
cannot drift between training and serving. `FEATURE_ORDER_HASH` pins it; the
runtime refuses an artifact whose hash disagrees.

Two supervision sources, and they are not interchangeable:

* **graph** -- synthesised from `data/maps/_index.json`. Exact and dense: for any
  (here, target) pair the shortest-path first hop is known. Unlimited samples.
* **live** -- `data/transitions_v2` rows. Real, sparse, and *bandit*: only the
  border the loop actually asked carries a `moved` label. The counterfactual
  borders are unobserved, so a live-trained head learns the logging policy's
  support. See `docs/KNOWN_GAPS.md` for the survivorship caveat.

One measured trap, recorded here because it decides how the head may be
evaluated. On the live corpus `dest_indexed` separates the chosen border's
outcome almost perfectly: 89.3% moved when the destination is in the routing
index, 10.5% when it is not. That is *not* a relation the head should learn.
1,375 of the 1,447 unindexed rows come from exactly two borders
(`147063810 -> 147063298` and `147064834 -> 147064322`), and the other unindexed
destinations move 83-100% of the time. Both broken borders are index-consistent
-- the graph calls them perfect crossings. So the correlation is an artefact of
two specific borders, and a head trained on it would learn "unindexed means
broken" and be wrong everywhere else.

Two consequences, both enforced by the builder and the gate:

1. The live head is scored **leave-map-out**, never on a random row split. With
   23 distinct maps and two of them holding 55% of the rows, a random split lets
   the proxy hide.
2. Outcome memory (`border_stats`) carries the signal that actually generalises:
   a border that has already failed this run. Measured on the corpus, the run's
   own miss streak moves the outcome from 88.3% to 1.8%.

"""

from __future__ import annotations

import hashlib
from collections import deque
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np

from agent.features import known_map, map_graph, map_walk

# Depth bound for the target-centred BFS. Deep enough for any route the loop
# actually walks (measured corpus routes are short), shallow enough that a
# disconnected component costs a bounded amount of work per sample.
MAX_DEPTH = 24

# Directions in the order the client reports them, so the one-hot block has a
# stable meaning. An exit naming anything else gets all four zeros.
DIRECTIONS = ("top", "bottom", "left", "right")

# Per-candidate features. Order is the contract; append only.
FEATURE_NAMES: Tuple[str, ...] = (
    # -- which border this is (4) --
    "dir_top",
    "dir_bottom",
    "dir_left",
    "dir_right",
    # -- what the routing index says about it (5) --
    "dest_indexed",
    "dest_has_edges",
    "index_agrees",
    "dest_walk_known",
    "dest_known_map",
    # -- relation to the target (6) --
    "dist_here",
    "dist_dest",
    "delta",
    "reduces",
    "is_route_first_hop",
    "target_reachable",
    # -- what this run already knows about the border (6) --
    "asked_norm",
    "dest_fresh",
    "dest_is_here",
    "border_moves_norm",
    "border_fails_norm",
    "border_fail_rate",
)

# Scene-level features, broadcast to every candidate by the model.
CONTEXT_NAMES: Tuple[str, ...] = (
    "ctx_target_known",
    "ctx_target_indexed",
    "ctx_here_indexed",
    "ctx_exit_count",
    "ctx_dist_here",
    "ctx_obs_age_norm",
    "ctx_obs_carried",
    "ctx_any_reduces",
)

FEATURE_DIM = len(FEATURE_NAMES)
CONTEXT_DIM = len(CONTEXT_NAMES)

# Pin the order. A retrained artifact that disagrees is refused at load time
# rather than silently scoring a permuted vector.
FEATURE_ORDER_HASH = hashlib.sha256(
    ("%s|%s" % ("|".join(FEATURE_NAMES), "|".join(CONTEXT_NAMES))).encode("utf-8")
).hexdigest()[:16]

_DIST_SCALE = 12.0
_ASK_SCALE = 8.0
_AGE_SCALE = 2000.0


def _int(value: Any) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


# -- graph distances -------------------------------------------------------

def distances_from(target: Any, max_depth: int = MAX_DEPTH) -> Dict[int, int]:
    """Hop count from every reachable map to `target` (one BFS, target-centred).

    One traversal answers every candidate at once, which is why this exists
    instead of calling `route_distance` per candidate: a four-exit scene costs one
    BFS rather than five.

    Bulk callers should use :func:`all_distances` instead -- one BFS per sample
    over a 2,703-map graph is what made the first dataset build get killed.
    """
    goal = _int(target)
    if goal is None:
        return {}
    ids, edges = map_graph()
    if goal not in ids:
        return {}
    dist: Dict[int, int] = {goal: 0}
    queue = deque([goal])
    while queue:
        node = queue.popleft()
        depth = dist[node]
        if depth >= max_depth:
            continue
        for dest in (edges.get(node) or {}).values():
            if dest not in dist:
                dist[dest] = depth + 1
                queue.append(dest)
    return dist


_ALL_DIST: Optional[Tuple[List[int], Any]] = None
_UNREACHABLE = np.int16(-1)


def all_distances(max_depth: int = MAX_DEPTH) -> Tuple[List[int], Any]:
    """`(ids, matrix)` where `matrix[i][j]` is hops from `ids[i]` to `ids[j]`.

    Built once per process by a BFS from every node, then reused. Unreachable
    pairs are `-1`. Memory is `len(ids)**2` int16 -- about 15 MB for the current
    2,703-map index -- which is why this is a bulk-only helper and the runtime
    keeps using :func:`distances_from`.
    """
    global _ALL_DIST
    if _ALL_DIST is None:
        ids, edges = map_graph()
        order = sorted(ids)
        index = {m: i for i, m in enumerate(order)}
        n = len(order)
        matrix = np.full((n, n), _UNREACHABLE, dtype=np.int16)
        for i, start in enumerate(order):
            matrix[i, i] = 0
            queue = deque([start])
            seen = {start}
            depth = 0
            while queue and depth < max_depth:
                depth += 1
                for _ in range(len(queue)):
                    node = queue.popleft()
                    for dest in (edges.get(node) or {}).values():
                        if dest in seen:
                            continue
                        seen.add(dest)
                        j = index.get(dest)
                        if j is not None:
                            matrix[i, j] = depth
                        queue.append(dest)
        _ALL_DIST = (order, matrix)
    return _ALL_DIST


def distances_from_matrix(target: Any) -> Dict[int, int]:
    """`distances_from` backed by the cached matrix (bulk callers)."""
    goal = _int(target)
    if goal is None:
        return {}
    order, matrix = all_distances()
    try:
        row = matrix[order.index(goal)]
    except ValueError:
        return {}
    return {order[j]: int(d) for j, d in enumerate(row) if int(d) >= 0}


def route_hop(here: Any, target: Any,
              dist: Optional[Dict[int, int]] = None) -> Optional[Tuple[int, str]]:
    """(destination, direction) of the first hop on a shortest indexed route."""
    start, goal = _int(here), _int(target)
    if start is None or goal is None or start == goal:
        return None
    if dist is None:
        dist = distances_from(goal)
    if start not in dist:
        return None
    _ids, edges = map_graph()
    best: Optional[Tuple[int, str]] = None
    for direction, dest in (edges.get(start) or {}).items():
        if dist.get(dest) == dist[start] - 1:
            # Deterministic tie-break so a rebuilt dataset is byte-stable.
            if best is None or direction < best[1]:
                best = (dest, direction)
    return best


# -- feature construction --------------------------------------------------

def _normalise_exits(exits: Optional[Iterable[Any]]) -> List[Dict[str, Any]]:
    """Coerce whatever the caller has into `{direction, map_id, blocked}` rows."""
    rows: List[Dict[str, Any]] = []
    for row in exits or ():
        if not isinstance(row, dict):
            continue
        dest = _int(row.get("map_id", row.get("map")))
        if dest is None or dest <= 0:
            continue
        direction = row.get("direction") or row.get("dir") or ""
        rows.append({
            "direction": str(direction),
            "map_id": dest,
            "blocked": bool(row.get("blocked")),
        })
    return rows


def build(
    here: Any,
    target: Any,
    exits: Optional[Iterable[Any]],
    *,
    obs_age_ms: Optional[float] = None,
    obs_source: Optional[str] = None,
    asked: Optional[Dict[int, int]] = None,
    visited: Optional[Iterable[int]] = None,
    border_stats: Optional[Dict[Tuple[int, int], Tuple[int, int]]] = None,
    dist: Optional[Dict[int, int]] = None,
) -> Tuple[List[List[float]], List[float], List[Dict[str, Any]]]:
    """Relational features for every candidate crossing.

    Returns `(rows, context, candidates)`: one feature row per exit, the
    scene-level context vector, and the candidate dicts in the same order so a
    caller can map a score back to a direction without re-deriving the order.

    `target=None` is the explore case -- no destination is nameable, so the
    distance block reads as "unknown" rather than "zero away", and the head is
    left to the index/freshness signals.

    `border_stats` maps `(here, dest)` to `(moves, fails)` observed this run. It
    is the single most valuable input the live corpus offers: the two borders
    that account for most live travel failures are both *index-consistent*, so
    the graph head scores them as perfect and only outcome memory knows better.

    `dist` lets a bulk caller hand in a precomputed target-centred distance map
    (see :func:`distances_from_matrix`) instead of paying for a BFS per call.
    """
    start = _int(here)
    goal = _int(target)
    candidates = _normalise_exits(exits)
    ids, edges = map_graph()

    if dist is None:
        dist = distances_from(goal) if goal is not None else {}
    here_dist = dist.get(start) if start is not None else None
    hop = route_hop(start, goal, dist=dist) if goal is not None else None
    hop_dest = hop[0] if hop else None

    asked_counts = {int(k): int(v) for k, v in (asked or {}).items()}
    seen = {int(m) for m in (visited or ())}
    stats = border_stats or {}

    here_edges = edges.get(start) or {} if start is not None else {}
    rows: List[List[float]] = []
    any_reduces = 0.0

    for cand in candidates:
        dest = cand["map_id"]
        direction = cand["direction"]
        dest_edges = edges.get(dest) or {}

        dest_dist = dist.get(dest)
        delta = 0.0
        reduces = 0.0
        if here_dist is not None and dest_dist is not None:
            delta = float(here_dist - dest_dist)
            reduces = 1.0 if dest_dist < here_dist else 0.0
        any_reduces = max(any_reduces, reduces)

        moves, fails = 0, 0
        if start is not None:
            moves, fails = stats.get((start, dest), (0, 0))
        # Laplace-smoothed so a single observation is not read as certainty.
        fail_rate = float(fails + 1) / float(moves + fails + 2)

        row: List[float] = []
        # direction one-hot
        for name in DIRECTIONS:
            row.append(1.0 if direction == name else 0.0)
        # index knowledge
        row.append(1.0 if dest in ids else 0.0)
        row.append(1.0 if dest_edges else 0.0)
        row.append(1.0 if here_edges.get(direction) == dest else 0.0)
        row.append(1.0 if map_walk(dest) else 0.0)
        row.append(1.0 if known_map(dest) else 0.0)
        # relation to target; -1.0 marks "unknown" so it is not read as "adjacent"
        row.append(_scaled(here_dist))
        row.append(_scaled(dest_dist))
        row.append(max(-1.0, min(1.0, delta / _DIST_SCALE)))
        row.append(reduces)
        row.append(1.0 if hop_dest is not None and dest == hop_dest else 0.0)
        row.append(1.0 if here_dist is not None else 0.0)
        # run-local knowledge
        row.append(min(1.0, asked_counts.get(dest, 0) / _ASK_SCALE))
        row.append(0.0 if dest in seen else 1.0)
        row.append(1.0 if start is not None and dest == start else 0.0)
        row.append(min(1.0, moves / _ASK_SCALE))
        row.append(min(1.0, fails / _ASK_SCALE))
        row.append(fail_rate)

        rows.append(row)

    age = 0.0
    if obs_age_ms is not None:
        try:
            age = min(1.0, max(0.0, float(obs_age_ms) / _AGE_SCALE))
        except (TypeError, ValueError):
            age = 0.0

    context: List[float] = [
        1.0 if goal is not None else 0.0,
        1.0 if goal is not None and goal in ids else 0.0,
        1.0 if start is not None and start in ids else 0.0,
        min(1.0, len(candidates) / 4.0),
        _scaled(here_dist),
        age,
        1.0 if str(obs_source or "") == "carried" else 0.0,
        any_reduces,
    ]
    return rows, context, candidates


def _scaled(distance: Optional[int]) -> float:
    """Hop count in [0, 1], or -1.0 when the index cannot answer."""
    if distance is None:
        return -1.0
    return min(1.0, float(distance) / _DIST_SCALE)


def feature_row_for(
    here: Any,
    target: Any,
    exit_row: Any,
    **kwargs: Any,
) -> Optional[List[float]]:
    """Convenience for a single border; None when the row is unusable."""
    rows, _context, _cands = build(here, target, [exit_row], **kwargs)
    return rows[0] if rows else None


def describe() -> Dict[str, Any]:
    """The feature contract, for manifests and the gate."""
    return {
        "feature_names": list(FEATURE_NAMES),
        "context_names": list(CONTEXT_NAMES),
        "feature_dim": FEATURE_DIM,
        "context_dim": CONTEXT_DIM,
        "feature_order_hash": FEATURE_ORDER_HASH,
        "directions": list(DIRECTIONS),
        "max_depth": MAX_DEPTH,
    }
