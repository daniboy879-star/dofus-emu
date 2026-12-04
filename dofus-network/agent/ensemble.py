"""Candidate-level stacking for the learned tool models (listwise meta-ranker over policy + foresight)."""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

KIND = "tool-stacking"
VERSION = 1
BASE_FEATURES: Tuple[str, ...] = ("policy_logp", "policy_rank", "gain_z", "gain_rank", "move_logit", "curve_z")
KMEANS_CLUSTERS = 4
FEATURES: Tuple[str, ...] = BASE_FEATURES + tuple("cluster_%d" % i for i in range(KMEANS_CLUSTERS))
DEFAULT_MODEL = Path(__file__).resolve().parent.parent / "models" / "tool_stack.json"


def softmax(values: Sequence[float]) -> List[float]:
    vals = [float(v) for v in values]
    if not vals:
        return []
    peak = max(vals)
    exps = [math.exp(max(-60.0, min(60.0, v - peak))) for v in vals]
    total = sum(exps)
    return [v / total if total > 0 else 1.0 / len(exps) for v in exps]


def zscore(values: Sequence[float]) -> List[float]:
    vals = [float(v) for v in values]
    if not vals:
        return []
    mean = sum(vals) / len(vals)
    std = math.sqrt(sum((v - mean) ** 2 for v in vals) / len(vals))
    if std < 1e-9:
        return [0.0] * len(vals)
    return [(v - mean) / std for v in vals]


def fit_kmeans(points: Sequence[Sequence[float]], clusters: int = KMEANS_CLUSTERS,
               seed: int = 0, iterations: int = 30) -> Dict[str, Any]:
    """Deterministic K-means++ over state features, exported as JSON arrays."""
    import numpy as np

    x = np.asarray(points, dtype=np.float64)
    if x.ndim != 2 or len(x) < clusters:
        raise ValueError("not enough state rows for K-means")
    mean = x.mean(axis=0)
    scale = x.std(axis=0)
    scale[scale < 1e-9] = 1.0
    z = (x - mean) / scale
    rng = np.random.default_rng(seed)
    chosen = [int(rng.integers(len(z)))]
    nearest = ((z - z[chosen[0]][None, :]) ** 2).sum(axis=1)
    while len(chosen) < clusters:
        weights = np.maximum(nearest, 0.0)
        total = float(weights.sum())
        pick = int(rng.choice(len(z), p=weights / total)) if total > 1e-12 else int(rng.integers(len(z)))
        if pick in chosen:
            pick = int(np.argmax(nearest))
        chosen.append(pick)
        nearest = np.minimum(nearest, ((z - z[pick][None, :]) ** 2).sum(axis=1))
    centroids = z[chosen].copy()
    for _ in range(max(1, int(iterations))):
        dist = ((z[:, None, :] - centroids[None, :, :]) ** 2).sum(axis=2)
        assign = dist.argmin(axis=1)
        moved = 0.0
        for i in range(clusters):
            members = z[assign == i]
            if len(members):
                updated = members.mean(axis=0)
                moved = max(moved, float(((updated - centroids[i]) ** 2).sum()))
                centroids[i] = updated
        if moved < 1e-9:
            break
    dist = ((z[:, None, :] - centroids[None, :, :]) ** 2).sum(axis=2)
    return {
        "clusters": int(clusters),
        "centroids": [[float(v) for v in row] for row in centroids],
        "mean": [float(v) for v in mean],
        "scale": [float(v) for v in scale],
        "inertia": round(float(dist.min(axis=1).mean()), 6),
        "rows": int(len(z)),
    }


def kmeans_distances(model: Mapping[str, Any], state: Sequence[float]) -> List[float]:
    import numpy as np

    if not model or not model.get("centroids"):
        return []
    mean = np.asarray(model["mean"], dtype=np.float64)
    scale = np.asarray(model["scale"], dtype=np.float64)
    centroids = np.asarray(model["centroids"], dtype=np.float64)
    point = (np.asarray(state, dtype=np.float64) - mean) / np.maximum(1e-9, scale)
    d = np.sqrt(np.maximum(0.0, ((centroids - point[None, :]) ** 2).sum(axis=1)))
    return [float(v) for v in d]


