"""The file handoff, local training and public read-only feed run without network here."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from agent import community, community_model
from agent.controller import Controller


class CommunityExchangeTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.player = self.root / "player"
        self.sao = self.root / "sao"
        self.reader = self.root / "reader"
        self.reports = self.root / "accepted"
        self.shipped = self.root / "shipped.json"
        self.player.mkdir()
        self.cache = self.reader / "community" / "community-model.json"
        bundled = patch.object(community_model, "BUNDLED_MODEL", self.shipped)
        bundled.start()
        self.addCleanup(bundled.stop)

    def observe(self, hits, misses):
        snapshot = {
            "params": {"repair:stale_state:recover": {
                "kind": "beta", "alpha": 2 + hits, "beta": 30 + misses,
                "n": hits + misses, "half_life_days": 0,
            }},
            "outcome_credit": {"private game session": {"raw": "never shared"}},
        }
        (self.player / "posteriors.json").write_text(json.dumps(snapshot), encoding="utf-8")

    def test_export_fit_publish_use_and_repeat(self):
        self.observe(25, 3)
        with patch.object(community.webbrowser, "open") as browser:
            first = community.export_report(self.player, self.reports, False)
            self.observe(29, 4)
            revision = community.export_report(self.player, self.reports, False)
            browser.assert_not_called()
        self.assertNotEqual(first, revision)
        self.assertNotIn("private", revision.read_text())
        published = self.sao / "published.json"
        model = community.train(self.sao, self.reports, published, 1)
        counts = {"attempts": 33, "successes": 29}
        self.assertEqual(model["rows"], {"stale_state:recover": counts})
        self.assertNotIn("contributor", published.read_text())
        self.assertEqual(community.train(self.sao, self.reports, published, 1), model)
        with patch.object(community, "download_model", return_value=model) as server:
            self.assertEqual(community.refresh(self.reader, automatic=True), model)
            self.assertEqual(community.refresh(self.reader, automatic=True), model)
            self.assertEqual(server.call_count, 1)
        with patch("agent.controller.app_data_root", return_value=self.reader):
            controller = Controller()
            self.assertGreater(controller._best_strategy("stale_state", "state.snapshot")[1], 0.5)
        self.assertFalse((self.reader / "posteriors.json").exists())

    def test_draft_requires_explicit_choice(self):
        self.observe(3, 1)
        with patch.object(community.webbrowser, "open", return_value=True) as browser:
            report = community.export_report(self.player, self.reports, True)
        url = community.urllib.parse.urlparse(browser.call_args.args[0])
        self.assertEqual(url.netloc, "github.com")
        query = community.urllib.parse.parse_qs(url.query)
        self.assertEqual(query["filename"], ["community/contributions/" + report.name])
        self.assertEqual(json.loads(query["value"][0]), json.loads(report.read_text()))

    def test_failed_refresh_or_stale_response_preserves_model(self):
        good = {"format": community_model.MODEL_FORMAT, "generation": 4, "rows": {}}
        community.atomic_json(self.cache, good)
        for failure in (OSError("offline"), ValueError("invalid model")):
            with patch.object(community, "download_model", side_effect=failure):
                with self.assertRaises(type(failure)):
                    community.refresh(self.reader)
        for stale in ({"format": good["format"], "generation": 3, "rows": {}}, good):
            with patch.object(community, "download_model", return_value=stale):
                self.assertEqual(community.refresh(self.reader), good)
        self.assertEqual(json.loads(self.cache.read_text()), good)

    def test_rejected_batch_leaves_trained_file_intact(self):
        self.observe(1, 2)
        community.export_report(self.player, self.reports, False)
        dest = self.sao / "published.json"
        community.train(self.sao, self.reports, dest, 2)
        before = dest.read_bytes()
        (self.reports / "bad.json").write_text('{"chat":"unreviewed text"}')
        with self.assertRaises(ValueError):
            community.train(self.sao, self.reports, dest, 3)
        self.assertEqual(dest.read_bytes(), before)
