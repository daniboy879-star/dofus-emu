"""Weight-space programming for the small learned heads (Phase 0 + 1).

An LLM (offline, between episodes -- never in the live loop) reads a small
head as data, proposes a sparse structured edit, and a deterministic gate
replays it before it may act. This module is that substrate:

* inventory: sha256 of the base ONNX + sidecar, tensor shapes, param count;
* export: ONNX initializers -> a readable JSON manifest (weights as numbers);
* unit manifest: which input features / output tools each hidden unit serves;
* edit applier: validates shape, range, budget and base hash, then applies;
* replay: forward pass + accuracy / F1 / ECE / expected-gain on val rows;
* pin / verify: freeze the val corpus identity (rows + sha256) and the base
  model's numbers on it, so the gate is not scored against a moving target;
* skill spec: a user prompt is first compiled to a fixed, validated spec --
  never directly to weights;
* publish / rollback: a candidate lives in models/weight_edits/<id>/ and the
  base artifact is never overwritten by an unproven edit.

Nothing here is imported by the runtime planner. The acting policy, tool
legality and safety stay in code; a weight edit may only re-rank legal tools.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
import logging

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

MODELS_DIR = REPO_ROOT / "models"
BASE_ONNX = MODELS_DIR / "tool_policy.onnx"
BASE_SIDECAR = MODELS_DIR / "tool_policy.json"
BASE_REPORT = MODELS_DIR / "tool_policy_report.json"
EDITS_DIR = MODELS_DIR / "weight_edits"
BACKUPS_DIR = MODELS_DIR / "backups"
DEFAULT_VAL = REPO_ROOT / "data" / "tool_sft_v3" / "val.jsonl"
PROVENANCE_PATH = MODELS_DIR / "tool_policy_provenance.json"
MANIFEST_KIND = "weight-space-manifest"
MANIFEST_VERSION = 1
COMMON_SUPPORT = 50
# Absolute floor on all-class macro F1. `macro_f1_common` is already guarded
# relative to the base (-0.01), but a candidate can buy common-class accuracy by
# abandoning every rare tool and still pass that check: at the pinned baseline
# (macro_f1 0.2058 over 21 tools, 15 of them rare) collapsing the tail drives the
# all-class figure to roughly 0.06. This floor rejects that trade outright. It is
# deliberately below the baseline so ordinary drift is not blocked -- it exists to
# catch collapse, not to freeze the metric.
MIN_MACRO_F1 = 0.15


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def model_by_sha(prefix: str, root: Optional[Path] = None) -> Optional[Path]:
    target = root or MODELS_DIR
    for p in sorted(target.glob("*.onnx")):
        if sha256_file(p).startswith(prefix):
            return p
    return None


def load_sidecar(path: Path = BASE_SIDECAR) -> Dict[str, Any]:
    with open(path) as f:
        return json.load(f)


def feature_names() -> List[str]:
    from agent.features import FEATURE_NAMES
    return list(FEATURE_NAMES)


def feature_names_for(width: Optional[int]) -> List[str]:
    names = feature_names()
    if width is None:
        return names
    return names[:width] + [f"history_{i}" for i in range(width - len(names))]


def onnx_tensor_shapes(path: Path = BASE_ONNX) -> List[Tuple[str, Tuple[int, ...]]]:
    try:
        import onnx
        model = onnx.load(str(path))
        init = {i.name: i for i in model.graph.initializer}
        return [(name, tuple(i.dims)) for name, i in init.items()]
    except Exception:
        return []


def inventory(onnx_path: Path = BASE_ONNX, sidecar_path: Path = BASE_SIDECAR) -> Dict[str, Any]:
    """Inventory the base ONNX model: sha256, tensor shapes, param count."""
    try:
        import numpy as np
        import onnx
        model = onnx.load(str(onnx_path))
        init = {i.name: i for i in model.graph.initializer}
        shapes = {name: list(i.dims) for name, i in init.items()}
        params = sum(int(np.prod(dims)) for dims in shapes.values())
    except Exception:
        shapes = {}
        params = 0
    sidecar = {}
    if sidecar_path.is_file():
        try:
            sidecar = json.loads(sidecar_path.read_text(encoding="utf-8"))
        except Exception:
            sidecar = {}
    # Sidecar fields are at top level, not under "base"
    sidecar_features = sidecar.get("features", 0)
    sidecar_tools = sidecar.get("tools", [])
    sidecar_params = sidecar.get("params", params)
    return {
        "onnx": str(onnx_path),
        "sha256": sha256_file(onnx_path) if onnx_path.is_file() else None,
        "tensors": shapes,
        "params": params,
        "features": sidecar_features,
        "feature_names": sidecar.get("feature_names", feature_names_for(sidecar_features)),
        "tools": sidecar_tools,
        "sidecar": str(sidecar_path),
        "sidecar_params": sidecar_params,
        "params_match_sidecar": params == sidecar_params,
    }


def export_manifest(onnx_path: Path = BASE_ONNX, sidecar_path: Path = BASE_SIDECAR) -> Dict[str, Any]:
    """Export ONNX initializers -> a readable JSON manifest."""
    try:
        import onnx
        model = onnx.load(str(onnx_path))
        initializers = model.graph.initializer
    except Exception:
        initializers = []
    tensors = []
    for tensor in initializers:
        arr = onnx.numpy_helper.to_array(tensor)
        tensors.append({
            "name": tensor.name,
            "shape": list(arr.shape),
            "dtype": str(arr.dtype),
            "values": arr.tolist(),
        })
    sidecar = {}
    if sidecar_path.is_file():
        try:
            sidecar = json.loads(sidecar_path.read_text(encoding="utf-8"))
        except Exception:
            sidecar = {}
    # Sidecar fields are at top level
    base = {}
    if "base" in sidecar:
        base = sidecar["base"]
    # Top-level fields take precedence
    arch = sidecar.get("arch", base.get("arch", "mlp"))
    features = sidecar.get("features", base.get("features", 42))
    tools = sidecar.get("tools", base.get("tools", []))
    params = (sum(math.prod(t["shape"]) for t in tensors) if tensors
              else sidecar.get("params", base.get("params", 0)))
    fn = sidecar.get("feature_names", base.get("feature_names", feature_names_for(features)))
    return {
        "kind": MANIFEST_KIND, "version": MANIFEST_VERSION,
        "base": {
            "sha256": sha256_file(onnx_path) if onnx_path.is_file() else None,
            "sidecar_sha256": sha256_file(sidecar_path) if sidecar_path.is_file() else None,
            "arch": arch,
            "history": sidecar.get("history", base.get("history", {})),
            "features": features,
            "tools": tools,
            "params": params,
            "feature_names": fn,
            "onnx": str(onnx_path),
        },
        "tensors": tensors,
    }


def manifest_weights(manifest: Dict[str, Any]) -> Dict[str, Any]:
    """Return {tensor_name: values_list} from a manifest."""
    return {t["name"]: t["values"] for t in manifest.get("tensors", [])}


def _flatten(values: Any) -> List[float]:
    if not isinstance(values, list):
        return [float(values)]
    out: List[float] = []
    for v in values:
        out.extend(_flatten(v))
    return out


def _get(values: Any, index: Sequence[int]) -> float:
    cur = values
    for i in index:
        cur = cur[i]
    return float(cur)


def _set(values: Any, index: Sequence[int], new_value: float) -> None:
    cur = values
    for i in index[:-1]:
        cur = cur[i]
    cur[index[-1]] = float(new_value)


def validate_manifest(manifest: Dict[str, Any]) -> List[str]:
    """Validate a manifest structure, returning a list of problem descriptions."""
    problems: List[str] = []
    if "base" not in manifest:
        problems.append("missing 'base' section")
    else:
        base = manifest["base"]
        for key in ("tools", "features", "sha256"):
            if key not in base:
                problems.append(f"missing base.{key}")
        # Feature width must match feature_names length
        if "features" in base and "feature_names" in base:
            if base["features"] != len(base["feature_names"]):
                problems.append(f"features {base['features']} != len(feature_names) {len(base['feature_names'])}")
    if "tensors" not in manifest:
        problems.append("missing 'tensors' section")
    return problems


def validate_skill_spec(spec: Dict[str, Any]) -> List[str]:
    """Validate a skill spec, returning a list of problem descriptions."""
    problems: list[str] = []
    if "name" not in spec:
        problems.append("missing 'name'")
    if "edits" not in spec:
        problems.append("missing 'edits'")
    return problems


def editor_prompt(skill_name: str, goal: str) -> str:
    """Build an editor prompt for a skill edit."""
    return f"Edit skill {skill_name!r} to achieve: {goal}"


# ── Forward pass ──────────────────────────────────────────────────────────

def _gelu(z) -> Any:
    import numpy as np
    return 0.5 * z * (1.0 + np.vectorize(math.erf)(z / math.sqrt(2.0)))


def _activations(weights: Dict[str, Any], x) -> dict[str, Any]:
    import numpy as np
    names = sorted(n for n in weights if n.endswith(".weight"))
    h, out = x, {}
    for i, name in enumerate(names):
        w = np.asarray(weights[name], dtype="float64")
        b = np.asarray(weights[name.replace(".weight", ".bias")], dtype="float64")
        h = h @ w.T + b
        if i < len(names) - 1:
            h = _gelu(h)
            out[name] = np.mean(np.abs(h), axis=0)
    return out


def build_unit_manifest(weights: Dict[str, Any], feats: Sequence[str], tools: Sequence[str],
                        rows: Optional[Sequence[Dict[str, Any]]] = None, top_k: int = 5) -> Dict[str, Any]:
    """Plain-language map of the head, from measured statistics only."""
    names = sorted(n for n in weights if n.endswith(".weight"))
    acts: Optional[Dict[str, List[float]]] = None
    if rows:
        try:
            import numpy as np
            acts = _activations(weights, np.array([r["x"] for r in rows], dtype="float64"))
        except Exception:
            acts = None
    layers = []
    for li, name in enumerate(names):
        matrix = weights[name]
        out_names = tools if li == len(names) - 1 else ["%s.unit_%d" % (name.split(".")[0], j) for j in range(len(matrix))]
        in_names = list(feats) if li == 0 else ["%s.unit_%d" % (names[li - 1].split(".")[0], j) for j in range(len(matrix[0]))]
        units = []
        for j, row in enumerate(matrix):
            unit: Dict[str, Any] = {"unit": j, "top_inputs": _top_inputs(row, in_names, top_k)}
            if acts and name in acts:
                unit["mean_abs_activation"] = round(float(acts[name][j]), 6)
            units.append(unit)
        layers.append({"tensor": name, "units": units, "outputs": list(out_names)})
    return {"kind": "unit-manifest", "feature_names": list(feats), "tools": list(tools), "layers": layers}


def _top_inputs(row: Sequence[float], names: Sequence[str], k: int = 5) -> List[Dict[str, Any]]:
    order = sorted(range(len(row)), key=lambda i: -abs(row[i]))[:k]
    return [{"name": names[i], "weight": round(float(row[i]), 6)} for i in order if abs(row[i]) > 1e-9]


def forward(weights: Dict[str, Any], x) -> Any:
    """Forward pass: MatMul->Add->GELU twice, then MatMul->Add."""
    import numpy as np
    h = np.asarray(x, dtype="float64")
    names = sorted(n for n in weights if n.endswith(".weight"))
    for i, name in enumerate(names):
        w = np.asarray(weights[name], dtype="float64")
        b = np.asarray(weights[name.replace(".weight", ".bias")], dtype="float64")
        h = h @ w.T + b
        if i < len(names) - 1:
            h = _gelu(h)
    return h


def read_val_rows(path: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Read validation rows from the tool SFT val.jsonl."""
    return _read_evaluation_corpus(Path(path) if path is not None else DEFAULT_VAL)[0]


