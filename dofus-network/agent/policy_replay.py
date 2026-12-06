"""Score a saved snapshot or corpus feature row locally, without dispatching a tool.

    python -m agent.policy_replay path/to/snapshot.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import time
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np

from agent import consult_gate, features
from agent.calibration import HierarchicalLogOddsTracker
from agent.continuous_routing import sigmoid
from agent.local_policy import BUNDLED_MODEL, MAX_SNAPSHOT_BYTES, PolicyUnavailable, encode_snapshot, load_cpu_graph

# This legacy hidden-state export predates recording its own digest in its sidecars.
# The upstream fixture manifest pins this byte-for-byte source/companion pair.
BUNDLED_SHA = "c456f76e23f5d22e94e638f5bbfd1f9c210e76dc1d93f3ddabae77acc5d73b60"
BUNDLED_HIDDEN_SHA = "de484d104ee38380258f21574fb906ed64c74fdde8465379d4b5f55977759f8a"
BUNDLED_STACK_SHA = "2026fdd927254294d58e4d4a1b7dc4c1d46b017ecd8a03f46beac37ef992a493"


def apply_tool_bias(scores: list, tools: list, bias: Dict[str, float],
                    live_penalty: Optional[Dict[str, float]] = None) -> list:
    """Subtract fitted per-tool cost (and optional live penalty) from logits.

    Bias is in post-scale logit units (fitted on the exported graph's logits),
    so apply it directly to graph output. live_penalty is an online sliding-window
    penalty added on top for host-local latency/failure spikes.
    """
    if not bias and not live_penalty:
        return list(scores)
    out = list(scores)
    idx = {name: i for i, name in enumerate(tools)}
    for src in (bias, live_penalty or {}):
        for name, cost in src.items():
            i = idx.get(name)
            if i is not None and (src is not live_penalty or cost):
                out[i] = float(out[i]) - float(cost)
    return out


class ToolBiasTracker:
    """Online sliding-window per-tool latency/failure tracker.

    Produces a per-tool penalty dict for ``apply_tool_bias``. Window is time-based
    so penalties adapt to current host conditions.
    """

    def __init__(self, window_seconds: float = 300.0, latency_penalty_per_sec: float = 0.5,
                 failure_penalty: float = 1.0, max_penalty: float = 3.0) -> None:
        self.window_seconds = window_seconds
        self.latency_penalty_per_sec = latency_penalty_per_sec
        self.failure_penalty = failure_penalty
        self.max_penalty = max_penalty
        self._events: Dict[str, list] = {}

    def record(self, tool: str, latency_s: float, failed: bool) -> None:
        now = time.time()
        ev = self._events.setdefault(tool, [])
        ev.append((now, float(latency_s), bool(failed)))
        cutoff = now - self.window_seconds
        if ev and ev[0][0] < cutoff:
            self._events[tool] = [e for e in ev if e[0] >= cutoff]

    def live_penalty(self, tools: Optional[List[str]] = None) -> Dict[str, float]:
        now = time.time()
        cutoff = now - self.window_seconds
        out: Dict[str, float] = {}
        for name in (tools if tools is not None else list(self._events.keys())):
            recent = [e for e in self._events.get(name, []) if e[0] >= cutoff]
            if not recent:
                continue
            n = len(recent)
            penalty = ((sum(e[1] for e in recent) / n) * self.latency_penalty_per_sec
                       + (sum(1 for e in recent if e[2]) / n) * self.failure_penalty)
            if penalty > 0:
                out[name] = min(penalty, self.max_penalty)
        return out

    def reset(self, tool: Optional[str] = None) -> None:
        if tool is None:
            self._events.clear()
        else:
            self._events.pop(tool, None)


def _companion(path: Path, digest: str, legacy_sha: Optional[str] = None) -> dict:
    try:
        raw = path.read_bytes()
        data = json.loads(raw)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    if data.get("model_sha256") == digest:
        return data
    if "model_sha256" not in data and digest == BUNDLED_SHA and legacy_sha and hashlib.sha256(raw).hexdigest() == legacy_sha:
        return data
    return {}


class PolicyReplay:
    """Read-only inference and calibration on caller-supplied observations."""

    def __init__(self, model_path=None, stack_mode=None, tool_penalty=None):
        self.tracker = features.ObsTracker()
        self._init_replay(model_path, stack_mode, tool_penalty)

    def _init_replay(self, model_path, stack_mode, tool_penalty):
        self.replay_path = Path(model_path or os.environ.get("DOFUS_TOOL_POLICY_MODEL") or BUNDLED_MODEL)
        mode = stack_mode if stack_mode is not None else os.environ.get("DOFUS_STACK_MODE")
        self.stack_mode_source = "argument" if stack_mode is not None else "env" if mode else "default"
        self.stack_mode = (mode or "act").strip().lower()
        if self.stack_mode not in {"act", "shadow", "off"}:
            self.stack_mode, self.stack_mode_source = "act", "default"
        self._caller_bias = tool_penalty is not None
        self.tool_penalty = dict(tool_penalty or {})
        self.tool_bias_note = "caller-supplied costs" if self._caller_bias else "no fitted costs"
        self._model_loaded = False
        self.session = self.stack = self.foresight = None
        self.model_sha256 = self.steering = self.probe = None
        self.hidden_output = self.hidden_index = None
        self.last_probe = self.last_margin = self.last_value = self.last_deferral = self.last_stack = None
        self.last_ranking = []
        self.tools = []
        self.input_name, self.arch, self.history_steps = "features", "", 0
        self.bias_tracker = ToolBiasTracker()
        self.calibration_tracker = HierarchicalLogOddsTracker()

    def _load_sidecar_bias(self, metadata):
        if self._caller_bias:
            return
        block = metadata.get("tool_bias") or {}
        self.tool_penalty = {}
        self.tool_bias_note = "no fitted costs"
        if not isinstance(block, dict) or not block:
            return
        if block.get("units") != "post_scale":
            self.tool_bias_note = f"unsupported bias units {block.get('units')!r}"
            return
        fitted = block.get("bias")
        if isinstance(fitted, dict):
            self.tool_penalty = {tool: float(value) for tool, value in fitted.items()
                                 if tool in self.tools and type(value) in (int, float)
                                 and value and math.isfinite(value)}
            self.tool_bias_note = "fitted post-scale costs"

    def _ensure_replay_model(self):
        if self._model_loaded:
            return
        session, metadata, digest = load_cpu_graph(self.replay_path, allow_legacy=True)
        self.session, self.model_sha256 = session, digest
        self.expected_features = metadata["features"]
        self.tools = list(metadata["tools"])
        self.input_name = session.get_inputs()[0].name
        self.arch = metadata.get("arch", "mlp")
        outputs = [out.name for out in session.get_outputs()]
        self.logits_index = outputs.index("logits")
        self.value_index = outputs.index("value") if "value" in outputs else None
        self._gate = self._consult_gate()
        self.history_steps = metadata.get("history", {}).get("steps", 0)
        self._load_sidecar_bias(metadata)
        self._load_hidden_outputs()
        if self.stack_mode != "off":
            from agent.ensemble import ToolStack
            from agent.foresight import load as load_foresight
            folder = self.replay_path.parent
            spec = _companion(folder / "tool_stack.json", digest, BUNDLED_STACK_SHA)
            if spec:
                try:
                    self.stack = ToolStack(spec)
                    self.foresight = load_foresight(folder / "foresight_v1" / "foresight.json")
                except (TypeError, ValueError, KeyError, AttributeError):
                    self.stack = self.foresight = None
        self._model_loaded = True

    def _consult_gate(self):
        path = getattr(self, "replay_path", BUNDLED_MODEL).parent / "consult_gate.json"
        return consult_gate.load(path) if consult_gate.applies_to(self.model_sha256, self.arch, path=path) else None

    def _load_hidden_outputs(self):
        path = self.replay_path
        sae = _companion(path.with_stem(path.stem + "_sae").with_suffix(".json"), self.model_sha256)
        probe = _companion(path.with_stem(path.stem + "_probe").with_suffix(".json"), self.model_sha256)
        spec = sae or probe
        if not spec:
            return
        hidden_name = spec.get("hidden_output")
        hidden_sha = spec.get("hidden_model_sha256")
        if not hidden_sha and self.model_sha256 == BUNDLED_SHA:
            hidden_sha = BUNDLED_HIDDEN_SHA
        if not hidden_sha or not isinstance(hidden_name, str):
            return
        try:
            graph = path.with_stem(path.stem + "_hidden").read_bytes()
            if hashlib.sha256(graph).hexdigest() != hidden_sha:
                return
            import onnxruntime as ort
            opts = ort.SessionOptions()
            opts.intra_op_num_threads = opts.inter_op_num_threads = 1
            session = ort.InferenceSession(graph, sess_options=opts, providers=["CPUExecutionProvider"])
            outputs = [out.name for out in session.get_outputs()]
            index = outputs.index(hidden_name)
            base_outputs = [out.name for out in self.session.get_outputs()]
            if outputs[:len(base_outputs)] != base_outputs or index < len(base_outputs):
                return
        except (OSError, ValueError, RuntimeError):
            return
        self.session, self.hidden_output, self.hidden_index = session, hidden_name, index
        self.steering = sae.get("steering") if sae.get("tools") == self.tools else None
        self.probe = probe if probe.get("hidden_output") == hidden_name else None

    def _apply_activation_steering(self, logits, hidden, state):
        block = getattr(self, "steering", None)
        if not block or hidden is None:
            return logits
        try:
            mask = block["mask"]
            index = int(mask["feature"])
            if not 0 <= index < len(state) or state[index] < float(mask["threshold"]):
                return logits
            direction = np.asarray(block["d_off_map"], dtype=np.float32)
            weight = np.asarray(block["w_out"], dtype=np.float32)
            if direction.shape != np.shape(hidden) or weight.shape != (len(logits), len(hidden)):
                return logits
            projection = max(0.0, float(hidden @ direction))
            adjustment = float(block["alpha"]) * projection * ((weight @ direction) * float(block["logit_scale"]))
            return logits - adjustment if np.isfinite(adjustment).all() else logits
        except (TypeError, ValueError, KeyError, OverflowError):
            return logits

    def _apply_transition_probe(self, logits, hidden):
        block = getattr(self, "probe", None)
        self.last_probe = None
        if not block or hidden is None:
            return logits
        try:
            weights, mean, std = [np.asarray(block[key], dtype=np.float64) for key in ("w", "mean", "std")]
            if any(v.shape != np.shape(hidden) for v in (weights, mean, std)) or not (std > 0).all():
                return logits
            z = float(((hidden - mean) / std) @ weights + float(block["b"]))
            tau, penalty = float(block["tau"]), float(block["penalty"])
            if not all(math.isfinite(v) for v in (z, tau, penalty)) or not 0 <= tau <= 1 or penalty < 0:
                return logits
            score = float(sigmoid(z))
            enabled = block.get("enabled") is True
            self.last_probe = {"score": score, "tau": tau, "enabled": enabled}
            if enabled and score < tau:
                exempt = set(block["read_only_tools"])
                return logits - np.asarray([0 if tool in exempt else penalty for tool in self.tools])
        except (TypeError, ValueError, KeyError, OverflowError):
            self.last_probe = None
        return logits

    def _stack_choice(self, x, logits, streak=None):
        self.last_stack = None
        if self.stack_mode == "off" or self.stack is None or self.foresight is None:
            return None
        cells = {row["tool"]: row for row in self.foresight.rank(x[:self.foresight.width], self.tools)}
        context = self.stack.context(x) if hasattr(self.stack, "context") else None
        ranked = self.stack.rank(logits, cells, self.tools, context=context)
        if not ranked:
            return None
        first = ranked[0]["tool"]
        streak = self.tracker.streak if streak is None else streak
        posterior = self.calibration_tracker
        floor = max(0.05, min(0.25, posterior.global_base_rate() * 0.5))
        costs = self.bias_tracker.live_penalty(self.tools)
        progress = {row["tool"]: posterior.recalibrate_prob(row["tool"], cells[row["tool"]]["move_prob"])
                    for row in ranked}
        inert = max(progress.values()) < floor
        chosen = ranked[0]
        if inert:
            chosen = {"tool": "state.snapshot"}
        elif streak > 0:
            def expected_progress(row):
                tool = row["tool"]
                discount = 1.0 + streak if tool == first else 1.0
                return progress[tool] / ((1.0 + costs.get(tool, 0.0)) * discount)
            eligible = [row for row in ranked if row["tool"] == first or progress[row["tool"]] >= floor]
            chosen = max(eligible, key=expected_progress)
        self.last_stack = {"tool": chosen["tool"], "scores": ranked,
                           "preempted": chosen["tool"] != first, "all_inert": inert}
        return chosen

    def _score_vector(self, vector, streak, last_tool):
        arr = np.asarray(vector, dtype=np.float32)
        if arr.shape != (self.expected_features,) or not np.isfinite(arr).all():
            raise ValueError(f"Expected {self.expected_features} finite input features.")
        outputs = self.session.run(None, {self.input_name: arr[None, :]})
        logits = np.asarray(outputs[getattr(self, "logits_index", 0)][0], dtype=np.float32)
        if logits.shape != (len(self.tools),) or not np.isfinite(logits).all():
            raise PolicyUnavailable("The CPU graph returned invalid tool scores.")
        self.last_value = None
        value_index = getattr(self, "value_index", 1 if len(outputs) > 1 else None)
        if value_index is not None:
            value = np.asarray(outputs[value_index])
            if value.size != 1 or not np.isfinite(value).all():
                raise PolicyUnavailable("The CPU graph returned an invalid value prediction.")
            self.last_value = float(sigmoid(value.item()))
        hidden_index = getattr(self, "hidden_index", None)
        hidden = outputs[hidden_index][0] if hidden_index is not None else None
        adjusted = self._apply_activation_steering(logits, hidden, arr)
        adjusted = self._apply_transition_probe(adjusted, hidden)
        scores = apply_tool_bias(adjusted, self.tools, self.tool_penalty, self.bias_tracker.live_penalty(self.tools))
        self.last_ranking = sorted(({"tool": tool, "score": float(score)} for tool, score in zip(self.tools, scores)
                                    if not (streak and tool == last_tool)),
                                   key=lambda row: row["score"], reverse=True)
        self.last_margin = consult_gate.margin(logits)
        self.last_deferral = None
        stacked = self._stack_choice(arr, logits, streak)
        self.deferral_reason = None
        if not hasattr(self, "_gate"):
            self._gate = self._consult_gate()
        gate = self._gate
        if streak >= 2:
            self.deferral_reason = "repeated_failure"
        elif self.last_value is not None and self.last_value < 0.25:
            self.deferral_reason = "low_value"
        elif gate and consult_gate.should_defer(gap=self.last_margin, gate=gate):
            self.deferral_reason = "calibrated_margin"
        if self.deferral_reason:
            self.last_deferral = self.last_margin
            return None
        if stacked and self.stack.active and self.stack_mode == "act":
            return stacked["tool"]
        return self.last_ranking[0]["tool"] if self.last_ranking else None

    def _choose_tool(self, quest, step_idx, obj, obs):
        """Compatibility interface used by saved-state evaluation scripts."""
        self._ensure_replay_model()
        context = self.tracker.ctx()
        args = (obj, quest.get("level_min", 1), step_idx, obs, context)
        vector = (features.objective_features_history(*args, self.tracker.records())
                  if self.history_steps else features.objective_features(*args))
        streak = getattr(self.tracker, "streak", context.get("streak", 0))
        return self._score_vector(vector, streak, getattr(self.tracker, "last_tool", context.get("last_tool")))

    def score_snapshot(self, snapshot: dict) -> dict:
        """Audit a saved snapshot or an encoded validation row without executing a prediction."""
        if not isinstance(snapshot, dict):
            raise ValueError("Expected one JSON object.")
        self._ensure_replay_model()
        if "x" in snapshot:
            vector = snapshot["x"]
            if not isinstance(vector, list) or not all(type(v) in (int, float) for v in vector):
                raise ValueError("x must be an array of numeric model features.")
        else:
            vector = encode_snapshot(snapshot)
            if self.expected_features == features.FEATURE_COUNT:
                vector = vector[:features.FEATURE_COUNT]
        input_width = len(vector)
        # A single legacy row carries no episode context. Use any supplied past
        # records, or the training encoder's empty window for a stand-alone row.
        if input_width == features.FEATURE_COUNT and self.expected_features == features.feature_count_history():
            history = snapshot.get("history", [])
            if not isinstance(history, list) or any(not isinstance(item, dict)
                    or not isinstance(item.get("tool"), str) or type(item.get("ok")) is not bool
                    for item in history[-features.HISTORY_STEPS:]):
                raise ValueError("Each history entry needs a tool name and boolean ok result.")
            vector = [*vector, *features.history_tokens(history)]
        context = snapshot.get("context", {})
        if not isinstance(context, dict) or type(context.get("streak", 0)) is not int or context.get("streak", 0) < 0:
            raise ValueError("context.streak must be a nonnegative integer.")
        choice = self._score_vector(vector, context.get("streak", 0), context.get("last_tool"))
        return {"model_sha256": self.model_sha256, "provider": "CPUExecutionProvider",
                "input_features": input_width, "model_features": self.expected_features,
                "choice": choice, "deferred": self.deferral_reason is not None, "deferral_reason": self.deferral_reason,
                "margin": self.last_margin,
                "value": self.last_value, "probe": self.last_probe, "stack": self.last_stack,
                "score_kind": "adjusted_logit", "ranking": self.last_ranking}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Audit saved snapshots or saved feature rows on the local CPU.")
    parser.add_argument("snapshot", type=Path)
    args = parser.parse_args(argv)
    try:
        with args.snapshot.open("rb") as source:
            raw = source.read(MAX_SNAPSHOT_BYTES + 1)
        if len(raw) > MAX_SNAPSHOT_BYTES:
            raise ValueError("The snapshot exceeds 8 MiB.")
        report = PolicyReplay().score_snapshot(json.loads(raw))
    except (OSError, ValueError, TypeError, PolicyUnavailable) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1
    print(json.dumps({"ok": True, **report}, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