def _mean_curve(cell: Mapping[str, Any]) -> float:
    curve = cell.get("curve")
    if isinstance(curve, (list, tuple)) and curve:
        return sum(float(v) for v in curve) / len(curve)
    return float(cell.get("gain") or 0.0)


def candidate_features(policy_logits: Sequence[float],
                       foresight: Mapping[str, Mapping[str, Any]],
                       tools: Optional[Sequence[str]] = None,
                       context: Optional[Sequence[float]] = None,
                       width: Optional[int] = None,
                       allowed: Optional[Iterable[str]] = None
                       ) -> Tuple[List[str], List[List[float]]]:
    """Build meta-ranker rows for candidates both bases scored."""
    names = list(tools or [])
    if not names:
        return [], []
    raw = [float(v) for v in policy_logits]
    if len(raw) != len(names):
        raise ValueError("policy logits and tool names differ in width")
    probs = softmax(raw)
    permit = set(allowed) if allowed is not None else None
    kept = [i for i, tool in enumerate(names)
            if tool in foresight and isinstance(foresight[tool], Mapping) and (permit is None or tool in permit)]
    if not kept:
        return [], []
    gains = [float(foresight[names[i]].get("gain") or 0.0) for i in kept]
    curves = [_mean_curve(foresight[names[i]]) for i in kept]
    gain_z, curve_z = zscore(gains), zscore(curves)
    kept_logits = [raw[i] for i in kept]
    policy_order = sorted(range(len(kept)), key=lambda i: kept_logits[i], reverse=True)
    gain_order = sorted(range(len(kept)), key=lambda i: gains[i], reverse=True)
    policy_rank = [0.0] * len(kept)
    gain_rank = [0.0] * len(kept)
    span = max(1, len(kept) - 1)
    for pos, idx in enumerate(policy_order):
        policy_rank[idx] = pos / span
    for pos, idx in enumerate(gain_order):
        gain_rank[idx] = pos / span
    extras = [float(v) for v in (context or [])]
    if width is not None:
        if len(extras) < width:
            extras.extend([0.0] * (width - len(extras)))
        extras = extras[:width]
    rows: List[List[float]] = []
    for pos, index in enumerate(kept):
        cell = foresight[names[index]]
        p = max(1e-9, min(1.0 - 1e-9, float(cell.get("move_prob") or 0.5)))
        rows.append([
            math.log(max(1e-12, probs[index])),
            policy_rank[pos],
            gain_z[pos],
            gain_rank[pos],
            math.log(p / (1.0 - p)),
            curve_z[pos],
        ] + extras)
    return [names[i] for i in kept], rows