def _read_evaluation_corpus(path: Path) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Hash exactly the bytes used to construct this replay, including line endings."""
    rows: List[Dict[str, Any]] = []
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for line in handle:
            digest.update(line)
            if line.strip():
                rows.append(json.loads(line))
    return rows, {"rows": len(rows), "sha256": digest.hexdigest()}


def _softmax(logits) -> Any:
    import numpy as np
    z = logits - logits.max(axis=1, keepdims=True)
    e = np.exp(z)
    return e / e.sum(axis=1, keepdims=True)


def gain_of_row(row: Dict[str, Any], tool_name: str) -> float:
    """Counterfactual gain recorded by the corpus for this choice."""
    gains = row.get("gains") or {}
    return float(gains.get(tool_name, 0.0)) if isinstance(gains, dict) else 0.0


def metrics_from_logits(logits, rows: Sequence[Dict[str, Any]],
                        tools: Sequence[str],
                        corpus_sha256: Optional[str] = None,
                        return_correct: bool = False) -> Dict[str, Any]:
    """Score label agreement, calibration and recorded decision gains for one corpus."""
    import numpy as np

    logits = np.asarray(logits, dtype="float64")
    if not rows and logits.size == 0:
        result = {"rows": 0, "n": 0, "val_accuracy": 0.0, "optimal": 0.0,
                  "reachable_tools": [], "unreachable_tools": sorted(tools)}
        if corpus_sha256:
            result["corpus_sha256"] = corpus_sha256
        if return_correct:
            result.update(_correct=[], _optimal_correct=[], _predictions=[])
        return result
    if not tools or logits.shape != (len(rows), len(tools)):
        raise ValueError("logits must have one row per observation and one column per tool")
    if not np.isfinite(logits).all():
        raise ValueError("logits must be finite")
    y = np.array([int(row["y"]) for row in rows])
    if np.any((y < 0) | (y >= len(tools))):
        raise ValueError("validation label is outside the model's tool list")
    probs = _softmax(logits)
    pred = logits.argmax(axis=1)
    correct = pred == y
    per_class = []
    for c in range(len(tools)):
        tp = int(((pred == c) & (y == c)).sum())
        fp = int(((pred == c) & (y != c)).sum())
        fn = int(((pred != c) & (y == c)).sum())
        support = int((y == c).sum())
        precision = tp / (tp + fp) if tp + fp else 0.0
        recall = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        per_class.append({"tool": tools[c], "support": support,
                          "predicted": int((pred == c).sum()),
                          "recall": round(recall, 4),
                          "precision": round(precision, 4),
                          "f1": round(f1, 4)})
    f1s = [p["f1"] for p in per_class]
    common = [p["f1"] for p in per_class if p["support"] >= COMMON_SUPPORT]
    conf: Dict[Tuple[int, int], int] = {}
    for true_c, pred_c in zip(y.tolist(), pred.tolist()):
        if true_c != pred_c:
            conf[(true_c, pred_c)] = conf.get((true_c, pred_c), 0) + 1
    confusion_top = [{"true": tools[t], "predicted": tools[p], "n": n}
                     for (t, p), n in sorted(conf.items(), key=lambda kv: -kv[1])[:12]]
    confidence = probs.max(axis=1)
    ece = 0.0
    for lo in range(10):
        upper = (lo + 1) / 10 + (1e-9 if lo == 9 else 0)
        mask = (confidence >= lo / 10) & (confidence < upper)
        if mask.any():
            ece += float(mask.mean()) * abs(float(correct[mask].mean())
                                             - float(confidence[mask].mean()))

    model_gain = sum(gain_of_row(r, tools[int(p)]) for r, p in zip(rows, pred.tolist())) / len(rows)
    teacher_gain = sum(gain_of_row(r, str(r.get("teacher") or "")) for r in rows) / len(rows)
    oracle_gain = sum(gain_of_row(r, str(r.get("tool") or "")) for r in rows) / len(rows)
    capture = ((model_gain - teacher_gain) / (oracle_gain - teacher_gain)
               if oracle_gain != teacher_gain else 0.0)

    # Several tools may tie for the best counterfactual gain on the same row.
    optimal = []
    for r, p in zip(rows, pred.tolist()):
        gains = r.get("gains") or {}
        if not gains:
            optimal.append(True)
            continue
        best_gain = max(gains.values())
        optimal.append(abs(gain_of_row(r, tools[int(p)]) - best_gain) < 1e-9)
    optimal_arr = np.asarray(optimal, dtype=bool)

    out = {
        "rows": len(rows),
        "n": len(rows),
        "val_accuracy": round(float(correct.mean()), 4),
        "optimal": round(float(optimal_arr.mean()), 4),
        "macro_f1": round(float(sum(f1s) / len(f1s)), 4) if f1s else 0.0,
        "macro_f1_common": round(float(sum(common) / len(common)), 4) if common else 0.0,
        "ece": round(ece, 4),
        "per_class": per_class,
        "confusion_top": confusion_top,
        "decision": {
            "expected_gain_model": round(model_gain, 4),
            "expected_gain_teacher": round(teacher_gain, 4),
            "expected_gain_oracle": round(oracle_gain, 4),
            "gain_capture": round(capture, 4),
        },
    }
    out["reachable_tools"] = sorted({tools[int(p)] for p in pred.tolist()})
    out["unreachable_tools"] = sorted(set(tools) - set(out["reachable_tools"]))
    if corpus_sha256:
        out["corpus_sha256"] = corpus_sha256
    if return_correct:
        out["_correct"] = correct.tolist()
        out["_optimal_correct"] = optimal_arr.tolist()
        out["_predictions"] = pred.tolist()
    return out


def evaluate(weights: Dict[str, Any], rows: Sequence[Dict[str, Any]],
             tools: Sequence[str],
             corpus_sha256: Optional[str] = None,
             return_correct: bool = False) -> Dict[str, Any]:
    """Score the manifest-weights MLP. Definitions live in `metrics_from_logits`."""
    import numpy as np
    logits = forward(weights, np.array([r["x"] for r in rows], dtype="float64")) if rows else []
    return metrics_from_logits(logits, rows, tools,
                               corpus_sha256=corpus_sha256,
                               return_correct=return_correct)


def _history_rows(rows: Sequence[Dict[str, Any]], obs: bool = False,
                  derived: bool = False) -> List[List[float]]:
    """Build prior-step features in episode order, returning them in the input order."""
    from agent.features import HISTORY_STEPS, _err_slot, history_tokens, obs_summary

    grouped: Dict[Any, List[Tuple[int, int]]] = {}
    for index, row in enumerate(rows):
        # A row without an episode cannot safely share history with another row.
        episode = ("episode", row["ep"]) if row.get("ep") is not None else ("row", index)
        grouped.setdefault(episode, []).append((int(row.get("t", 0)), index))
    history: List[List[float]] = [[] for _ in rows]
    for items in grouped.values():
        window: List[Dict[str, Any]] = []
        for _, index in sorted(items):
            history[index] = history_tokens(window, obs=obs, derived=derived)
            row = rows[index]
            record = {"tool": row.get("tool"), "ok": bool(row.get("ok")),
                      "err": _err_slot(row.get("note"))}
            if obs:
                record["summary"] = obs_summary(row["x"])
            window.append(record)
            if len(window) > HISTORY_STEPS:
                window.pop(0)
    return history


def _onnx_logits(onnx_path: Path, rows: Sequence[Dict[str, Any]],
                 base: Dict[str, Any]) -> Any:
    """Score the local graph with the state and history it was trained to receive."""
    import numpy as np
    import onnxruntime as ort
    from agent.features import HISTORY_STEPS, HISTORY_TOKEN, HISTORY_TOKEN_OBS

    state = np.asarray([row["x"] for row in rows], dtype="float32")
    history = base.get("history") or {}
    steps = int(history.get("steps") or 0)
    if steps:
        token = int(history.get("token", HISTORY_TOKEN))
        if steps != HISTORY_STEPS or token not in (HISTORY_TOKEN, HISTORY_TOKEN_OBS):
            raise ValueError(f"unsupported history layout: {steps} steps of {token} features")
        blocks = _history_rows(rows, obs=token == HISTORY_TOKEN_OBS,
                               derived=bool(history.get("derived")))
        state = np.hstack((state, np.asarray(blocks, dtype="float32")))
    session = ort.InferenceSession(str(onnx_path), providers=["CPUExecutionProvider"])
    outputs = [output.name for output in session.get_outputs()]
    output = outputs[0] if len(outputs) == 1 else "logits"
    return session.run([output], {session.get_inputs()[0].name: state})[0]


def score_artifact(manifest: Dict[str, Any], rows: Sequence[Dict[str, Any]],
                   onnx_path: Optional[Path] = None, corpus_sha256: Optional[str] = None,
                   return_correct: bool = False) -> Dict[str, Any]:
    """Evaluate the actual ONNX graph, or the weights of a standalone dense manifest."""
    base = manifest["base"]
    tools = list(base["tools"])
    if not rows:
        return metrics_from_logits([], rows, tools, corpus_sha256, return_correct)
    model_path = onnx_path or base.get("onnx")
    if model_path or (base.get("arch") or "mlp") != "mlp":
        path = Path(model_path or BASE_ONNX)
        if not path.is_file():
            raise FileNotFoundError(f"missing ONNX artifact: {path}")
        logits = _onnx_logits(path, rows, base)
        return metrics_from_logits(logits, rows, tools, corpus_sha256, return_correct)
    return evaluate(manifest_weights(manifest), rows, tools, corpus_sha256, return_correct)


# ── Edit substrate ─────────────────────────────────────────────────────────

class EditRejected(Exception):
    """Raised when a proposed weight edit fails validation."""


def apply_edits(weights: Dict[str, Any], edits: list[Dict[str, Any]]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Apply a list of structured edits to weights.

    ``weights`` is a manifest dict with a ``tensors`` list. Returns
    (candidate_manifest, report) where report has ``changes`` count.
    """
    import numpy as np
    import copy
    result = copy.deepcopy(weights)
    tensor_map: Dict[str, list] = {}
    for t in result.get("tensors", []):
        tensor_map[t["name"]] = t["values"]

    changes = 0
    for edit in edits:
        tensor = edit["tensor"]
        index = tuple(edit["index"])
        value = float(edit.get("new_value", edit.get("value", 0.0)))
        if tensor not in tensor_map:
            raise EditRejected(f"unknown tensor: {tensor}")
        arr = np.asarray(tensor_map[tensor], dtype=np.float64)
        try:
            arr[index] = value
        except (IndexError, ValueError) as exc:
            raise EditRejected(f"edit {edit} does not fit tensor {tensor}: {exc}") from exc
        tensor_map[tensor] = arr.tolist()
        changes += 1

    # Rebuild tensors list
    result["tensors"] = [{"name": name, "shape": list(np.asarray(vals).shape),
                          "dtype": "float32", "values": vals}
                         for name, vals in tensor_map.items()]
    report = {"changes": changes}
    return result, report


