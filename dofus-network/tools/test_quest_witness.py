"""Quest evidence must come from the capture that recorded the objective."""
import json
from pathlib import Path
import tempfile
import unittest

from tools.quest_witness import witness


class CaptureAttributionTests(unittest.TestCase):
    def capture(self, directory, events):
        directory.mkdir()
        path = directory / "play.jsonl"
        path.write_text("".join(json.dumps({"at": at, "event": event}) + "\n"
                                for at, event in events), encoding="utf-8")
        return path

    def test_overlapping_characters_have_independent_positions_and_interactions(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            a = self.capture(root / "a", [
                (1, {"kind": "state_delta", "state": {"map": 7, "cell": 140}}),
                (2, {"name": "InteractiveUseRequestMessage",
                     "args": {"elemId": 42, "skillInstanceUid": 111}}),
                (6, {"name": "InteractiveUsedMessage", "args": {"elemId": 42}}),
                (8, {"name": "QuestObjectiveValidatedMessage",
                     "args": {"questId": 1, "objectiveId": 10}}),
            ])
            b = self.capture(root / "b", [
                (3, {"kind": "state_delta", "state": {"map": 8, "cell": 141}}),
                (4, {"name": "InteractiveUseRequestMessage",
                     "args": {"elemId": 42, "skillInstanceUid": 222}}),
                (5, {"name": "QuestObjectiveValidatedMessage",
                     "args": {"questId": 2, "objectiveId": 20}}),
                (7, {"name": "InteractiveUsedMessage", "args": {"elemId": 42}}),
            ])
            report = witness([a, b], map_cache=None)
            unseen, completed = report["validations"]
            self.assertIsNone(unseen["use"])
            self.assertEqual([u["skill_instance"] for u in report["uses"]], [111, 222])
            self.assertEqual((completed["map"], completed["use"]["cell"]), (7, 140))
            self.assertEqual(completed["use"]["skill_instance"], 111)
            self.assertEqual(report["failed_uses"], [report["uses"][1]])
            self.assertEqual(witness([a, b], quests=[2], map_cache=None)["attributed_count"], 0)

    def test_one_interaction_can_validate_two_objectives_at_the_same_time(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.capture(Path(tmp) / "a", [
                (1, {"name": "InteractiveUsedMessage", "args": {"elemId": 42}}),
                (2, {"name": "QuestObjectiveValidatedMessage",
                     "args": {"questId": 1, "objectiveId": 10}}),
                (2, {"name": "QuestObjectiveValidatedMessage",
                     "args": {"questId": 1, "objectiveId": 11}}),
            ])
            report = witness([path], map_cache=None)
            self.assertEqual(report["attributed_count"], 2)
            self.assertEqual([v["objective"] for v in report["validations"]], [10, 11])

    def test_another_character_on_the_same_map_cannot_supply_the_missing_use(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            map_event = {"name": "CurrentMapMessage", "args": {"mapId": 7}}
            a = self.capture(root / "a", [
                (1, map_event),
                (2, {"name": "InteractiveUsedMessage", "args": {"elemId": 42}}),
            ])
            b = self.capture(root / "b", [
                (1, map_event),
                (3, {"name": "QuestObjectiveValidatedMessage",
                     "args": {"questId": 1, "objectiveId": 10}}),
            ])
            report = witness([a, b], map_cache=None)
            self.assertEqual(report["attributed_count"], 0)
            self.assertEqual(report["unattributed"], report["validations"])
            self.assertEqual(report["failed_uses"], report["uses"])
