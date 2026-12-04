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

Measured faithfulness of the pure replay forward pass against onnxruntime:
agreement 1.0, max logit difference 6.0e-06 on all 3,719 val rows
(models/weight_edits_onnx_agreement.json). The graph is MatMul->Add->GELU
twice, then MatMul->Add; the replay below is that graph, in float64.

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
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def model_by_sha(prefix: str, root: Optional[Path] = None) -> Optional[Path]:
    """The artifact whose sha256 starts with `prefix`, or None.

    A floor, a baseline and a promotion bar are all properties of *one* artifact.
    Every one of them records the sha it was measured on, and an artifact that is
    replaced stops matching -- which is the whole point. This turns that sha back
    into a file so a check can re-derive the number instead of quoting it, and so
    "the model this was measured on" is a claim that can be answered.

    The retired artifacts live in `models/backups/` under their own sha prefix, so
    the search covers both the installed path and the backups.
    """
    key = str(prefix or "").strip().lower()
    if len(key) < 8:
        return None
    base = Path(root or MODELS_DIR)
    for folder in (base, base / "backups"):
        if not folder.is_dir():
            continue
        for candidate in sorted(folder.glob("*.onnx")):
            try:
                if sha256_file(candidate).startswith(key):
                    return candidate
            except OSError:
                continue
    return None


def load_sidecar(path: Path = BASE_SIDECAR) -> Dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def feature_names() -> List[str]:
    try:
        from agent.features import FEATURE_NAMES
        return list(FEATURE_NAMES)
    except Exception:
        return []


def feature_names_for(width: Optional[int]) -> List[str]:
    """Names for an artifact of this width, not for the 42-wide head.

    `feature_names()` describes the base featuriser. Reporting those 42 names for a
    266-wide input would label two thirds of the vector as nothing, and an inventory
    that cannot say what the model reads is not an inventory.
    """
    names = feature_names()
    if not width or width <= len(names):
        return names[:width] if width else names
    return names + ["history_%d" % i for i in range(width - len(names))]


def onnx_tensor_shapes(path: Path) -> List[Tuple[str, Tuple[int, ...]]]:
    import onnx
    model = onnx.load(str(path))
    return [(t.name, tuple(t.dims)) for t in model.graph.initializer]


def inventory(onnx_path: Path = BASE_ONNX, sidecar_path: Path = BASE_SIDECAR) -> Dict[str, Any]:
    """Phase 0: what exactly is the base head we would edit?"""
    onnx_path, sidecar_path = Path(onnx_path), Path(sidecar_path)
    sidecar = load_sidecar(sidecar_path) if sidecar_path.is_file() else {}
    tensors = onnx_tensor_shapes(onnx_path)
    params = sum(math.prod(shape) for _name, shape in tensors)
    return {
        "onnx": str(onnx_path),
        "sha256": sha256_file(onnx_path) if onnx_path.is_file() else None,
        "sidecar": str(sidecar_path),
        "sidecar_sha256": sha256_file(sidecar_path) if sidecar_path.is_file() else None,
        "report_sha256": sha256_file(BASE_REPORT) if BASE_REPORT.is_file() else None,
        "params": params,
        "sidecar_params": sidecar.get("params"),
        "features": sidecar.get("features"),
        "tools": sidecar.get("tools") or [],
        "hidden": sidecar.get("hidden"),
        "depth": sidecar.get("depth"),
        "arch": sidecar.get("arch") or "mlp",
        "feature_names": feature_names_for(sidecar.get("features")),
        "tensors": [{"name": name, "shape": list(shape)} for name, shape in tensors],
        "params_match_sidecar": params == sidecar.get("params"),
    }


