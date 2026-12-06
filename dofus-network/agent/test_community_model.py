"""Offline evidence flows from a private participant to the published controller calibration."""
import itertools
import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from agent import community_model as cm
from agent.controller import Controller
from planning.experience import BetaRate


class CommunityModelTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.participant = self.root / "participant"
        self.participant.mkdir()
        self.bundled = self.root / "shipped.json"
        shipped = patch.object(cm, "BUNDLED_MODEL", self.bundled)
        shipped.start()
        self.addCleanup(shipped.stop)

    @staticmethod
    def _row(wins, losses):
        beta = BetaRate()
        beta.update(1.0, weight=wins)
        beta.update(0.0, weight=losses)
        return beta.to_dict()

    def _sample(self, wins=12, losses=4):
        secret = "PRIVATE-account-or-session-value"
        payload = {"params": {"repair:incomplete:recover": self._row(wins, losses),
                              "repair:stale_state:recover": self._row(0, 0),
                              "repair:incomplete:" + secret: self._row(9, 0),
                              "price:" + secret: {"kind": "other"}},
                   "outcome_credit": {secret: {"source": secret}}}
        (self.participant / "posteriors.json").write_text(json.dumps(payload), encoding="utf-8")
        return cm.build_report(self.participant)

    def test_private_evidence_to_runtime(self):
        report = self._sample(30, 0)
        self.assertEqual({"incomplete:recover": {"attempts": 30, "successes": 30}}, report["rows"])
        self.assertNotIn("PRIVATE", json.dumps(report))
        second = self._sample(30, 0)
        self.assertEqual(report, second)
        model = cm.train_model([report, second], generation=1)
        self.assertNotIn(report["contributor"], json.dumps(model))
        client = self.root / "other-client"
        state = client / "controller"
        kwargs = dict(verdict="failed", tool="state.snapshot", ok=True,
                      error=None, before={"x": 1}, after={"x": 1})
        with patch.dict(os.environ, {"DOFUS_APP_DATA_ROOT": str(client)}):
            self.assertEqual("retry", Controller(state).on_step(**kwargs).action)
            self.bundled.write_text(json.dumps(model), encoding="utf-8")
            control = Controller(state)
            decision = control.on_step(**kwargs)
            self.assertEqual(("recover", "state.snapshot"), (decision.action, decision.next_call["tool"]))
            self.assertGreater(decision.confidence, 0.8)
            # An operation that changes state keeps the original decision.
            kwargs["tool"] = "ui.tap"
            self.assertEqual("retry", Controller(state).on_step(**kwargs).action)
            control.save(force=True)
        self.assertEqual({}, json.loads((state / "default.json").read_text())["strategies_raw"])
        (client / "posteriors.json").write_text('{"params":{}}', encoding="utf-8")
        self.assertEqual({}, cm.build_report(client)["rows"])

    def test_newest_contribution_wins_independently_of_order(self):
        old = self._sample(10, 0)
        corrected = self._sample(7, 1)
        self.assertEqual(old["contributor"], corrected["contributor"])
        self.assertEqual(old["revision"] + 1, corrected["revision"])
        other = dict(old, contributor="a" * 32)
        all_orders = itertools.permutations((old, other, corrected, corrected))
        for reports in all_orders:
            model = cm.train_model(reports, 2)
            self.assertEqual({"attempts": 18, "successes": 17}, model["rows"]["incomplete:recover"])
        empty = self._sample(0, 0)
        self.assertEqual({}, cm.train_model([old, corrected, empty], 3)["rows"])

    def test_conflict_and_per_installation_cap(self):
        capped = self._sample(7000, 3000)
        self.assertEqual({"attempts": 1000, "successes": 700}, capped["rows"]["incomplete:recover"])
        conflict = dict(capped, rows={})
        with self.assertRaisesRegex(ValueError, "conflicting"):
            cm.train_model([capped, conflict], 3)
        for reports in itertools.permutations([conflict, capped, dict(capped, revision=capped["revision"] + 1)]):
            self.assertEqual(capped["rows"], cm.train_model(reports, 4)["rows"])

    def test_invalid_and_oversized_documents_fail_closed(self):
        valid = self._sample()
        for bad in [dict(valid, notes="private"), dict(valid, revision=True),
                    dict(valid, contributor="not a random contribution ID"),
                    dict(valid, format="v2"), dict(valid, rows={"other:recover": {}}),
                    dict(valid, rows={"stale_state:recover": {"attempts": 1001, "successes": 4}}),
                    dict(valid, rows={"incomplete:recover": {"attempts": 1, "successes": 2}}),
                    dict(valid, rows={"stale_state:recover": {"attempts": 2, "successes": False}})]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                cm.validate_report(bad)
        for raw in (b'{"a": 1, "a": 2}', b'{"bad": NaN}', b'x' * (cm.MAX_BYTES + 1)):
            with self.assertRaises(ValueError):
                cm.decode_json(raw)
        bad = {"params": {"repair:incomplete:recover": self._row(4, 2)}}
        bad["params"]["repair:incomplete:recover"]["alpha"] = 1.5
        (self.participant / "posteriors.json").write_text(json.dumps(bad))
        with self.assertRaises(ValueError):
            cm.build_report(self.participant)
        # A failed read cannot allocate a revision or erase the previous sample.
        self.assertEqual(valid, self._sample())

    def test_concurrent_exports_use_one_identity_and_revision(self):
        (self.participant / "posteriors.json").write_text('{"params":{}}')
        with ThreadPoolExecutor(max_workers=4) as pool:
            records = list(pool.map(cm.build_report, [self.participant] * 8))
        self.assertTrue(all(report == records[0] for report in records))

    def test_model_fallback_and_generation_selection(self):
        r = self._sample(8, 2)
        first = cm.train_model([r], 7)
        newer = cm.train_model([self._sample(25, 5)], 9)
        self.bundled.write_text(json.dumps(first))
        cache = self.participant / "community" / "community-model.json"
        for cached in (dict(newer, generation=5), dict(newer, generation=7),
                       dict(newer, unexpected="private"), {"invalid": True}):
            cache.write_text(json.dumps(cached))
            self.assertEqual(first, cm.load_model(self.participant))
        cache.write_text(" " * (cm.MAX_BYTES + 1))
        self.assertEqual(first, cm.load_model(self.participant))
        cache.write_text(json.dumps(newer))
        self.assertEqual(newer, cm.load_model(self.participant))


if __name__ == "__main__":
    unittest.main()