def fit_listwise(groups: Sequence[Sequence[Sequence[float]]],
                 targets: Sequence[Sequence[float]],
                 weights: Optional[Sequence[float]] = None,
                 l2: float = 0.02, iterations: int = 1200,
                 learning_rate: float = 0.06,
                 nonnegative: bool = True) -> List[float]:
    """Fit weights by weighted listwise cross-entropy (Adam)."""
    import numpy as np

    if not groups or len(groups) != len(targets):
        raise ValueError("groups and targets must be non-empty and aligned")
    width = len(groups[0][0])
    if width <= 0:
        raise ValueError("empty stacking feature rows")
    matrices: List[np.ndarray] = []
    target_rows: List[np.ndarray] = []
    for group, target in zip(groups, targets):
        matrix = np.asarray(group, dtype=np.float64)
        t = np.asarray(target, dtype=np.float64)
        if matrix.ndim != 2 or matrix.shape[1] != width:
            raise ValueError("ragged stacking matrix")
        if t.shape != (matrix.shape[0],):
            raise ValueError("target width does not match candidate count")
        matrices.append(matrix)
        target_rows.append(t)
    wrow = np.asarray(weights, dtype=np.float64) if weights is not None else np.ones(len(matrices), dtype=np.float64)
    if wrow.shape != (len(matrices),):
        raise ValueError("state weights do not match the candidate groups")
    wrow = np.clip(wrow, 1e-6, None)
    wrow /= wrow.sum()
    params = np.full(width, 1.0 / max(1, width), dtype=np.float64)
    velocity = np.zeros_like(params)
    squared = np.zeros_like(params)
    beta1, beta2, eps = 0.9, 0.999, 1e-8
    for step in range(1, max(1, int(iterations)) + 1):
        grad = float(l2) * params
        for matrix, t, row_w in zip(matrices, target_rows, wrow):
            scores = matrix @ params
            scores -= scores.max()
            exp_scores = np.exp(scores)
            probs = exp_scores / max(1e-12, exp_scores.sum())
            grad += row_w * ((probs - t)[:, None] * matrix).sum(axis=0)
        velocity = beta1 * velocity + (1.0 - beta1) * grad
        squared = beta2 * squared + (1.0 - beta2) * grad * grad
        corrected = (velocity / (1.0 - beta1 ** step)) / (np.sqrt(squared / (1.0 - beta2 ** step)) + eps)
        params -= float(learning_rate) * corrected
        if nonnegative:
            params = np.maximum(0.0, params)
    return [float(v) for v in params]


def soft_targets(gains: Sequence[float], teacher: Optional[int] = None,
                 temperature: float = 0.08) -> List[float]:
    vals = [float(v) for v in gains]
    if not vals:
        return []
    if max(vals) <= 0.0:
        target = [0.0] * len(vals)
        if teacher is not None and 0 <= teacher < len(vals):
            target[teacher] = 1.0
        return target
    peak = max(vals)
    exps = [math.exp(max(-60.0, min(60.0, (v - peak) / temperature))) for v in vals]
    total = sum(exps)
    return [v / total for v in exps]


def fit_tree(features: Sequence[Sequence[float]], targets: Sequence[float],
             weights: Optional[Sequence[float]] = None, depth: int = 3,
             min_leaf: int = 40, min_gain: float = 1e-9) -> Dict[str, Any]:
    """Fit a weighted CART regressor and return a JSON-safe tree."""
    import numpy as np

    x = np.asarray(features, dtype=np.float64)
    y = np.asarray(targets, dtype=np.float64)
    if x.ndim != 2 or x.shape[0] != len(y) or len(y) == 0:
        raise ValueError("tree needs a non-empty candidate matrix")
    w = np.asarray(weights, dtype=np.float64) if weights is not None else np.ones(len(y), dtype=np.float64)
    if w.shape != (len(y),):
        raise ValueError("tree weights do not match candidates")
    w = np.clip(w, 1e-9, None)

    def leaf(indices: Any) -> Dict[str, Any]:
        total = float(w[indices].sum())
        return {"value": float((w[indices] * y[indices]).sum() / max(1e-12, total)), "n": int(len(indices))}

    def build(indices: Any, level: int) -> Dict[str, Any]:
        if level >= depth or len(indices) < 2 * min_leaf:
            return leaf(indices)
        parent_total = float(w[indices].sum())
        parent_sse = float((w[indices] * y[indices] ** 2).sum())
        best = None
        for feature in range(x.shape[1]):
            order = indices[np.argsort(x[indices, feature], kind="mergesort")]
            values = x[order, feature]
            if values[0] == values[-1]:
                continue
            ww, wy = w[order], w[order] * y[order]
            wy2 = wy * y[order]
            cw, cy, cy2 = np.cumsum(ww), np.cumsum(wy), np.cumsum(wy2)
            left_w = cw[:-1]
            right_w = parent_total - left_w
            valid = (left_w >= min_leaf) & (right_w >= min_leaf) & (values[:-1] < values[1:])
            if not valid.any():
                continue
            left_sse = cy2[:-1] - (cy[:-1] ** 2) / np.maximum(1e-12, left_w)
            right_sse = (cy2[-1] - cy2[:-1]) - ((cy[-1] - cy[:-1]) ** 2) / np.maximum(1e-12, right_w)
            gains = np.where(valid, parent_sse - left_sse - right_sse, -np.inf)
            pos = int(np.argmax(gains))
            gain = float(gains[pos])
            if gain < min_gain or (best is not None and gain <= best[0]):
                continue
            threshold = float((values[pos] + values[pos + 1]) / 2.0)
            best = (gain, feature, threshold, order[:pos + 1], order[pos + 1:])
        if best is None:
            return leaf(indices)
        _, feature, threshold, left, right = best
        return {"feature": int(feature), "threshold": threshold,
                "left": build(np.asarray(left, dtype=np.int64), level + 1),
                "right": build(np.asarray(right, dtype=np.int64), level + 1)}

    return build(np.arange(len(y), dtype=np.int64), 0)