def export_manifest(onnx_path: Path = BASE_ONNX, sidecar_path: Path = BASE_SIDECAR) -> Dict[str, Any]:
    import onnx
    from onnx import numpy_helper
    onnx_path, sidecar_path = Path(onnx_path), Path(sidecar_path)
    model = onnx.load(str(onnx_path))
    tensors = []
    for tensor in model.graph.initializer:
        array = numpy_helper.to_array(tensor)
        tensors.append({"name": tensor.name, "shape": [int(d) for d in array.shape],
                        "dtype": str(array.dtype), "values": array.tolist()})
    sidecar = load_sidecar(sidecar_path) if sidecar_path.is_file() else {}
    return {
        "kind": MANIFEST_KIND,
        "version": MANIFEST_VERSION,
        "base": {
            "onnx": onnx_path.name,
            "sha256": sha256_file(onnx_path),
            "sidecar": sidecar_path.name,
            "sidecar_sha256": sha256_file(sidecar_path),
            "params": sum(math.prod(t["shape"]) for t in tensors),
            "features": sidecar.get("features"),
            "tools": sidecar.get("tools") or [],
            "arch": sidecar.get("arch") or "mlp",
            "history": sidecar.get("history"),
            "feature_names": feature_names_for(sidecar.get("features")),
            "input": model.graph.input[0].name if model.graph.input else "features",
            "output": model.graph.output[0].name if model.graph.output else "logits",
            "node_types": [node.op_type for node in model.graph.node],
        },
        "tensors": tensors,
    }


def manifest_weights(manifest: Dict[str, Any]) -> Dict[str, Any]:
    return {t["name"]: t["values"] for t in manifest["tensors"]}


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
    problems: List[str] = []
    if manifest.get("kind") != MANIFEST_KIND:
        problems.append("kind is not %r" % MANIFEST_KIND)
    base = manifest.get("base") or {}
    shapes = {t["name"]: tuple(t["shape"]) for t in manifest.get("tensors") or []}
    weights = [n for n in shapes if n.endswith(".weight")]
    biases = [n for n in shapes if n.endswith(".bias")]
    if len(weights) != len(biases):
        problems.append("%d weight tensors vs %d biases" % (len(weights), len(biases)))
    tools, features = base.get("tools") or [], base.get("features")
    # The dense-stack shape checks describe an MLP: first matrix consumes the
    # features, last matrix emits the tools. A recurrent policy has neither, so
    # applying them would report a shape error for a correct graph. Its width is
    # checked against the graph input instead.
    if (base.get("arch") or "mlp") == "mlp":
        for name in weights:
            if len(shapes[name]) != 2:
                problems.append("%s is not a matrix: %s" % (name, shapes[name]))
        if weights:
            ordered = sorted(weights)
            first, last = ordered[0], ordered[-1]
            if features and shapes[first][1] != features:
                problems.append("first weight in=%d, sidecar features=%d" % (shapes[first][1], features))
            if tools and shapes[last][0] != len(tools):
                problems.append("last weight out=%d, tools=%d" % (shapes[last][0], len(tools)))
    elif features:
        import onnx as _onnx
        graph = _onnx.load(str(BASE_ONNX)).graph
        dims = graph.input[0].type.tensor_type.shape.dim
        width = int(dims[-1].dim_value) if dims and dims[-1].dim_value else 0
        if width and width != int(features):
            problems.append("graph input is %d wide, sidecar features=%d" % (width, int(features)))
    for tensor in manifest.get("tensors") or []:
        flat = _flatten(tensor["values"])
        if len(flat) != math.prod(tensor["shape"]):
            problems.append("%s holds %d values, shape says %d" % (tensor["name"], len(flat), math.prod(tensor["shape"])))
        if not all(math.isfinite(v) for v in flat):
            problems.append("%s holds a non-finite value" % tensor["name"])
    return problems


def _top_indices(row: Sequence[float], names: Sequence[str], k: int = 5) -> List[Dict[str, Any]]:
    order = sorted(range(len(row)), key=lambda i: -abs(row[i]))[:k]
    return [{"name": names[i], "weight": round(float(row[i]), 6)} for i in order if abs(row[i]) > 1e-9]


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
            unit: Dict[str, Any] = {"unit": j, "top_inputs": _top_indices(row, in_names, top_k)}
            if acts and name in acts:
                unit["mean_abs_activation"] = round(float(acts[name][j]), 6)
            units.append(unit)
        layers.append({"tensor": name, "units": units, "outputs": list(out_names)})
    return {"kind": "unit-manifest", "feature_names": list(feats), "tools": list(tools), "layers": layers}


def forward(weights: Dict[str, Any], x) -> Any:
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
