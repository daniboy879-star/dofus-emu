"""Offline diagnostics for labelled cases. The remedy head learns from successful
attempts. The escalation head estimates the failure rate across all labelled attempts.
Neither the model nor its advisor executes a remedy.

For local review, fit a JSONL dataset with ``ProblemMemory(cases_path).fit(model_path)``.
Each row contains the situation, followed by its ``remedy`` and ``outcome`` labels.
Use ``ProblemNet.load(model_path).predict(situation)`` to inspect a saved model.
Models from the older label format must be retrained from the original cases.
"""

from __future__ import annotations

import json
import math
import os
import re
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from agent.bridge import app_data_root

DEFAULT_MODEL = Path(os.environ.get("DOFUS_PROBLEM_MODEL") or (app_data_root() / "diagnostics" / "problem_net.json"))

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

FEATURE_VERSION = 2  # Version 1 counted unlabelled cases and used history as the target.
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
        number = float(value)
        return number if math.isfinite(number) else default
    except (OverflowError, TypeError, ValueError):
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
    weights = np.exp(logits - np.max(logits, axis=-1, keepdims=True))
    return weights / weights.sum(axis=-1, keepdims=True)


def _sigmoid(value: np.ndarray) -> np.ndarray:
    return np.exp(-np.logaddexp(0.0, -value))


