from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent.target_enricher import TargetEnricher, report  # noqa: E402


class TargetEnricherTests(unittest.TestCase):
    def test_report_prints_and_raises_below_floor(self):
        with self.assertRaises(RuntimeError):
            TargetEnricher.report("step_id", 1, 10, 0.9)
        # at/above floor should not raise
        rate = TargetEnricher.report("step_id", 9, 10, 0.9)
        self.assertEqual(rate, 0.9)

    def test_module_level_report_alias(self):
        rate = report("objective_id", 1, 1, 0.0)
        self.assertEqual(rate, 1.0)

    def test_resolution_report_defaults_and_validate_alias(self):
        enricher = TargetEnricher()  # no DBs
        rows = [
            {"action": "quest.advance", "target": {"step_id": 1, "objective_id": 2, "expected_reply_ids": [3]}},
            {"action": "quest.advance", "target": {"step_id": 2, "objective_id": 3, "expected_reply_ids": [4]}},
        ]
        result = enricher.resolution_report(rows)
        self.assertEqual(result["total"], 2)
        self.assertEqual(result["rates"]["step_id"], 1.0)
        result2 = enricher.validate_resolution(rows)
        self.assertEqual(result2["rates"]["objective_id"], 1.0)

    def test_resolution_report_fails_when_dbs_present_and_step_low(self):
        # Simulate DB present by giving a connection-like object? Easier: subclass/patch dbs_present.
        enricher = TargetEnricher()
        enricher._conns["quest"] = object()  # type: ignore[assignment]
        rows = [{"action": "quest.advance", "target": {"objective_id": 1, "expected_reply_ids": [1]}}]  # step_id missing
        with self.assertRaises(RuntimeError):
            enricher.resolution_report(rows)

    def test_report_mode_emits_warnings_and_counts(self):
        enricher = TargetEnricher(report_mode=True)
        with self.assertWarns(RuntimeWarning):
            enricher.enrich({"action": "quest.advance", "quest_id": 1})
        self.assertGreaterEqual(enricher.counts["missing_db"], 1)
        self.assertGreaterEqual(enricher.counts["unresolved_step_id"], 1)
        self.assertTrue(enricher.warnings)


if __name__ == "__main__":
    unittest.main()
