"""Exercise the same CPU model and embedded-Python script used by the desktop."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from agent import features
from agent.local_policy import (BUNDLED_MODEL, EXAMPLE, LocalPolicy, PolicyUnavailable,
                                encode_snapshot, load_cpu_graph)
from agent.observe import flatten


CPU_INSTALLED = importlib.util.find_spec("onnxruntime") is not None
ROOT = BUNDLED_MODEL.parents[1]


class LocalPolicyTests(unittest.TestCase):
    def test_recorded_observation_uses_the_same_map_inventory_and_step_as_training(self):
        objective = {"type_id": 3, "map_id": 120, "params": {"parameter1": 42}, "step": 2}
        state = {"current_objective": objective, "position": {"map_id": 120},
                 "character": {"level": 20}, "quests_active": [{"level": 15}],
                 "inventory": {"items": [{"gid": 42, "qty": 3}]}}
        expected = features.objective_features_history(objective, 15, 2, flatten(state), {}, [])
        for snapshot in (state, {"obs": state}, dict(state, current_objective=None,
                                                     ready_objectives=[objective])):
            self.assertEqual(encode_snapshot(snapshot), expected)
        self.assertEqual(expected[features.FEATURE_NAMES.index("has_needed")], 1.0)
        self.assertEqual(expected[features.FEATURE_NAMES.index("on_target")], 1.0)
        with self.assertRaisesRegex(ValueError, "current or ready objective"):
            encode_snapshot({"obs": {"position": {"map_id": 120}}})

    def test_replay_row_uses_a_complete_objective_state_pair_or_the_recorded_observation(self):
        objective = {"type_id": 3, "step": 4}
        obs = {"ready_objectives": [objective], "position": {"map_id": 42}}
        expected = features.objective_features_history(objective, 0, 4, flatten(obs), {}, [])
        for metadata in ({"objective": {"type_id": 1}}, {"state": {"level": 20}},
                         {"objective": 7, "state": {}}, {"objective": {}, "state": "waiting"}):
            with self.subTest(metadata=metadata):
                self.assertEqual(encode_snapshot({"obs": obs, **metadata}), expected)
        self.assertEqual(encode_snapshot(dict(EXAMPLE, obs=obs)), encode_snapshot(EXAMPLE))

    def test_recordings_preserve_and_validate_explicit_model_inputs(self):
        objective = {"type_id": 3, "step": 4}
        obs = {"current_objective": objective, "quests_active": [{"level": 18}]}
        inputs = {"quest_level": 0, "step_index": 0, "context": {"streak": 2, "last_ok": False},
                  "history": [{"tool": "nav.goto", "ok": False}]}
        for row in ({"obs": obs}, obs):
            with self.subTest(wrapped="obs" in row):
                expected = features.objective_features_history(
                    objective, 0, 0, flatten(obs), inputs["context"], inputs["history"])
                self.assertEqual(encode_snapshot({**row, **inputs}), expected)
                for invalid in ({"context": []}, {"history": [{}]}, {"quest_level": None}, {"step_index": -1}):
                    with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                        encode_snapshot({**row, **invalid})

    def test_snapshot_uses_the_training_encoder_including_history(self):
        history = [{"tool": "state.snapshot", "ok": True}]
        snapshot = dict(EXAMPLE, history=history)
        row = encode_snapshot(snapshot)
        self.assertEqual(row, features.objective_features_history(
            EXAMPLE["objective"], 20, 0, EXAMPLE["state"], {}, history))
        self.assertEqual(len(row), 266)
        self.assertNotEqual(row, encode_snapshot(EXAMPLE))

    def test_bad_input_and_missing_runtime_are_explicit(self):
        for snapshot in ({}, dict(EXAMPLE, history=[1]), dict(EXAMPLE, state={"inventory": []}),
                         dict(EXAMPLE, quest_level=float("nan"))):
            with self.subTest(snapshot=snapshot), self.assertRaises(ValueError):
                LocalPolicy().preview(snapshot)
        with patch.dict(sys.modules, {"onnxruntime": None}), self.assertRaisesRegex(
                PolicyUnavailable, "onnxruntime"):
            LocalPolicy().preview(EXAMPLE)

    @unittest.skipUnless(CPU_INSTALLED, "install the CPU inference dependencies")
    def test_real_desktop_entry_point_ranks_deterministically_and_does_not_write(self):
        import numpy as np

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            profile = root / "user data"
            source = root / "saved snapshot.json"
            source.write_text(json.dumps(EXAMPLE), encoding="utf-8")
            env = dict(os.environ, DOFUS_APP_DATA_ROOT=str(profile))
            env.pop("DOFUS_TOOL_POLICY_MODEL", None)

            def run(*args):
                proc = subprocess.run([sys.executable, str(ROOT / "run_brain.py"), *args],
                                      cwd=root, env=env, text=True, capture_output=True, timeout=20)
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                return json.loads(proc.stdout)

            first = run("--preview", str(source))
            self.assertEqual(first, run("--preview-example"))
            recorded = {"current_objective": dict(EXAMPLE["objective"], step=0),
                        "position": {"map_id": 120}, "character": {"level": 20},
                        "quests_active": [], "inventory": {}}
            inputs = {"history": [{"tool": "nav.goto", "ok": False}], "context": {"streak": 2},
                      "quest_level": 5, "step_index": 3}
            source.write_text(json.dumps({"obs": recorded, "objective": "quest objective", **inputs}),
                              encoding="utf-8")
            from_recording = run("--preview", str(source))
            vector = features.objective_features_history(
                recorded["current_objective"], inputs["quest_level"], inputs["step_index"],
                flatten(recorded), inputs["context"], inputs["history"])
            session, metadata, _ = load_cpu_graph(BUNDLED_MODEL)
            feed = {session.get_inputs()[0].name: np.array([vector], dtype=np.float32)}
            logits = session.run(["logits"], feed)[0][0]
            weights = np.exp(logits.astype(float) - logits.max())
            probabilities = weights / weights.sum()
            top = np.argsort(-probabilities, kind="stable")[:3]
            self.assertEqual([row["tool"] for row in from_recording["predictions"]],
                             [metadata["tools"][i] for i in top])
            np.testing.assert_allclose([row["score"] for row in from_recording["predictions"]],
                                       probabilities[top])
            source.write_text(json.dumps({**EXAMPLE, **inputs}), encoding="utf-8")
            self.assertEqual(from_recording, run("--preview", str(source)))
            self.assertEqual(first["model_sha256"], hashlib.sha256(BUNDLED_MODEL.read_bytes()).hexdigest())
            self.assertEqual(first["provider"], "CPUExecutionProvider")
            self.assertEqual(first["features"], 266)
            self.assertEqual([x["tool"] for x in first["predictions"]],
                             ["nav.goto", "fight.join", "state.snapshot"])
            self.assertAlmostEqual(first["predictions"][0]["score"], 0.9430, places=3)
            second = dict(EXAMPLE, objective={"type_id": 1, "params": {"parameter0": 1}})
            source.write_text(json.dumps(second), encoding="utf-8")
            self.assertEqual(run("--preview", str(source))["predictions"][0]["tool"], "quest.advance")
            self.assertFalse(profile.exists())

    @unittest.skipUnless(CPU_INSTALLED, "install the CPU inference dependencies")
    def test_incompatible_local_retraining_sidecar_is_reported(self):
        with tempfile.TemporaryDirectory() as directory:
            model = Path(directory) / "sao-policy.onnx"
            with self.assertRaisesRegex(PolicyUnavailable, "matching JSON"):
                LocalPolicy(model).preview(EXAMPLE)
            model.write_bytes(BUNDLED_MODEL.read_bytes())
            sidecar = json.loads(BUNDLED_MODEL.with_suffix(".json").read_text(encoding="utf-8"))
            sidecar["features"] = 42
            model.with_suffix(".json").write_text(json.dumps(sidecar), encoding="utf-8")
            with self.assertRaisesRegex(PolicyUnavailable, "incompatible"):
                LocalPolicy(model).preview(EXAMPLE)
