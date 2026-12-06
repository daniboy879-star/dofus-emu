"""Read-only CPU inference for a saved quest snapshot using the trained policy."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import threading

from agent import features
from agent.observe import flatten, recorded_objective


BUNDLED_MODEL = Path(__file__).resolve().parents[1] / "models" / "tool_policy.onnx"
MAX_SNAPSHOT_BYTES = 8 * 1024 * 1024
EXAMPLE = {
    "objective": {"type_id": 4, "map_id": 120},
    "state": {"map_id": 120, "level": 20, "inventory": {}},
    "quest_level": 20,
    "step_index": 0,
    "history": [],
}


class PolicyUnavailable(RuntimeError):
    """The local model, its label file, or the CPU runtime cannot be used."""


def encode_snapshot(snapshot: dict) -> list[float]:
    if not isinstance(snapshot, dict):
        raise ValueError("The snapshot must be a JSON object.")
    if "state" not in snapshot and "objective" not in snapshot:
        observation = snapshot.get("obs", snapshot)
        if not isinstance(observation, dict):
            raise ValueError("The recorded observation must be a JSON object.")
        objective, level = recorded_objective(observation)
        if objective is None:
            raise ValueError("The snapshot needs an objective and state, or a recording with a current or ready objective.")
        snapshot = {"objective": objective, "state": observation,
                    "quest_level": level, "step_index": objective.get("step") or 0}
    objective = snapshot.get("objective")
    state = snapshot.get("state")
    if not isinstance(objective, dict) or not isinstance(state, dict):
        raise ValueError("The snapshot needs an objective object and a state object.")
    context = snapshot.get("context", {})
    history = snapshot.get("history", [])
    if not isinstance(context, dict) or not isinstance(history, list):
        raise ValueError("Use an object for context and an array for history.")
    for row in history[-features.HISTORY_STEPS:]:
        if (not isinstance(row, dict) or not isinstance(row.get("tool"), str)
                or type(row.get("ok")) is not bool
                or not isinstance(row.get("err", "none"), str)):
            raise ValueError("Each history entry needs a tool name and a boolean ok result.")
    if "inventory" in state and not isinstance(state["inventory"], dict):
        raise ValueError("state.inventory must be an object containing item counts.")
    try:
        state = flatten(state)
    except TypeError as exc:
        raise ValueError("The recorded inventory contains an invalid item ID.") from exc
    quest_level, step_index = snapshot.get("quest_level", 1), snapshot.get("step_index", 0)
    for number in (quest_level, step_index, context.get("streak", 0), *(
            state.get(key, 0) for key in ("level", "objectives_completed", "quests_completed",
                                          "inventory_capacity", "kamas"))):
        if type(number) is not int or number < 0:
            raise ValueError("Quest levels, step indices and state counters must be nonnegative integers.")
    try:
        vector = features.objective_features_history(
            objective, quest_level, step_index, state, context, history)
    except (ValueError, TypeError, AttributeError, OverflowError) as exc:
        raise ValueError("The snapshot contains invalid objective, state or context fields.") from exc
    if not all(math.isfinite(value) for value in vector):
        raise ValueError("The snapshot produces non-finite model inputs.")
    return vector


def load_cpu_graph(path: Path, *, allow_legacy: bool = False):
    """Load a local CPU policy, validating its input and output against its label file."""
    try:
        import onnxruntime as ort
    except (ImportError, OSError) as exc:
        raise PolicyUnavailable("Install the CPU inference dependencies (numpy and onnxruntime) "
                                "in the Python interpreter running this preview.") from exc
    try:
        graph = path.read_bytes()
        metadata = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PolicyUnavailable("The local policy needs both its ONNX file and matching JSON label file.") from exc
    if not isinstance(metadata, dict):
        raise PolicyUnavailable("The policy label file must be a JSON object.")
    labels = metadata.get("tools")
    width = metadata.get("features")
    arch = metadata.get("arch", "mlp")
    valid_labels = (isinstance(labels, list) and labels
                    and all(isinstance(name, str) and name in features.LEARNED_TOOLS for name in labels)
                    and len(set(labels)) == len(labels))
    dedicated = (arch == "dedicated-v1" and width == features.feature_count_history()
                 and valid_labels and set(labels) == set(features.LEARNED_TOOLS))
    legacy = allow_legacy and arch == "mlp" and width == features.FEATURE_COUNT and valid_labels
    if not (dedicated or legacy):
        raise PolicyUnavailable("The model metadata is incompatible with the local feature and tool schema.")
    try:
        options = ort.SessionOptions()
        options.intra_op_num_threads = options.inter_op_num_threads = 1
        session = ort.InferenceSession(graph, sess_options=options, providers=["CPUExecutionProvider"])
    except Exception as exc:
        raise PolicyUnavailable("ONNX Runtime could not open the local CPU model.") from exc
    inputs = session.get_inputs()
    logits = next((out for out in session.get_outputs() if out.name == "logits"), None)
    if (session.get_providers() != ["CPUExecutionProvider"] or len(inputs) != 1
            or inputs[0].type != "tensor(float)" or len(inputs[0].shape) != 2
            or inputs[0].shape[1] != width or logits is None or logits.type != "tensor(float)"
            or len(logits.shape) != 2 or logits.shape[1] != len(labels)):
        raise PolicyUnavailable("The ONNX graph and its declared input or output dimensions do not match.")
    return session, metadata, hashlib.sha256(graph).hexdigest()


class LocalPolicy:
    """One lazy CPU session per preview service and no executor or recorder."""

    def __init__(self, model_path: Path | None = None):
        self.path = model_path or Path(os.environ.get("DOFUS_TOOL_POLICY_MODEL") or BUNDLED_MODEL)
        self._lock = threading.Lock()
        self._session = None
        self._tools: list[str] = []
        self._digest = ""

    def _load(self):
        with self._lock:
            if self._session is None:
                self._session, metadata, self._digest = load_cpu_graph(self.path)
                self._tools = metadata["tools"]
            return self._session

    def preview(self, snapshot: dict) -> dict:
        vector = encode_snapshot(snapshot)
        session = self._load()
        import numpy as np
        try:
            output, = session.run(["logits"], {session.get_inputs()[0].name: np.asarray([vector], dtype=np.float32)})
            if output.shape != (1, len(self._tools)) or not np.isfinite(output).all():
                raise ValueError("invalid output")
        except Exception as exc:
            raise PolicyUnavailable("The CPU model could not produce a finite score for every tool.") from exc
        logits = output[0].tolist()
        maximum = max(logits)
        weights = [math.exp(score - maximum) for score in logits]
        total = sum(weights)
        ranked = sorted(range(len(weights)), key=weights.__getitem__, reverse=True)[:3]
        return {
            "ok": True, "model": self.path.stem, "model_sha256": self._digest,
            "provider": "CPUExecutionProvider", "features": len(vector), "score_kind": "softmax",
            "predictions": [{"tool": self._tools[index], "score": weights[index] / total}
                            for index in ranked],
        }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Run a trained CPU policy on a local JSON snapshot.")
    choices = parser.add_mutually_exclusive_group(required=True)
    choices.add_argument("--preview", type=Path, metavar="FILE", help="read the snapshot from this file")
    choices.add_argument("--preview-example", action="store_true", help="use an included fictional snapshot")
    args = parser.parse_args(argv)
    try:
        snapshot = EXAMPLE
        if args.preview:
            with args.preview.open("rb") as source:
                raw = source.read(MAX_SNAPSHOT_BYTES + 1)
            if len(raw) > MAX_SNAPSHOT_BYTES:
                raise ValueError("The snapshot exceeds 8 MiB.")
            snapshot = json.loads(raw)
        result = LocalPolicy().preview(snapshot)
    except (OSError, ValueError, RecursionError, PolicyUnavailable) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1
    print(json.dumps(result, allow_nan=False))
    return 0