@dataclass
class ProblemNet:
    """Two heads over one trunk. Weights are plain arrays, so a JSON file is enough."""
    params: Dict[str, np.ndarray] = field(default_factory=dict)
    rows: int = 0
    trained_at: Optional[float] = None
    worked_rows: int = 0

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
        """Remedy ranking and estimated failure rate for similar recorded situations."""
        x = np.asarray(features_of(situation), dtype=np.float64)
        _hidden, remedy_logits, escalate = self._forward(x)
        probs = _softmax(remedy_logits) if self.worked_rows else np.full(len(REMEDIES), 1.0 / len(REMEDIES))
        ranked = sorted(zip(REMEDIES, probs.tolist()), key=lambda it: (-it[1], REMEDIES.index(it[0])))
        failure = float(_sigmoid(escalate).item()) if self.rows else 0.5
        best = ranked[0][0] if self.worked_rows else None
        return {
            "remedies": [{"remedy": name, "p": p} for name, p in ranked],
            "best": best, "p_fail": failure,
            "problem": REMEDY_PROBLEM.get(best, "unknown"), "trained_rows": self.rows,
            "worked_rows": self.worked_rows, "ready": self.ready(),
        }

    def ready(self) -> bool:
        return self.worked_rows >= MIN_ROWS and bool(self.params)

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
            "outcomes": list(OUTCOMES), "rows": self.rows, "worked_rows": self.worked_rows,
            "trained_at": self.trained_at,
            "params": {k: np.asarray(v).tolist() for k, v in self.params.items()},
        }

    @classmethod
    def from_dict(cls, data: Any) -> Optional["ProblemNet"]:
        """Net from a file, or None when the file does not match this build (honest degradation)."""
        if not isinstance(data, dict) or data.get("version") != FEATURE_VERSION:
            return None
        if data.get("feature_width") != FEATURE_WIDTH or data.get("hidden") != HIDDEN:
            return None
        if (data.get("remedies") != list(REMEDIES) or data.get("components") != list(COMPONENTS)
                or data.get("markers") != list(DETAIL_MARKERS) or data.get("outcomes") != list(OUTCOMES)):
            return None
        rows, worked = data.get("rows"), data.get("worked_rows")
        if type(rows) is not int or type(worked) is not int or not 0 <= worked <= rows:
            return None
        trained_at = data.get("trained_at")
        if trained_at is not None and (type(trained_at) not in (int, float)
                                       or _num(trained_at, -1) < 0):
            return None
        raw = data.get("params")
        if not isinstance(raw, dict):
            return None
        shapes = {"w1": (FEATURE_WIDTH, HIDDEN), "b1": (HIDDEN,),
                  "wr": (HIDDEN, len(REMEDIES)), "br": (len(REMEDIES),),
                  "we": (HIDDEN, 1), "be": (1,)}
        try:
            params = {key: np.asarray(raw[key], dtype=np.float64) for key in shapes}
        except (KeyError, OverflowError, TypeError, ValueError):
            return None
        if any(params[k].shape != shape or not np.isfinite(params[k]).all() for k, shape in shapes.items()):
            return None
        return cls(params=params, rows=rows, trained_at=trained_at, worked_rows=worked)

    @classmethod
    def load(cls, path: Optional[Path] = None) -> Optional["ProblemNet"]:
        try:
            return cls.from_dict(json.loads(Path(path or DEFAULT_MODEL).read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return None

    def save(self, path: Optional[Path] = None) -> None:
        target = Path(path or DEFAULT_MODEL)
        target.parent.mkdir(parents=True, exist_ok=True)
        content = json.dumps(self.as_dict(), allow_nan=False)
        handle = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=target.parent,
                                             prefix=target.name + ".", delete=False)
        pending = Path(handle.name)
        try:
            with handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(pending, target)
        finally:
            pending.unlink(missing_ok=True)


def _labels(row: Any) -> Optional[Tuple[str, str]]:
    if not isinstance(row, dict):
        return None
    remedy = str(row.get("remedy") or "").strip().lower()
    outcome = str(row.get("outcome") or "").strip().lower()
    if remedy not in REMEDIES or outcome not in ("worked", "failed"):
        return None
    return remedy, outcome


def train(rows: List[Dict[str, Any]], epochs: int = 600,
          net: Optional[ProblemNet] = None, seed: int = 0,
          lr: float = 0.01) -> ProblemNet:
    """Fit on explicit remedy/outcome labels. last_* describes the preceding attempt."""
    initial = net if net is not None else ProblemNet.fresh(seed)
    features, targets, failures = [], [], []
    for row in rows:
        labels = _labels(row)
        if labels is None:
            continue
        remedy, outcome = labels
        features.append(features_of(row))
        targets.append(REMEDIES.index(remedy))
        failures.append(outcome == "failed")
    if not features or epochs <= 0:
        return initial
    if not math.isfinite(lr) or lr <= 0:
        raise ValueError("learning rate must be finite and positive")

    params = {key: weight.copy() for key, weight in initial.params.items()}
    result = ProblemNet(params=params, rows=initial.rows + len(features),
                        worked_rows=initial.worked_rows + failures.count(False))
    x = np.asarray(features, dtype=np.float64)
    y_remedy = np.asarray(targets)
    y_failure = np.asarray(failures, dtype=np.float64).reshape(-1, 1)
    worked = np.flatnonzero(y_failure[:, 0] == 0)

    # Full-batch Adam. Each head normalises by the cases that supplied its labels.
    first = {key: np.zeros_like(weight) for key, weight in params.items()}
    second = {key: np.zeros_like(weight) for key, weight in params.items()}
    for step in range(1, epochs + 1):
        hidden, logits, risk = result._forward(x)
        dr = np.zeros_like(logits)
        if worked.size:
            dr[worked] = _softmax(logits[worked])
            dr[worked, y_remedy[worked]] -= 1.0
            dr /= worked.size
        de = (_sigmoid(risk) - y_failure) / len(features)
        dh = (dr @ params["wr"].T + de @ params["we"].T) * (1.0 - hidden ** 2)
        gradients = {"w1": x.T @ dh, "b1": dh.sum(axis=0),
                     "wr": hidden.T @ dr, "br": dr.sum(axis=0),
                     "we": hidden.T @ de, "be": de.sum(axis=0)}
        for key, grad in gradients.items():
            first[key] = 0.9 * first[key] + 0.1 * grad
            second[key] = 0.999 * second[key] + 0.001 * grad ** 2
            mean = first[key] / (1.0 - 0.9 ** step)
            variance = second[key] / (1.0 - 0.999 ** step)
            params[key] -= lr * mean / (np.sqrt(variance) + 1e-8)
    result.trained_at = time.time()
    return result


def _case(situation: Dict[str, Any]) -> Dict[str, Any]:
    """Persist the model's inputs without free-form logs, credentials or unknown keys."""
    component = str(situation.get("component") or "").strip().lower()
    last = str(situation.get("last_remedy") or "").strip().lower()
    outcome = str(situation.get("last_outcome") or "").strip().lower()
    detail = str(situation.get("detail") or "").strip().lower()
    if not re.fullmatch(r"idle for [0-9]{1,6}s", detail):
        detail = " ".join(marker for marker in DETAIL_MARKERS if marker in detail)
    return {"component": component if component in COMPONENTS else "", "detail": detail,
            "failures": max(0.0, _num(situation.get("failures"))),
            "seconds_since_progress": max(0.0, _num(situation.get("seconds_since_progress"))),
            "dry_run": bool(situation.get("dry_run")),
            "last_remedy": last if last in REMEDIES else None,
            "last_outcome": outcome if outcome in OUTCOMES else None}


class ProblemMemory:
    """Locally recorded, labelled cases. Pending attempts live only in this session."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._pending: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.Lock()

    def record(self, situation: Dict[str, Any], remedy: str) -> None:
        if remedy not in REMEDIES or not isinstance(situation, dict):
            return
        row = _case(situation)
        if row["component"]:
            with self._lock:
                self._pending[row["component"]] = dict(row, remedy=remedy)

    def label(self, component: str, outcome: str) -> Optional[Dict[str, Any]]:
        if outcome not in ("worked", "failed"):
            return None
        with self._lock:
            pending = self._pending.get(component)
            if pending is None:
                return None
            row = dict(pending, outcome=outcome)
            try:
                from agent.persistent_memory import _file_lock

                self.path.parent.mkdir(parents=True, exist_ok=True)
                with _file_lock(self.path):
                    fd = os.open(self.path, os.O_CREAT | os.O_APPEND | os.O_RDWR, 0o600)
                    with os.fdopen(fd, "a+b") as handle:
                        if handle.seek(0, os.SEEK_END):
                            handle.seek(-1, os.SEEK_END)
                            if handle.read(1) != b"\n":
                                handle.write(b"\n")
                        handle.write((json.dumps(row, allow_nan=False) + "\n").encode("utf-8"))
                    self._pending.pop(component)
            except OSError:
                return None
            return row

    def rows(self) -> List[Dict[str, Any]]:
        result = []
        try:
            with self.path.open("rb") as handle:
                for line in handle:
                    try:
                        row = json.loads(line)
                    except (ValueError, UnicodeDecodeError):
                        continue
                    labels = _labels(row)
                    if labels:
                        result.append(dict(_case(row), remedy=labels[0], outcome=labels[1]))
        except FileNotFoundError:
            pass
        return result

    def fit(self, model_path: Path, epochs: int = 600) -> Optional[ProblemNet]:
        rows = self.rows()
        if len(rows) < MIN_ROWS or epochs <= 0:
            return None
        model = train(rows, epochs=epochs)
        model.save(model_path)
        return model


class ProblemAdvisor:
    """Inspect saved cases and model output offline. Both paths are supplied by the caller."""

    def __init__(self, model_path: Path, rows_path: Path) -> None:
        self.model = ProblemNet.load(model_path)
        self.memory = ProblemMemory(rows_path)
        self.asked = 0
        self.advised = 0

    def choose(self, situation: Dict[str, Any], offered: Sequence[str]) -> Optional[str]:
        self.asked += 1
        pick = self.model.suggest(situation, offered) if self.model else None
        if pick is not None:
            self.advised += 1
        return pick

    def learn(self, situation: Dict[str, Any], remedy: str) -> None:
        self.memory.record(situation, remedy)

    def label(self, component: str, outcome: str) -> Optional[Dict[str, Any]]:
        return self.memory.label(component, outcome)

    def report(self) -> Dict[str, Any]:
        return {"ready": bool(self.model and self.model.ready()),
                "trained_rows": self.model.rows if self.model else 0,
                "worked_rows": self.model.worked_rows if self.model else 0,
                "asked": self.asked, "advised": self.advised}
