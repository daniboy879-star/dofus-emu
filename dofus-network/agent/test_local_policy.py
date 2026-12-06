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
from agent.local_policy import BUNDLED_MODEL, EXAMPLE, LocalPolicy, PolicyUnavailable, encode_snapshot


CPU_INSTALLED = importlib.util.find_spec("onnxruntime") is not None
ROOT = BUNDLED_MODEL.parents[1]


class LocalPolicyTests(unittest.TestCase):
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
