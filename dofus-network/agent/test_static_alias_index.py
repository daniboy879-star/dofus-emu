"""The static alias index: the fallback when no knowledge store was built.

These tests build their own index in a temp dir. They must not depend on the
4.3 MB generated artifact or on the 38 MB `text.db`, because both are build
outputs: a test that needs them would pass on this machine and fail on a clean
checkout.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from agent.knowledge_context import enrich_observation, load_default_alias_index
from knowledge.alias_index import StaticAliasIndex

COLUMNS = ["quest_id", "step_index", "objective_index", "type_id", "map_id",
           "coords", "params", "text_fr", "text_en"]


def _index(overrides=None) -> dict:
    payload = {
        "schema": 1,
        "built_at": "2026-12-06T00:00:00",
        "objective_columns": COLUMNS,
        "quests": {
            "18": {
                "name": {"fr": "Wogew l'hewmite", "en": "Wogew the Hewmit"},
                "level_min": 70, "level_max": 70, "category_id": 7,
                "is_dungeon": False, "is_event": False, "is_party": False,
                "start": None,
                "steps": [{
                    "step_index": 0, "step_id": 55,
                    "name": {"fr": "Le sang du wabbit GM"},
                    "description": {"fr": "Wogew a besoin de sang."},
                    "optimal_level": 70, "objective_ids": [115],
                }],
            },
            "1939": {
                "name": {"fr": "Une autre quete"},
                "level_min": 1, "level_max": 1, "category_id": 1,
                "is_dungeon": False, "is_event": False, "is_party": False,
                "start": None,
                "steps": [{
                    "step_index": 0, "step_id": 900,
                    "name": {"fr": "Etape"}, "description": {},
                    "optimal_level": None, "objective_ids": [13491],
                }],
            },
        },
        "objectives": {
            # [quest, step, obj, type, map, coords, params, text_fr, text_en]
            "115": [18, 0, 0, 6, 0, None, [182, 1],
                    "Vaincre x1 {monster,182} en un seul combat",
                    "Defeat 1 {monster,182} in a single fight"],
            "13491": [1939, 0, 0, 1, None, None, [4210],
                      "Aller voir {npc,4210}", "Go see {npc,4210}"],
            "102": [18, 0, 1, 4, 0, None, [287243],
                    "Decouvrir la carte : {map,160695296}", None],
            "999": [18, 0, 2, 0, None, None, None, None, None],
        },
        "entities": {
            "monster:182": {"fr": "Wabbit Gm", "en": "GM Wabbit"},
            "npc:4210": {"fr": "Dieu Sadida", "en": "Sadida God"},
            "map:160695296": {"fr": "carte (12, -34)", "en": "map (12, -34)"},
        },
    }
    if overrides:
        payload.update(overrides)
    return payload


class _Fixture(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.path = self.dir / "static_alias_index.json"
        self.path.write_text(json.dumps(_index()), encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()


class StaticAliasIndexTests(_Fixture):
    def test_packed_rows_decode_into_the_store_shape(self):
        index = StaticAliasIndex(self.path)
        row = index.objective(115)
        self.assertEqual(row["quest_id"], 18)
        self.assertEqual(row["step_index"], 0)
        self.assertEqual(row["type_id"], 6)
        self.assertEqual(row["params"], [182, 1])
        self.assertEqual(row["texts"]["fr"],
                         "Vaincre x1 {monster,182} en un seul combat")
        self.assertEqual(row["source"], "static")

    def test_placeholders_are_named_and_unknowns_are_left_alone(self):
        index = StaticAliasIndex(self.path)
        resolved = index.resolve_text("Vaincre {monster,182} sur {map,1}")
        self.assertEqual(resolved["text"], "Vaincre Wabbit Gm sur {map,1}")
        self.assertEqual([(e["kind"], e["id"]) for e in resolved["entities"]],
                         [("monster", 182)])
        self.assertEqual(resolved["unresolved"][0]["id"], 1)

    def test_a_missing_language_falls_back_to_french(self):
        index = StaticAliasIndex(self.path)
        resolved = index.resolve_objective(102, "en")
        self.assertIn("Decouvrir la carte", resolved["text"])

    def test_an_objective_without_text_is_still_a_row(self):
        index = StaticAliasIndex(self.path)
        resolved = index.resolve_objective(999, "fr")
        self.assertEqual(resolved["type_id"], 0)
        self.assertIsNone(resolved["text"])

    def test_an_unknown_schema_is_refused_rather_than_guessed(self):
        payload = _index({"schema": 99})
        bad = self.dir / "bad.json"
        bad.write_text(json.dumps(payload), encoding="utf-8")
        with self.assertRaises(ValueError):
            StaticAliasIndex(bad)

    def test_a_corrupt_file_is_treated_as_missing(self):
        bad = self.dir / "corrupt.json"
        bad.write_text("{not json", encoding="utf-8")
        self.assertIsNone(load_default_alias_index(bad))


class EnrichmentFallbackTests(_Fixture):
    def test_no_store_no_index_still_returns_no_knowledge_key(self):
        obs = {"current_objective": {"quest_id": 18, "objective_id": 115}}
        out = enrich_observation(obs, None, index_path=self.dir / "absent.json")
        self.assertNotIn("knowledge", out)

    def test_the_static_index_answers_when_the_store_is_absent(self):
        obs = {"current_objective": {"quest_id": 18, "objective_id": 115}}
        out = enrich_observation(obs, None, index_path=self.path)
        knowledge = out["knowledge"]
        self.assertEqual(knowledge["status"], "resolved")
        self.assertEqual(knowledge["knowledge_source"], "static")
        self.assertEqual(knowledge["objective"]["text"],
                         "Vaincre x1 Wabbit Gm en un seul combat")
        self.assertEqual(knowledge["quest_name"], "Wogew l'hewmite")
        self.assertEqual(knowledge["step_name"], "Le sang du wabbit GM")

    def test_a_static_row_for_another_quest_is_a_collision_not_a_guess(self):
        # The live client reports 13491 under quest 3841; the catalogue files it
        # under 1939. Publishing 1939's text would describe another quest.
        obs = {"current_objective": {"quest_id": 3841, "objective_id": 13491}}
        out = enrich_observation(obs, None, observed_path=self.dir / "absent.json",
                                 index_path=self.path)
        knowledge = out["knowledge"]
        self.assertEqual(knowledge["status"], "objective_id_collision")
        self.assertEqual(knowledge["store_quest_id"], 1939)
        self.assertNotIn("objective", knowledge)

    def test_an_existing_store_is_never_bypassed_by_the_index(self):
        class FakeStore:
            def resolve_objective(self, objective_id, language):
                return None

            def quest(self, quest_id):
                return None

        obs = {"current_objective": {"quest_id": 18, "objective_id": 115}}
        out = enrich_observation(obs, FakeStore(), index_path=self.path)
        self.assertEqual(out["knowledge"]["status"], "objective_not_in_store")
        self.assertNotIn("knowledge_source", out["knowledge"])

    def test_an_observed_row_still_outranks_the_static_index(self):
        observed = self.dir / "observed.json"
        observed.write_text(json.dumps({"rows": {"18:115": {
            "quest_id": 18, "objective_id": 115, "type_id": 6,
            "text": "Vaincre x1 (texte observe)",
            "quest_name": "Wogew l'hewmite", "step_name": "Le sang",
        }}}), encoding="utf-8")
        obs = {"current_objective": {"quest_id": 18, "objective_id": 115}}
        out = enrich_observation(obs, None, observed_path=observed,
                                 index_path=self.path)
        knowledge = out["knowledge"]
        self.assertEqual(knowledge["status"], "observed")
        self.assertEqual(knowledge["objective"]["text"], "Vaincre x1 (texte observe)")

    def test_the_index_is_not_read_when_the_observation_has_no_objective(self):
        out = enrich_observation({"position": {"map_id": 1}}, None,
                                 index_path=self.path)
        self.assertEqual(out["knowledge"]["status"], "no_active_objective")


if __name__ == "__main__":
    unittest.main()
