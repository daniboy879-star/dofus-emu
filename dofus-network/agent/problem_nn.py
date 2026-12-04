"""ProblemNet: which failure is this, and what fixes it.

Two heads over one shared trunk: `remedy` (softmax over actionable repairs, trained on
worked attempts) and `escalate` (P(this attempt fails), trained on every attempt).
Torch-free: weights are a JSON file of small numpy arrays; scoring is a 30->24->(7,1) matmul.
"""

from __future__ import annotations

import json, math, os, time, logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MODEL = Path(os.environ.get("DOFUS_PROBLEM_MODEL") or (REPO_ROOT / "models" / "problem_net.json"))
DEFAULT_ROWS = Path(os.environ.get("DOFUS_PROBLEM_ROWS") or (REPO_ROOT / "data" / "problem_rows.jsonl"))

# Feature layout order is baked into weights; changing it requires bumping FEATURE_VERSION.
COMPONENTS = ("tunnel", "client", "brain", "farming")
REMEDIES = ("restart", "rearm", "engage", "travel", "walk", "wait", "replan")
REMEDY_PROBLEM = {
    "restart": "component_down", "rearm": "not_engaged", "engage": "not_engaged",
    "travel": "no_route", "walk": "no_route", "wait": "transient", "replan": "model_mismatch",
}
DETAIL_MARKERS = (
    "ok=true", "ok=false", "refused", "not found", "stayed on", "no monster",
    "nowhere", "forced", "raised", "timeout", "401", "empty", "not ready",
)
OUTCOMES = ("none", "worked", "failed")

FEATURE_VERSION = 1
FEATURE_WIDTH = len(COMPONENTS) + 1 + 1 + 1 + len(DETAIL_MARKERS) + len(REMEDIES) + len(OUTCOMES)
HIDDEN = 24
MIN_ROWS = 40  # below this a learned guess is worse than the component's fixed repair


def _one_hot(index: int, width: int) -> List[float]:
    row = [0.0] * width
    if 0 <= index < width:
        row[index] = 1.0
    return row


