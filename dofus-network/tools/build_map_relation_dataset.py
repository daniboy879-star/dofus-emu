"""Build the map-relationship training set (graph labels + live labels).

Two supervision sources, written into one `.npz` so the Kaggle kernel reads a
single artifact:

* **graph** -- synthesised from `data/maps/_index.json`. For a sampled
  `(here, target)` pair the candidates are `here`'s indexed borders and the
  label is whether that border lies on a shortest route. Exact, dense, unlimited.
* **live** -- `data/transitions_v2` `nav.goto` rows. The label is `moved` for the
  border the loop actually asked. Sparse, real, and *bandit*: the other borders
  carry no label at all, so they are masked out rather than assumed negative.

The live head's `border_stats` are rebuilt **causally** per segment: a row only
sees outcomes from earlier rows in the same segment. Using whole-corpus counts
would leak the answer into the feature and produce a head that looks excellent
and predicts nothing.

Live rows are grouped by map id so the kernel can score leave-map-out. That is
not a nicety: see the proxy trap documented in `agent/map_relations.py`.

Usage:
    python tools/build_map_relation_dataset.py --out data/map_relations
    python tools/build_map_relation_dataset.py --out data/map_relations --check
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent import map_relations as MR  # noqa: E402
from agent.features import map_graph  # noqa: E402

MAX_CANDIDATES = 4
DEFAULT_GRAPH_SAMPLES = 40000
SEED = 20261206


def _corpus_paths(split: str) -> List[Path]:
    base = ROOT / "data" / "transitions_v2"
    return [base / f"{split}.jsonl"]


def _read_rows(paths: List[Path]) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for path in paths:
        if not path.is_file():
            continue
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    continue
    return rows


# -- graph samples ---------------------------------------------------------

def build_graph_samples(count: int, rng: random.Random) -> Dict[str, np.ndarray]:
    """`(here, target)` pairs with exact shortest-route labels."""
    ids, edges = map_graph()
    nodes = sorted(ids)
    if not nodes:
        raise SystemExit("no map index; run the map sync first")

    cand = np.zeros((count, MAX_CANDIDATES, MR.FEATURE_DIM), dtype=np.float32)
    ctx = np.zeros((count, MR.CONTEXT_DIM), dtype=np.float32)
    mask = np.zeros((count, MAX_CANDIDATES), dtype=np.float32)
    label = np.zeros((count, MAX_CANDIDATES), dtype=np.float32)
    meta_here = np.zeros((count,), dtype=np.int64)
    meta_target = np.zeros((count,), dtype=np.int64)

    written = 0
    attempts = 0
    limit = count * 20
    while written < count and attempts < limit:
        attempts += 1
        here = rng.choice(nodes)
        target = rng.choice(nodes)
        if here == target:
            continue
        here_edges = edges.get(here) or {}
        if not here_edges:
            continue
        # One destination column of the cached all-pairs matrix instead of a BFS per sample.
        dist = MR.distances_from_matrix(target)
        if here not in dist:
            continue

        # Present the candidates the way a live scene does: the indexed borders,
        # sometimes with one dropped and sometimes with an extra border the
        # index does not have. A head trained only on clean index scenes would
        # never see the disagreement that makes the live exits worth checking.
        exits: List[Dict[str, Any]] = [
            {"direction": d, "map_id": dest, "blocked": False}
            for d, dest in sorted(here_edges.items())
        ]
        roll = rng.random()
        if roll < 0.25 and len(exits) > 1:
            exits.pop(rng.randrange(len(exits)))
        elif roll < 0.40:
            exits.append({"direction": rng.choice(MR.DIRECTIONS),
                          "map_id": rng.choice(nodes), "blocked": False})

        rows, context, cands = MR.build(here, target, exits, dist=dist)
        if not rows or len(rows) > MAX_CANDIDATES:
            continue

        for i, (row, c) in enumerate(zip(rows, cands)):
            cand[written, i] = row
            mask[written, i] = 1.0
            # The label is the relation, not the identity: does taking this
            # border shorten the route? Ties on equal-length routes all count.
            dest_dist = dist.get(c["map_id"])
            if dest_dist is not None and dest_dist < dist[here]:
                label[written, i] = 1.0
        # A sample with no positive candidate teaches nothing -- neither a
        # listwise target nor a usable contrast. This happens when the live-style
        # perturbation dropped every shortest-path border, or when the target is
        # unreachable from here despite being indexed.
        if label[written].sum() == 0:
            cand[written] = 0
            mask[written] = 0
            label[written] = 0
            continue

        ctx[written] = context
        meta_here[written] = here
        meta_target[written] = target
        written += 1

    return {
        "graph_cand": cand[:written],
        "graph_ctx": ctx[:written],
        "graph_mask": mask[:written],
        "graph_label": label[:written],
        "graph_here": meta_here[:written],
        "graph_target": meta_target[:written],
    }


# -- live samples ----------------------------------------------------------

def build_live_samples() -> Dict[str, np.ndarray]:
    """Corpus `nav.goto` rows, with causal per-segment border outcome memory."""
    rows = _read_rows(_corpus_paths("train") + _corpus_paths("val") + _corpus_paths("test"))
    nav = [r for r in rows
           if r.get("tool") == "nav.goto" and (r.get("context") or {}).get("exits")]
    # Segment order is the causal order; sort inside a segment by time so the
    # outcome memory only ever looks backwards.
    nav.sort(key=lambda r: (str(r.get("segment")), float(r.get("at") or 0.0)))

    n = len(nav)
    cand = np.zeros((n, MAX_CANDIDATES, MR.FEATURE_DIM), dtype=np.float32)
    ctx = np.zeros((n, MR.CONTEXT_DIM), dtype=np.float32)
    mask = np.zeros((n, MAX_CANDIDATES), dtype=np.float32)
    chosen = np.full((n,), -1, dtype=np.int64)
    moved = np.zeros((n,), dtype=np.float32)
    here_arr = np.zeros((n,), dtype=np.int64)
    dest_arr = np.zeros((n,), dtype=np.int64)
    seg_arr = np.zeros((n,), dtype=np.int64)

    stats: Dict[Tuple[int, int], Tuple[int, int]] = {}
    asked: Dict[int, int] = defaultdict(int)
    visited: set = set()
    current_segment: Optional[str] = None
    segment_ids: Dict[str, int] = {}
    written = 0

    for row in nav:
        segment = str(row.get("segment"))
        if segment != current_segment:
            # Memory is per run. Carrying it across segments would tell the head
            # about borders it could not have observed yet.
            stats = {}
            asked = defaultdict(int)
            visited = set()
            current_segment = segment

        context = row.get("context") or {}
        here = context.get("map")
        exits = context.get("exits") or []
        direction = (row.get("args") or {}).get("direction")

        frows, fctx, cands = MR.build(
            here, None, exits,
            obs_age_ms=row.get("obs_age_ms"),
            obs_source=row.get("obs_source"),
            asked=dict(asked),
            visited=visited,
            border_stats=dict(stats),
        )
        if not frows or len(frows) > MAX_CANDIDATES:
            continue

        pick = next((i for i, c in enumerate(cands) if c["direction"] == direction), None)
        if pick is None:
            # The loop asked for a border the snapshot does not list. That is a
            # real and frequent case (527 of 2,442 rows) but it has no candidate
            # slot to score, so it cannot train the re-ranker.
            continue

        for i, frow in enumerate(frows):
            cand[written, i] = frow
            mask[written, i] = 1.0
        ctx[written] = fctx
        chosen[written] = pick
        moved[written] = 1.0 if row.get("moved") else 0.0
        here_arr[written] = int(here or 0)
        dest_arr[written] = int(cands[pick]["map_id"])
        seg_arr[written] = segment_ids.setdefault(segment, len(segment_ids))
        written += 1

        # Update memory *after* scoring, so a row never sees its own outcome.
        key = (int(here or 0), int(cands[pick]["map_id"]))
        moves, fails = stats.get(key, (0, 0))
        stats[key] = (moves + 1, fails) if row.get("moved") else (moves, fails + 1)
        asked[int(cands[pick]["map_id"])] += 1
        if row.get("moved"):
            visited.add(int(cands[pick]["map_id"]))

    return {
        "live_cand": cand[:written],
        "live_ctx": ctx[:written],
        "live_mask": mask[:written],
        "live_chosen": chosen[:written],
        "live_moved": moved[:written],
        "live_here": here_arr[:written],
        "live_dest": dest_arr[:written],
        # Segment codes, so a stream replay can reset the test-time-training head
        # exactly where a real run would. Row order is already causal within a
        # segment (the builder sorts by segment then time).
        "live_segment": seg_arr[:written],
    }


# -- driver ----------------------------------------------------------------

def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default=str(ROOT / "data" / "map_relations"))
    ap.add_argument("--graph-samples", type=int, default=DEFAULT_GRAPH_SAMPLES)
    ap.add_argument("--seed", type=int, default=SEED)
    ap.add_argument("--check", action="store_true",
                    help="report what would be built without writing")
    args = ap.parse_args(argv)

    rng = random.Random(args.seed)
    graph = build_graph_samples(args.graph_samples, rng)
    live = build_live_samples()

    ids, edges = map_graph()
    live_maps = sorted({int(m) for m in live["live_here"] if int(m) != 0})
    graph_labels = graph["graph_label"]
    graph_mask = graph["graph_mask"]

    manifest = {
        "schema": "map-relations/1",
        "feature_order_hash": MR.FEATURE_ORDER_HASH,
        "features": MR.describe(),
        "max_candidates": MAX_CANDIDATES,
        "seed": args.seed,
        "graph": {
            "samples": int(graph["graph_cand"].shape[0]),
            "maps_indexed": len(ids),
            "maps_with_edges": len(edges),
            "candidates": int(graph_mask.sum()),
            "positive_candidates": int((graph_labels * graph_mask).sum()),
            "samples_with_a_label": int(((graph_labels * graph_mask).sum(axis=1) > 0).sum()),
        },
        "live": {
            "samples": int(live["live_cand"].shape[0]),
            "distinct_maps": len(live_maps),
            "moved": int(live["live_moved"].sum()),
            "moved_rate": float(live["live_moved"].mean()) if live["live_moved"].size else 0.0,
            "distinct_borders": int(len({(int(a), int(b))
                                         for a, b in zip(live["live_here"], live["live_dest"])})),
        },
        "caveats": [
            "live labels are bandit feedback: only the asked border is labelled",
            "live border_stats are causal per segment, never whole-corpus",
            "score the live head leave-map-out; a random split hides the "
            "dest_indexed proxy (see agent/map_relations.py)",
        ],
    }

    print(json.dumps(manifest, indent=2))
    if args.check:
        return 0

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    npz = out / "map_relations.npz"
    np.savez_compressed(npz, **graph, **live)
    manifest["artifact"] = {"path": npz.name, "sha256": _sha256(npz),
                            "bytes": npz.stat().st_size}
    (out / "manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print("wrote", npz, npz.stat().st_size, "bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