def tree_predict(tree: Mapping[str, Any], features: Sequence[float]) -> float:
    node: Mapping[str, Any] = tree
    while "value" not in node:
        node = node["left"] if float(features[int(node["feature"])]) < float(node["threshold"]) else node["right"]
    return float(node["value"])


def fit_gbdt(features: Sequence[Sequence[float]], targets: Sequence[float],
             weights: Optional[Sequence[float]] = None, rounds: int = 16, depth: int = 2,
             min_leaf: int = 60, learning_rate: float = 0.12, min_gain: float = 1e-9) -> Dict[str, Any]:
    """Small gradient-boosted tree ensemble, exported for pure-Python scoring."""
    import numpy as np

    y = np.asarray(targets, dtype=np.float64)
    w = np.asarray(weights, dtype=np.float64) if weights is not None else np.ones(len(y), dtype=np.float64)
    base = float((w * y).sum() / max(1e-12, w.sum()))
    pred = np.full(len(y), base, dtype=np.float64)
    trees: List[Dict[str, Any]] = []
    for _ in range(max(1, int(rounds))):
        tree = fit_tree(features, y - pred, w, depth=depth, min_leaf=min_leaf, min_gain=min_gain)
        pred += float(learning_rate) * np.asarray([tree_predict(tree, row) for row in features], dtype=np.float64)
        trees.append(tree)
    return {"base": base, "learning_rate": float(learning_rate), "trees": trees}


def gbdt_predict(model: Mapping[str, Any], features: Sequence[float]) -> float:
    value = float(model.get("base") or 0.0)
    rate = float(model.get("learning_rate") or 1.0)
    for tree in model.get("trees") or []:
        value += rate * tree_predict(tree, features)
    return value


