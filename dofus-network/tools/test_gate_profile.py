"""The release gate must not write test observations into the user's profile."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

from tools import gate


class GateProfileTests(unittest.TestCase):
    def test_child_uses_a_disposable_profile_and_preserves_fixture_configuration(self):
        with tempfile.TemporaryDirectory() as personal:
            profile = Path(personal)
            marker = profile / "learning.txt"
            marker.write_text("real learning", encoding="utf-8")
            private = ("DOFUS_TRAJECTORIES_DIR", "DOFUS_RUN_TOKEN", "GITGUARDIAN_API_KEY",
                       "DOFUS_TOOL_POLICY_MODEL", "DOFUS_PROXY")
            env = dict(os.environ, DOFUS_APP_DATA_ROOT=personal, DOFUS_EVIDENCE=personal)
            env.update(dict.fromkeys(private, personal))
            probe = """
import json, os, sys
sys.path.insert(0, sys.argv[1])
from agent.bridge import app_data_root
root = app_data_root()
root.mkdir(parents=True, exist_ok=True)
(root / "learning.txt").write_text("test learning", encoding="utf-8")
print(json.dumps([str(root), [key for key in sys.argv[2:] if key in os.environ],
                  os.getenv("DOFUS_EVIDENCE")]))
"""
            code, _, output = gate.run([sys.executable, "-c", probe, str(gate.ROOT), *private],
                                       gate.ROOT, 30, env)
            self.assertEqual(code, 0, output)
            root, inherited, evidence = json.loads(output)
            self.assertFalse(Path(root).exists())
            self.assertEqual(inherited, [])
            self.assertEqual(evidence, personal)
            self.assertEqual(marker.read_text(encoding="utf-8"), "real learning")


if __name__ == "__main__":
    unittest.main()
