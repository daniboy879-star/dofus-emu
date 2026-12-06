"""Exercise the desktop entry point with a private profile and loopback only."""
import importlib.util
import json
import os
from pathlib import Path
import queue
import re
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request


ROOT = Path(__file__).resolve().parents[1]


class LocalObservationTests(unittest.TestCase):
    def test_recording_from_desktop_entry_point_survives_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            profile = Path(directory)
            env = dict(os.environ, DOFUS_APP_DATA_ROOT=directory, DOFUS_RUN_TOKEN="test-local")
            env.pop("DOFUS_TRAJECTORIES_DIR", None)
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            for number in (1, 2):
                # Use port 0 so simultaneous test jobs can never claim the same port.
                args = [sys.executable, str(ROOT / "run_brain.py"), "--port", "0"]
                if number == 2:
                    args.append("--observations-only")
                proc = subprocess.Popen(
                    args, cwd=ROOT, env=env, text=True, encoding="utf-8",
                    stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
                ports = queue.Queue()

                def read_port():
                    for line in proc.stderr:
                        match = re.search(r"listening on http://127\.0\.0\.1:(\d+)", line)
                        if match:
                            ports.put(int(match[1]))
                    ports.put(None)

                reader = threading.Thread(target=read_port, daemon=True)
                reader.start()
                try:
                    port = ports.get(timeout=25)
                    self.assertIsNotNone(port, "the service exited before binding a loopback port")

                    def request(path, payload=None, token="test-local"):
                        req = urllib.request.Request(f"http://127.0.0.1:{port}" + path,
                            data=None if payload is None else json.dumps(payload).encode(),
                            headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
                        with opener.open(req, timeout=4) as response:
                            return json.load(response)

                    health = request("/agent/health")
                    self.assertTrue(health["observation_only"])
                    self.assertEqual(health["local_preview"], "/agent/preview")
                    brain_health = request("/brain/health")
                    self.assertFalse(brain_health["live_control"])
                    self.assertEqual(brain_health["service"], "dofus-brain")
                    self.assertEqual(brain_health["pid"], proc.pid)
                    with self.assertRaises(urllib.error.HTTPError) as invalid:
                        request("/agent/preview", {"objective": 123})
                    self.assertEqual(invalid.exception.code, 400)
                    invalid.exception.close()
                    from agent.local_policy import EXAMPLE
                    with self.assertRaises(urllib.error.HTTPError) as unauthorized:
                        request("/agent/preview", EXAMPLE, token="wrong")
                    self.assertEqual(unauthorized.exception.code, 401)
                    unauthorized.exception.close()
                    if importlib.util.find_spec("onnxruntime") is not None:
                        preview = request("/agent/preview", EXAMPLE)
                        self.assertEqual(preview["provider"], "CPUExecutionProvider")
                        self.assertEqual(preview["predictions"][0]["tool"], "nav.goto")
                    else:
                        with self.assertRaises(urllib.error.HTTPError) as unavailable:
                            request("/agent/preview", EXAMPLE)
                        self.assertEqual(unavailable.exception.code, 503)
                        unavailable.exception.close()
                    self.assertTrue(request("/agent/observe", {
                        "observation": {"map_id": number, "password": "test-private-marker"}})["ok"])
                    self.assertEqual(request("/brain/status")["observations_seen"], 1)
                    with self.assertRaises(urllib.error.HTTPError) as denied:
                        request("/brain/start", {})
                    self.assertEqual(denied.exception.code, 503)
                    denied.exception.close()
                finally:
                    proc.terminate()
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=5)
                    reader.join(timeout=5)
                    proc.stderr.close()
            history = (profile / "trajectories" / "default.jsonl").read_text(encoding="utf-8")
            self.assertNotIn("test-private-marker", history)
            self.assertEqual(len(history.splitlines()), 2)

    def test_legacy_memory_is_imported_only_when_requested(self):
        from agent.persistent_memory import PersistentMemory, import_legacy_memory

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            previous = root / "previous.json"
            user_file = root / "profile" / "learned_memory.json"
            context = (1, 2, 3, 4)
            old = PersistentMemory(previous)
            old.observe(context, "state.snapshot", {}, "advanced")
            old.save()
            original = previous.read_bytes()
            self.assertIsNone(PersistentMemory(user_file).best_solution(context))
            import_legacy_memory(previous, user_file)
            self.assertEqual(PersistentMemory(user_file).best_solution(context)["wins"], 1)
            with self.assertRaises(FileExistsError):
                import_legacy_memory(previous, user_file)
            self.assertEqual(previous.read_bytes(), original)