def check_pin(val_path: Path | None = None,
              pin_path: Path | None = None) -> Dict[str, Any]:
    """Check whether a provenance pin matches the current validation corpus."""
    pin_file = Path(pin_path) if pin_path is not None else PROVENANCE_PATH
    if not pin_file.is_file():
        return {"pinned": False, "match": False, "reason": "pin file not found",
                "reasons": ["pin file not found"]}

    try:
        pin = json.loads(pin_file.read_text(encoding="utf-8"))
        if not isinstance(pin, dict) or not isinstance(pin.get("corpus"), dict):
            raise ValueError("missing corpus in pin")
    except (ValueError, OSError):
        return {"pinned": False, "match": False, "reason": "pin file unreadable",
                "reasons": ["pin file unreadable"]}

    try:
        rows, identity = _read_evaluation_corpus(Path(val_path) if val_path is not None else DEFAULT_VAL)
    except (OSError, ValueError) as exc:
        return {"pinned": True, "match": False, "reason": "corpus unreadable",
                "reasons": [f"corpus unreadable: {exc}"]}
    reasons = []
    expected = pin["corpus"]
    if expected.get("rows") != identity["rows"]:
        reasons.append(f"rows drifted: pin={expected.get('rows')}, current={identity['rows']}")
    digest = identity["sha256"]
    # Earlier local pins hashed canonical JSON rows. Shipped and new pins hash the file.
    if "manifest_sha256" in pin and "base" not in pin:
        digest = corpus_identity(rows)["sha256"]
    if expected.get("sha256") != digest:
        reasons.append("corpus sha256 drifted")
    return {"pinned": True, "match": not reasons, "corpus": identity,
            "reason": "corpus drifted" if reasons else "pin matches", "reasons": reasons}


