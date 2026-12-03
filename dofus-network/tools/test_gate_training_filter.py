"""The local gate must not silently hide the JAX/Kaggle training suites.

Training is deferred to the Kaggle GPU runs, so the default gate leaves those
suites out. The omission is printed, written to --json, and reversible with
``--training`` or an explicit ``--only`` naming one suite. This suite pins all
three behaviours so a future edit cannot turn "deferred" into "forgotten".
"""
from __future__ import annotations

import io
import unittest
from contextlib import redirect_stdout

from tools import gate


def listing(*args):
    out = io.StringIO()
    with redirect_stdout(out):
        rc = gate.main(["--list", "--skip-regression", *args])
    return rc, out.getvalue()


class GateTrainingFilter(unittest.TestCase):
    def test_default_skips_training_suites_and_says_so(self):
        rc, out = listing()
        self.assertEqual(rc, 0)
        for label in sorted(gate.TRAINING_SUITES):
            self.assertIn("%s  [training, skipped]" % label, out)
        self.assertIn("%d training suite(s) skipped" % len(gate.TRAINING_SUITES), out)

    def test_training_flag_restores_them(self):
        rc, out = listing("--training")
        self.assertEqual(rc, 0)
        for label in sorted(gate.TRAINING_SUITES):
            self.assertIn("%s  [training]" % label, out)
        self.assertNotIn("[training, skipped]", out)

    def test_a_directory_filter_does_not_implicitly_enable_training(self):
        rc, out = listing("--only", "combat")
        self.assertEqual(rc, 0)
        self.assertIn("combat/test_grid_model.py  [training, skipped]", out)

    def test_naming_one_suite_runs_it_without_the_global_flag(self):
        rc, out = listing("--only", "test_grid_model")
        self.assertEqual(rc, 0)
        self.assertIn("combat/test_grid_model.py  [training]", out)
        self.assertNotIn("[training, skipped]", out)


if __name__ == "__main__":
    unittest.main()