class ToolStack:
    """Torch-free inference for a fitted candidate stack."""

    def __init__(self, payload: Mapping[str, Any]) -> None:
        if payload.get("kind") != KIND:
            raise ValueError("not a tool stacking artifact")
        self.payload = dict(payload)
        self.features = [str(name) for name in payload.get("features") or FEATURES]
        if tuple(self.features[:len(BASE_FEATURES)]) != BASE_FEATURES:
            raise ValueError("unexpected stacking feature order")
        self.cluster_width = len(self.features) - len(BASE_FEATURES)
        self.kmeans: Dict[str, Any] = dict(payload.get("kmeans") or {})
        if self.cluster_width and not self.kmeans.get("centroids"):
            raise ValueError("stack expects cluster features but carries no centroids")
        self.shortlist = max(2, int(payload.get("shortlist") or 6))
        self.model_type = str(payload.get("model_type") or "linear")
        self.tree: Dict[str, Any] = dict(payload.get("tree") or {})
        self.forest: Dict[str, Any] = dict(payload.get("forest") or {})
        raw_weights = payload.get("weights") or {}
        if self.model_type == "linear":
            self.weights = [float(raw_weights[name]) for name in self.features] if isinstance(raw_weights, Mapping) else [float(v) for v in raw_weights]
            if len(self.weights) != len(self.features) or not all(math.isfinite(v) for v in self.weights):
                raise ValueError("invalid stacking weights")
        elif self.model_type == "tree":
            self.weights = []
            if not self.tree:
                raise ValueError("tree stack has no tree")
        elif self.model_type == "gbdt":
            self.weights = []
            if not self.forest.get("trees"):
                raise ValueError("gbdt stack has no trees")
        else:
            raise ValueError("unknown stacking model %r" % self.model_type)
        gate = payload.get("gate") if isinstance(payload.get("gate"), Mapping) else {}
        self.gate_passed = bool(gate.get("passed"))
        self.active = bool(payload.get("active")) and self.gate_passed
        self.metrics = dict(payload.get("metrics") or {})
        self.chosen = dict(payload.get("chosen") or {})
        self.note = ("stack %s active (gain capture %s)" % (self.model_type, self.chosen.get("gain_capture"))
                     if self.active else "stack %s fitted but inactive (gate not passed)" % self.model_type)

    @classmethod
    def load(cls, path: Optional[Path] = None) -> Optional["ToolStack"]:
        try:
            return cls(json.loads(Path(path or DEFAULT_MODEL).read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError, KeyError):
            return None

    def score_rows(self, rows: Sequence[Sequence[float]]) -> List[float]:
        if self.model_type == "linear":
            return [sum(w * float(v) for w, v in zip(self.weights, row)) for row in rows]
        if self.model_type == "tree":
            return [tree_predict(self.tree, row) for row in rows]
        return [gbdt_predict(self.forest, row) for row in rows]

    def context(self, state: Sequence[float]) -> List[float]:
        """K-means distances for one state, or [] when the stack has no clusters."""
        return kmeans_distances(self.kmeans, state)[:self.cluster_width] if self.cluster_width else []

    def _shortlist(self, policy_logits: Sequence[float],
                   foresight: Mapping[str, Mapping[str, Any]],
                   tools: Sequence[str]) -> Optional[List[str]]:
        supported = [tool for tool in tools if tool in foresight]
        if len(supported) <= self.shortlist:
            return None
        by_policy = sorted(supported, key=lambda t: float(policy_logits[tools.index(t)]), reverse=True)
        by_gain = sorted(supported, key=lambda t: float((foresight[t] or {}).get("gain") or 0.0), reverse=True)
        chosen: List[str] = []
        for i in range(self.shortlist):
            prefer = by_policy if i % 2 == 0 else by_gain
            rank = i // 2
            if rank < len(prefer) and prefer[rank] not in chosen:
                chosen.append(prefer[rank])
        for tool in by_policy + by_gain:
            if len(chosen) >= self.shortlist:
                break
            if tool not in chosen:
                chosen.append(tool)
        return chosen[:self.shortlist]

    def rank(self, policy_logits: Sequence[float],
             foresight: Mapping[str, Mapping[str, Any]],
             tools: Optional[Sequence[str]] = None,
             context: Optional[Sequence[float]] = None) -> List[Dict[str, Any]]:
        tool_names = list(tools or [])
        allowed = self._shortlist(policy_logits, foresight, tool_names) if tool_names else None
        names, rows = candidate_features(policy_logits, foresight, tool_names, context=context,
                                         width=self.cluster_width, allowed=allowed)
        if rows and len(rows[0]) != len(self.features):
            raise ValueError("stack expects %d features, got %d" % (len(self.features), len(rows[0])))
        scores = self.score_rows(rows)
        out = [{"tool": name, "score": score, "features": dict(zip(self.features, row))}
               for name, score, row in zip(names, scores, rows)]
        out.sort(key=lambda row: row["score"], reverse=True)
        return out

    def choose(self, policy_logits: Sequence[float],
               foresight: Mapping[str, Mapping[str, Any]],
               tools: Optional[Sequence[str]] = None,
               context: Optional[Sequence[float]] = None) -> Optional[Dict[str, Any]]:
        ranked = self.rank(policy_logits, foresight, tools, context)
        return ranked[0] if ranked else None