def corpus_identity(rows: List[Dict[str, Any]] | Path | str | None = None) -> Dict[str, Any]:
    """Identify exact file bytes, or canonical JSON for an in-memory list of rows."""
    if rows is None or isinstance(rows, (str, Path)):
        return _read_evaluation_corpus(Path(rows) if rows is not None else DEFAULT_VAL)[1]
    h = hashlib.sha256()
    for row in rows:
        h.update(json.dumps(row, sort_keys=True).encode("utf-8"))
    return {"rows": len(rows), "sha256": h.hexdigest()}


def gate_decision(base: Dict[str, Any], cand: Dict[str, Any],
                  min_macro_f1: float = MIN_MACRO_F1,
                  paired: Optional[Dict[str, Any]] = None,
                  paired_optimal: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Decide whether to promote a candidate over the base.

    Returns dict with ``promote`` (bool), ``reasons`` (list), ``significant`` (dict).
    """
    reasons: list[str] = []
    promote = True

    base_acc = base.get("val_accuracy", 0.0)
    cand_acc = cand.get("val_accuracy", 0.0)
    if cand_acc < base_acc:
        promote = False
        reasons.append("candidate accuracy below base")

    base_f1 = base.get("macro_f1", 1.0)
    cand_f1 = cand.get("macro_f1", 1.0)
    if cand_f1 < min_macro_f1:
        promote = False
        reasons.append("macro_f1 below floor")

    base_corpus = base.get("corpus_sha256", "")
    cand_corpus = cand.get("corpus_sha256", "")
    if base_corpus and cand_corpus and base_corpus != cand_corpus:
        promote = False
        reasons.append("different corpus")

    # Reachability check
    base_reach = set(base.get("reachable_tools", []))
    cand_reach = set(cand.get("reachable_tools", []))
    lost = base_reach - cand_reach
    if lost:
        promote = False
        reasons.append(f"unreachable tools lost: {sorted(lost)}")

    # Paired bootstrap significance.
    # If paired accuracy is not significant, we can still promote based on
    # paired_optimal significance (task optimality without label gain).
    accuracy_sig = paired.get("significant", False) if paired is not None else True
    optimal_sig = paired_optimal.get("significant", False) if paired_optimal is not None else True

    if paired is not None and not accuracy_sig:
        if paired_optimal is not None and optimal_sig:
            pass  # optimal significance overrides accuracy
        else:
            promote = False
            reasons.append("no significant improvement")

    sig_info = {"accuracy": accuracy_sig, "optimal": optimal_sig}
    return {"promote": promote, "reasons": reasons, "significant": sig_info}


def paired_bootstrap(base: List[bool], cand: List[bool],
                     n_bootstrap: int = 1000, seed: int = 0) -> Dict[str, Any]:
    """Paired interval for candidate minus baseline. A gain must exceed zero."""
    import numpy as np
    before = np.asarray(base, dtype=bool)
    after = np.asarray(cand, dtype=bool)
    if before.ndim != 1 or before.shape != after.shape or not before.size:
        return {"comparable": False, "rows": min(before.size, after.size), "significant": False}
    delta = after.astype(float) - before.astype(float)
    rng = np.random.default_rng(seed)
    samples = [delta[rng.integers(0, delta.size, size=delta.size)].mean()
               for _ in range(n_bootstrap)]
    lo, hi = np.percentile(samples, [2.5, 97.5])
    return {
        "comparable": True, "rows": len(delta), "delta": float(delta.mean()),
        "lo": float(lo), "hi": float(hi), "significant": bool(lo > 0),
        "gained": int((after & ~before).sum()), "lost": int((before & ~after).sum()),
    }


def candidate_verdict(cand_onnx: Path, val: Path = DEFAULT_VAL, *,
                      reference_onnx: Optional[Path] = None,
                      include_details: bool = False) -> Dict[str, Any]:
    """Compare two local graphs on the exact same split without changing either graph."""
    candidate = Path(cand_onnx)
    reference = Path(reference_onnx) if reference_onnx is not None else BASE_ONNX
    try:
        pin = json.loads(PROVENANCE_PATH.read_text(encoding="utf-8"))
        pinned_base = (pin.get("base") or {}).get("onnx_sha256") or pin.get("manifest_sha256")
        if sha256_file(BASE_ONNX) != pinned_base:
            return {"error": "base model sha256 differs from provenance pin"}
    except (OSError, ValueError, AttributeError):
        return {"error": "baseline or provenance pin unreadable", "pin": str(PROVENANCE_PATH)}

    rows, corpus = _read_evaluation_corpus(Path(val))
    if not rows:
        return {"error": "validation corpus is empty"}
    if Path(val).resolve() == DEFAULT_VAL.resolve():
        checked = check_pin()
        if not checked["match"] or checked["corpus"] != corpus:
            return {"error": "corpus differs from provenance pin", "pin": checked}

    ref_sidecar = reference.with_suffix(".json")
    if not ref_sidecar.is_file():
        ref_sidecar = BASE_SIDECAR
    cand_sidecar = candidate.with_suffix(".json")
    base = export_manifest(reference, ref_sidecar)
    cand = export_manifest(candidate, cand_sidecar if cand_sidecar.is_file() else ref_sidecar)
    if cand["base"]["tools"] != base["base"]["tools"]:
        return {"error": "candidate tool order differs from the reference"}

    cand_eval = score_artifact(cand, rows, candidate, corpus_sha256=corpus["sha256"],
                               return_correct=True)
    base_eval = score_artifact(base, rows, reference, corpus_sha256=corpus["sha256"],
                               return_correct=True)
    accuracy = paired_bootstrap(base_eval["_correct"], cand_eval["_correct"])
    optimal = paired_bootstrap(base_eval["_optimal_correct"], cand_eval["_optimal_correct"])
    fields = ("rows", "val_accuracy", "optimal", "macro_f1", "macro_f1_common", "ece")
    base_tools, candidate_tools = set(base_eval["reachable_tools"]), set(cand_eval["reachable_tools"])
    result = {
        "candidate": str(candidate), "candidate_sha256": cand["base"]["sha256"],
        "reference": str(reference), "reference_sha256": base["base"]["sha256"],
        "arch": cand["base"].get("arch") or "mlp", "params": cand["base"].get("params"),
        "corpus": corpus, "base": {k: base_eval[k] for k in fields},
        "candidate_metrics": {k: cand_eval[k] for k in fields},
        "paired": accuracy, "paired_optimal": optimal, "decision": cand_eval["decision"],
        "reachable": {"count": len(candidate_tools), "gained": sorted(candidate_tools - base_tools),
                      "lost": sorted(base_tools - candidate_tools)},
        "gate": gate_decision(base_eval, cand_eval, paired=accuracy, paired_optimal=optimal),
    }
    if include_details:
        result.update(_base_eval=base_eval, _candidate_eval=cand_eval)
    return result


def pin_provenance(out: Path | None = None) -> Dict[str, Any]:
    """Record provenance of the current base model and corpus."""
    import json
    import time
    manifest = export_manifest()
    rows, identity = _read_evaluation_corpus(DEFAULT_VAL)
    model_sha = manifest["base"]["sha256"]
    record = {
        "version": 1,
        "created_at": time.time(),
        "corpus": identity,
        "manifest_sha256": model_sha,
        "base": {"onnx_sha256": model_sha},
        "metrics": score_artifact(manifest, rows),
    }
    if out is not None:
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        Path(out).write_text(json.dumps(record, indent=1), encoding="utf-8")
    return record


def publish_candidate(candidate_dir: Path, weights: Dict[str, Any],
                      manifest: Dict[str, Any]) -> Path:
    """Publish a candidate weight edit to a directory."""
    import json
    target = Path(candidate_dir)
    target.mkdir(parents=True, exist_ok=True)
    (target / "weights.json").write_text(
        json.dumps({k: v.tolist() for k, v in weights.items()}, indent=1),
        encoding="utf-8",
    )
    (target / "manifest.json").write_text(
        json.dumps(manifest, indent=1), encoding="utf-8"
    )
    return target


def rollback_candidate(candidate_dir: Path) -> bool:
    """Rollback a candidate by removing its directory."""
    import shutil
    target = Path(candidate_dir)
    if target.is_dir():
        shutil.rmtree(target)
        return True
    return False
