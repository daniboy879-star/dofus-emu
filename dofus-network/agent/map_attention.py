"""Runtime loader and scorer for the map-relationship crossing head.

The head answers one question: *given the borders this map actually offers, which
one should be asked?* It is a re-ranker and nothing else. Every candidate it
scores came from the caller, and every candidate it returns is one of those
inputs in a new order -- the same rule the ONNX tool-policy head follows. A
learned scorer that could name a border the client did not report would walk the
character into a wall the deterministic planner was built to avoid.

Two scores come back per candidate:

* ``graph`` -- how well the border shortens the route to the target. Dense,
  exactly labelled, and **not** a claim about the model (see the note in
  `kaggle/map_attention/train.py`).
* ``live`` -- ``P(moved)`` for the border, from the run's own outcome memory.
  This is the head that earns its place; measured leave-map-out AUC 0.817
  against 0.693 for outcome memory alone.

Without a loadable artifact the module returns ``None`` and the caller keeps its
deterministic ordering. That is the normal path for a fresh checkout, so the
absence of a model must never be an error.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from agent import map_relations as MR

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MODEL = Path(os.environ.get("DOFUS_MAP_ATTENTION_MODEL")
                     or (REPO_ROOT / "models" / "map_attention.onnx"))
SIDECAR = DEFAULT_MODEL.with_suffix(".json")

MAX_CANDIDATES = 4


class MapAttention:
    """A loaded crossing scorer. Immutable after construction."""

    def __init__(self, session: Any, meta: Dict[str, Any], path: Path) -> None:
        self._session = session
        self._meta = meta
        self.path = path

    @property
    def meta(self) -> Dict[str, Any]:
        return dict(self._meta)

    def score(self, here: Any, target: Any, exits: Optional[Iterable[Any]],
               **kwargs: Any) -> Optional[List[Dict[str, Any]]]:
        """Score each candidate border. None when the scene cannot be scored.

        Returns one dict per input candidate -- ``direction``, ``map_id``,
        ``graph``, ``live`` -- in the caller's order.
        """
        rows, context, candidates = MR.build(here, target, exits, **kwargs)
        if not rows:
            return []
        if len(rows) > MAX_CANDIDATES:
            # The exported graph is fixed-width. More borders than that is a
            # scene this head was not built for; say so rather than truncate
            # silently, because dropping a border is a decision the caller
            # did not ask for.
            logger.debug("map_attention: %d candidates exceeds width %d",
                         len(rows), MAX_CANDIDATES)
            return None

        import numpy as np
        cand = np.zeros((1, MAX_CANDIDATES, MR.FEATURE_DIM), dtype=np.float32)
        mask = np.zeros((1, MAX_CANDIDATES), dtype=np.float32)
        for i, row in enumerate(rows):
            cand[0, i] = row
            mask[0, i] = 1.0
        ctx = np.asarray([context], dtype=np.float32)

        try:
            graph, live = self._session.run(
                None, {"cand": cand, "ctx": ctx, "mask": mask})
        except Exception as exc:  # noqa: BLE001
            logger.debug("map_attention: inference failed: %s", exc)
            return None

        out: List[Dict[str, Any]] = []
        for i, candidate in enumerate(candidates):
            out.append({
                "direction": candidate["direction"],
                "map_id": candidate["map_id"],
                "graph": float(graph[0][i]),
                "live": float(live[0][i]),
            })
        return out


def _validate(meta: Dict[str, Any], path: Path) -> Optional[str]:
    """Return a reason to refuse the artifact, or None when it is usable."""
    want = MR.FEATURE_ORDER_HASH
    got = meta.get("feature_order_hash")
    if got != want:
        return ("feature order drift: artifact %s, runtime %s -- retrain, do not "
                "serve a permuted vector" % (got, want))
    if int(meta.get("feature_dim", -1)) != MR.FEATURE_DIM:
        return "feature_dim %s != %d" % (meta.get("feature_dim"), MR.FEATURE_DIM)
    if int(meta.get("context_dim", -1)) != MR.CONTEXT_DIM:
        return "context_dim %s != %d" % (meta.get("context_dim"), MR.CONTEXT_DIM)
    if int(meta.get("max_candidates", -1)) != MAX_CANDIDATES:
        return "max_candidates %s != %d" % (meta.get("max_candidates"), MAX_CANDIDATES)
    return None


def load(path: Optional[Path] = None) -> Optional[MapAttention]:
    """Load the scorer, or None when there is nothing usable to load."""
    model_path = Path(path) if path is not None else DEFAULT_MODEL
    sidecar = model_path.with_suffix(".json")
    if not model_path.is_file():
        return None
    if not sidecar.is_file():
        logger.debug("map_attention: %s has no sidecar; refusing", model_path.name)
        return None
    try:
        meta = json.loads(sidecar.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.debug("map_attention: unreadable sidecar: %s", exc)
        return None

    reason = _validate(meta, model_path)
    if reason is not None:
        logger.warning("map_attention: refusing %s -- %s", model_path.name, reason)
        return None

    try:
        import onnxruntime as ort
    except ImportError:
        logger.debug("map_attention: onnxruntime not installed")
        return None
    try:
        session = ort.InferenceSession(str(model_path),
                                       providers=["CPUExecutionProvider"])
    except Exception as exc:  # noqa: BLE001
        logger.debug("map_attention: cannot open %s: %s", model_path.name, exc)
        return None
    return MapAttention(session, meta, model_path)


_CACHED: Optional[MapAttention] = None
_TRIED = False


def default() -> Optional[MapAttention]:
    """Cached process-wide scorer. The first call decides; later calls reuse."""
    global _CACHED, _TRIED
    if not _TRIED:
        _TRIED = True
        _CACHED = load()
    return _CACHED


def reset_cache() -> None:
    """Drop the cached scorer (tests, and a model swapped in mid-process)."""
    global _CACHED, _TRIED
    _CACHED = None
    _TRIED = False


def rank_exits(here: Any, target: Any, exits: Optional[Iterable[Any]],
               *, head: str = "live", **kwargs: Any
               ) -> Optional[List[Dict[str, Any]]]:
    """Candidates ordered best-first by ``head``, or None when unavailable.

    The returned list is a permutation of the input candidates and nothing
    else. Callers may rely on that: no border appears that the caller did not
    supply, and none disappears.
    """
    scorer = default()
    if scorer is None:
        return None
    scored = scorer.score(here, target, exits, **kwargs)
    if not scored:
        return None
    key = "live" if head == "live" else "graph"
    return sorted(scored, key=lambda row: row[key], reverse=True)


def best_exit(here: Any, target: Any, exits: Optional[Iterable[Any]],
              *, head: str = "live", **kwargs: Any
              ) -> Optional[Dict[str, Any]]:
    """The single best candidate, or None when the head cannot answer."""
    ranked = rank_exits(here, target, exits, head=head, **kwargs)
    if not ranked:
        return None
    return ranked[0]
