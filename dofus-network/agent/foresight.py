"""Foresight: predict whether a candidate tool would move the world, before issuing it.

Torch-free inference side of the missing judgement. A trained net is a JSON of small arrays;
scoring one candidate is a 105 -> 128 -> 128 -> 7 matmul in numpy (<1ms for a ranking pass).

Layout: [x_norm(42) | candidate one-hot(|TOOLS|) | x_norm * gate[candidate](42)]
Outputs: move logit/prob, expected gain (objectives/step), and cumulative curve over DEPTH steps.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

from agent.features import TOOLS, objective_features
from agent.observe import flatten
from agent.verifier import READ_ONLY_TOOLS

DEPTH = int(os.environ.get("DOFUS_FORESIGHT_DEPTH", "5"))
HIDDEN = int(os.environ.get("DOFUS_FORESIGHT_HIDDEN", "128"))
MODEL_PATH = Path(os.environ.get("DOFUS_FORESIGHT_MODEL_PATH") or (Path(__file__).resolve().parent.parent / "models" / "foresight_v1"))


def np_shape(value: Any) -> List[int]:
    """Shape of a nested list (or ndarray) without importing numpy at module load."""
    shape = getattr(value, "shape", None)
    if shape is not None:
        return [int(d) for d in shape]
    dims: List[int] = []
    node = value
    while isinstance(node, (list, tuple)):
        dims.append(len(node))
        node = node[0] if node else None
    return dims


class ForesightNet:
    """Numpy inference for the candidate-conditioned progress model."""

    def __init__(self, arrays: Dict[str, Any], tools: Optional[Sequence[str]] = None,
                 meta: Optional[Dict[str, Any]] = None) -> None:
        self.a = arrays
        self.tools = list(tools or arrays.get("tools") or TOOLS)
        self.slots = {name: i for i, name in enumerate(self.tools)}
        self.width = int(np_shape(arrays["x_mean"])[-1])
        self.depth = int((meta or {}).get("depth") or arrays.get("depth") or DEPTH)
        self.meta = meta or {}
        self.temperature = max(1e-6, float(self.meta.get("move_temperature") or 1.0))
        self.calibrator: Any = None

    def normalise(self, x: Sequence[float]) -> Any:
        import numpy as np
        vec = np.asarray(x, dtype=np.float32)
        if vec.shape[-1] != self.width:
            raise ValueError("foresight expects %d features, got %d" % (self.width, vec.shape[-1]))
        return (vec - np.asarray(self.a["x_mean"], dtype=np.float32)) / np.asarray(self.a["x_std"], dtype=np.float32)

    def vector(self, x: Sequence[float], tool: str) -> Any:
        import numpy as np
        xn = self.normalise(x)
        onehot = np.zeros(len(self.tools), dtype=np.float32)
        slot = self.slots.get(tool)
        if slot is None:
            return None
        onehot[slot] = 1.0
        gate = np.asarray(self.a["tool_gate"], dtype=np.float32)[slot]
        return np.concatenate([xn, onehot, xn * gate]).astype(np.float32)

    def score(self, x: Sequence[float], tool: str) -> Optional[Dict[str, Any]]:
        vec = self.vector(x, tool)
        return None if vec is None else self.score_vector(vec[None, :], groups=[tool])[0]

    def score_vector(self, batch: Any, groups: Optional[Sequence[Optional[str]]] = None) -> List[Dict[str, Any]]:
        out = self.forward(batch)
        probs = self.probability(out[:, 0], groups)
        rows: List[Dict[str, Any]] = []
        for i, raw in enumerate(out):
            curve = [float(v) for v in raw[2:2 + self.depth]]
            rows.append({"move_prob": float(probs[i]), "gain": float(raw[1]), "curve": curve,
                         "flat": all(c <= 1e-6 for c in curve)})
        return rows

    def forward(self, batch: Any) -> Any:
        """105 -> 128 -> 128 -> 7 matmul, shared by scoring and calibration fitting."""
        import numpy as np
        a = self.a
        h = np.maximum(np.dot(batch, np.asarray(a["w1"], dtype=np.float32)) + np.asarray(a["b1"], dtype=np.float32), 0.0)
        h = np.maximum(np.dot(h, np.asarray(a["w2"], dtype=np.float32)) + np.asarray(a["b2"], dtype=np.float32), 0.0)
        return np.dot(h, np.asarray(a["w3"], dtype=np.float32)) + np.asarray(a["b3"], dtype=np.float32)

    def move_logits(self, batch: Any) -> Any:
        """Raw move logit before temperature/calibration (what agent.calibration fits against)."""
        return self.forward(batch)[:, 0]

    def probability(self, z: Any, groups: Optional[Sequence[Optional[str]]] = None) -> Any:
        """Logits to probabilities. A fitted calibrator supersedes the temperature scalar."""
        import numpy as np
        if self.calibrator is not None:
            names = list(groups) if groups is not None else [None] * len(z)
            return np.asarray([self.calibrator.apply_logit(float(v), names[i] if i < len(names) else None)
                               for i, v in enumerate(z)], dtype=np.float32)
        return 1.0 / (1.0 + np.exp(-np.clip(z / self.temperature, -30.0, 30.0)))

    def attach_calibration(self, calibrator: Any) -> "ForesightNet":
        self.calibrator = calibrator
        return self

    def rank(self, x: Sequence[float], candidates: Iterable[str]) -> List[Dict[str, Any]]:
        """Candidates ordered by predicted gain, then movement. Reads never outrank a world-changing action."""
        import numpy as np
        vectors, kept = [], []
        for tool in candidates:
            vec = self.vector(x, tool)
            if vec is not None:
                vectors.append(vec)
                kept.append(tool)
        if not vectors:
            return []
        scored = self.score_vector(np.asarray(vectors, dtype=np.float32), groups=kept)
        out = [{"tool": tool, "read": tool in READ_ONLY_TOOLS, **cell} for tool, cell in zip(kept, scored)]
        out.sort(key=lambda r: (r["read"], -r["gain"], -r["move_prob"]))
        return out


def calibration_path(target: Path) -> Path:
    """Recalibration sidecar beside an artifact (foresight.json is never rewritten)."""
    return Path(target).parent / "calibration.json"


def load(path: Optional[Path] = None) -> Optional[ForesightNet]:
    """Load the artifact, or None. Never raises: missing model means the loop runs the rules."""
    import numpy as np
    target = Path(path) if path else MODEL_PATH / "foresight.json"
    try:
        with target.open("r", encoding="utf-8") as fh:
            raw = json.load(fh)
    except (OSError, ValueError):
        return None
    try:
        arrays = {k: np.asarray(v, dtype=np.float32) for k, v in (raw.get("arrays") or {}).items()}
        if any(name not in arrays for name in ("w1", "b1", "w2", "b2", "w3", "b3", "x_mean", "x_std", "tool_gate")):
            return None
        net = ForesightNet(arrays, tools=raw.get("tools"), meta=raw.get("meta") or {})
    except Exception:  # noqa: BLE001
        return None
    if os.environ.get("DOFUS_FORESIGHT_CALIBRATION", "1") != "0":
        try:
            from agent.calibration import load as load_calibration
            net.attach_calibration(load_calibration(calibration_path(target)))
        except Exception:  # noqa: BLE001
            net.calibrator = None
    return net


def features_of(obs: Dict[str, Any], ctx: Optional[Dict[str, Any]] = None) -> Optional[List[float]]:
    """Live 42-vector for an observation, or None when no objective is readable."""
    if not isinstance(obs, dict):
        return None
    level = 0
    active = obs.get("quests_active")
    if isinstance(active, list):
        for entry in active:
            if isinstance(entry, dict):
                try:
                    level = int(entry.get("level") or 0)
                except (TypeError, ValueError):
                    level = 0
                break
    obj = obs.get("current_objective")
    if not isinstance(obj, dict):
        ready = obs.get("ready_objectives")
        obj = next((r for r in ready if isinstance(r, dict)), None) if isinstance(ready, list) else None
    if not isinstance(obj, dict):
        return None
    try:
        vec = objective_features(obj, level, int(ctx.get("t") or 0) if ctx else 0, flatten(obs), ctx or {})
    except Exception:  # noqa: BLE001
        return None
    return list(vec)