def _num(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def features_of(situation: Dict[str, Any]) -> List[float]:
    """Situation as a fixed-width vector. Pure, total, cheap; missing fields have defined meaning."""
    name = str(situation.get("component") or "").strip().lower()
    comp = COMPONENTS.index(name) if name in COMPONENTS else -1
    feat: List[float] = _one_hot(comp, len(COMPONENTS))
    feat.append(min(1.0, math.log1p(max(0.0, _num(situation.get("failures")))) / 3.0))
    feat.append(min(1.0, max(0.0, _num(situation.get("seconds_since_progress"))) / 120.0))
    feat.append(1.0 if situation.get("dry_run") else 0.0)
    detail = str(situation.get("detail") or "").lower()
    feat.extend(1.0 if m in detail else 0.0 for m in DETAIL_MARKERS)
    last = str(situation.get("last_remedy") or "").strip().lower()
    feat.extend(_one_hot(REMEDIES.index(last) if last in REMEDIES else -1, len(REMEDIES)))
    outcome = str(situation.get("last_outcome") or "none").strip().lower()
    feat.extend(_one_hot(OUTCOMES.index(outcome) if outcome in OUTCOMES else 0, len(OUTCOMES)))
    if len(feat) != FEATURE_WIDTH:  # pragma: no cover
        raise AssertionError("feature width %d != %d" % (len(feat), FEATURE_WIDTH))
    return feat


def _softmax(logits: np.ndarray) -> np.ndarray:
    w = np.exp(logits - float(np.max(logits)))
    total = float(np.sum(w))
    return w / total if total > 0 else np.full_like(w, 1.0 / len(w))


def _sigmoid(value: float) -> float:
    if value >= 0:
        z = math.exp(-value)
        return 1.0 / (1.0 + z)
    z = math.exp(value)
    return z / (1.0 + z)


@dataclass
class ProblemNet:
    """Two heads over one trunk. Weights are plain arrays, so a JSON file is enough."""
    params: Dict[str, np.ndarray] = field(default_factory=dict)
    rows: int = 0
    trained_at: Optional[float] = None

    @classmethod
    def fresh(cls, seed: int = 0) -> "ProblemNet":
        rng = np.random.default_rng(seed)
        scale = 1.0 / math.sqrt(FEATURE_WIDTH)
        return cls(params={
            "w1": rng.normal(0.0, scale, (FEATURE_WIDTH, HIDDEN)), "b1": np.zeros(HIDDEN),
            "wr": rng.normal(0.0, scale, (HIDDEN, len(REMEDIES))), "br": np.zeros(len(REMEDIES)),
            "we": rng.normal(0.0, scale, (HIDDEN, 1)), "be": np.zeros(1),
        })

    def _forward(self, x: np.ndarray) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
        hidden = np.tanh(x @ self.params["w1"] + self.params["b1"])
        return hidden, hidden @ self.params["wr"] + self.params["br"], hidden @ self.params["we"] + self.params["be"]

    def predict(self, situation: Dict[str, Any]) -> Dict[str, Any]:
        """Remedy probabilities and the chance this attempt fails."""
        x = np.asarray(features_of(situation), dtype=np.float64)
        _hidden, remedy_logits, escalate = self._forward(x)
        probs = _softmax(np.asarray(remedy_logits, dtype=np.float64))
        ranked = sorted(zip(REMEDIES, probs.tolist()), key=lambda it: (-it[1], REMEDIES.index(it[0])))
        failure = _sigmoid(float(np.asarray(escalate).reshape(-1)[0]))
        best = ranked[0][0]
        return {
            "remedies": [{"remedy": name, "p": round(p, 4)} for name, p in ranked],
            "best": best, "p_fail": round(failure, 4),
            "problem": REMEDY_PROBLEM.get(best, "unknown"), "trained_rows": self.rows,
        }

    def ready(self) -> bool:
        return self.rows >= MIN_ROWS and bool(self.params)

    def suggest(self, situation: Dict[str, Any], offered: Sequence[str]) -> Optional[str]:
        """Best remedy this component can actually perform, or None ("no opinion")."""
        if not self.ready() or not offered:
            return None
        allowed = {name for name in offered if name in REMEDIES}
        if not allowed:
            return None
        for row in self.predict(situation)["remedies"]:
            if row["remedy"] in allowed:
                return str(row["remedy"])
        return None

    def as_dict(self) -> Dict[str, Any]:
        return {
            "version": FEATURE_VERSION, "feature_width": FEATURE_WIDTH, "hidden": HIDDEN,
            "remedies": list(REMEDIES), "components": list(COMPONENTS), "markers": list(DETAIL_MARKERS),
            "rows": int(self.rows), "trained_at": self.trained_at,
            "params": {k: np.asarray(v).tolist() for k, v in self.params.items()},
        }

    @classmethod
    def from_dict(cls, data: Any) -> Optional["ProblemNet"]:
        """Net from a file, or None when the file does not match this build (honest degradation)."""
        if not isinstance(data, dict) or data.get("version") != FEATURE_VERSION:
            return None
        if data.get("feature_width") != FEATURE_WIDTH or data.get("hidden") != HIDDEN:
            return None
        if list(data.get("remedies") or ()) != list(REMEDIES):
            return None
        raw = data.get("params")
        if not isinstance(raw, dict):
            return None
        try:
            params = {k: np.asarray(raw[k], dtype=np.float64) for k in ("w1", "b1", "wr", "br", "we", "be")}
        except (KeyError, TypeError, ValueError):
            return None
        if params["w1"].shape != (FEATURE_WIDTH, HIDDEN):
            return None
        return cls(params=params, rows=int(data.get("rows") or 0), trained_at=data.get("trained_at"))

    @classmethod
    def load(cls, path: Optional[Path] = None) -> Optional["ProblemNet"]:
        try:
            return cls.from_dict(json.loads(Path(path or DEFAULT_MODEL).read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return None

    def save(self, path: Optional[Path] = None) -> None:
        target = Path(path or DEFAULT_MODEL)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(self.as_dict(), indent=1), encoding="utf-8")


def _forward(params: Dict[str, np.ndarray], x: np.ndarray) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    hidden = np.tanh(x @ params["w1"] + params["b1"])
    return hidden, hidden @ params["wr"] + params["br"], hidden @ params["we"] + params["be"]


def train(rows: List[Dict[str, Any]], epochs: int = 600,
          net: Optional[ProblemNet] = None, seed: int = 0,
          lr: float = 0.01) -> ProblemNet:
    """Train ProblemNet on rows of situations with remedy/outcome labels.

    Each row dict should carry ``component``, ``last_remedy`` (one of REMEDIES),
    and ``last_outcome`` (one of OUTCOMES). Trains the remedy head with
    cross-entropy against the observed remedy and the escalate head with
    binary cross-entropy against whether the outcome was "failed".

    Returns a trained ProblemNet. When ``net`` is provided, continues training
    from its weights instead of starting fresh.
    """
    import time

    if net is not None:
        params = {k: np.asarray(v, dtype=np.float64).copy() for k, v in net.params.items()}
        rows_trained = net.rows
    else:
        params = ProblemNet.fresh(seed=seed).params
        rows_trained = 0

    rng = np.random.default_rng(seed)

    # Build feature + label arrays.
    X: List[np.ndarray] = []
    y_remedy: List[int] = []
    y_esc: List[float] = []
    for row in rows:
        try:
            x = np.asarray(features_of(row), dtype=np.float64)
        except Exception:
            continue
        remedy = str(row.get("last_remedy", "")).strip().lower()
        outcome = str(row.get("last_outcome", "none")).strip().lower()
        remedy_idx = REMEDIES.index(remedy) if remedy in REMEDIES else -1
        if remedy_idx < 0:
            continue
        X.append(x)
        y_remedy.append(remedy_idx)
        y_esc.append(1.0 if outcome == "failed" else 0.0)

    if not X:
        # Nothing to train on; return the net as-is.
        return ProblemNet(params=params, rows=rows_trained + len(rows),
                          trained_at=time.time())

    X_arr = np.asarray(X, dtype=np.float64)
    y_r_arr = np.asarray(y_remedy, dtype=np.int64)
    y_e_arr = np.asarray(y_esc, dtype=np.float64)
    n = len(X_arr)

    for epoch in range(epochs):
        # Shuffle
        perm = rng.permutation(n)
        X_shuf = X_arr[perm]
        y_r_shuf = y_r_arr[perm]
        y_e_shuf = y_e_arr[perm]

        # Forward
        hidden, remedy_logits, esc_logits = _forward(params, X_shuf)

        # Remedy loss: cross-entropy
        remedy_probs = _softmax(remedy_logits)
        remedy_loss = -np.log(remedy_probs[np.arange(n), y_r_shuf] + 1e-12).mean()

        # Escalate loss: binary cross-entropy
        esc_p = _sigmoid(esc_logits.reshape(-1))
        esc_loss = -(y_e_shuf * np.log(esc_p + 1e-12) +
                     (1 - y_e_shuf) * np.log(1 - esc_p + 1e-12)).mean()

        # Backprop (simple SGD)
        d_remedy = remedy_probs.copy()
        d_remedy[np.arange(n), y_r_shuf] -= 1.0
        d_remedy /= n

        d_esc = (esc_p - y_e_shuf) / n

        # Gradients
        d_hidden_r = d_remedy @ params["wr"].T
        d_hidden_e = d_esc.reshape(-1, 1) @ params["we"].T
        d_hidden = d_hidden_r + d_hidden_e
        # tanh derivative
        d_hidden *= (1 - hidden ** 2)

        params["wr"] -= lr * (hidden.T @ d_remedy)
        params["br"] -= lr * d_remedy.mean(axis=0)
        params["we"] -= lr * (hidden.T @ d_esc.reshape(-1, 1))
        params["be"] -= lr * d_esc.mean()
        params["w1"] -= lr * (X_shuf.T @ d_hidden)
        params["b1"] -= lr * d_hidden.mean(axis=0)

    return ProblemNet(params=params, rows=rows_trained + n, trained_at=time.time())
