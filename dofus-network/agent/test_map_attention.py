"""Tests for the map-relationship features and the runtime scorer.

The properties that matter here are the ones a wrong implementation would still
look fine under: the features must be deterministic, must mark "unknown" rather
than "adjacent", and the scorer must never return a border the caller did not
supply. A test that only checked "a score comes back" would pass on a model that
invented crossings.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from agent import map_attention as MA
from agent import map_relations as MR
from agent.features import map_graph

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent

EXITS = [
    {"direction": "left", "map_id": 147063298, "blocked": False},
    {"direction": "right", "map_id": 147064322, "blocked": False},
    {"direction": "top", "map_id": 147063809, "blocked": False},
]
HERE_MAP = 147063810


class FeatureContractTests(unittest.TestCase):
    def test_names_and_dims_agree(self) -> None:
        self.assertEqual(len(MR.FEATURE_NAMES), MR.FEATURE_DIM)
        self.assertEqual(len(MR.CONTEXT_NAMES), MR.CONTEXT_DIM)
        self.assertEqual(len(set(MR.FEATURE_NAMES)), MR.FEATURE_DIM)

    def test_hash_is_stable_and_order_sensitive(self) -> None:
        import hashlib
        again = hashlib.sha256(
            ("%s|%s" % ("|".join(MR.FEATURE_NAMES),
                        "|".join(MR.CONTEXT_NAMES))).encode("utf-8")
        ).hexdigest()[:16]
        self.assertEqual(again, MR.FEATURE_ORDER_HASH)
        # A permuted order must not hash the same, or the drift check is theatre.
        swapped = list(MR.FEATURE_NAMES)
        swapped[0], swapped[1] = swapped[1], swapped[0]
        other = hashlib.sha256(
            ("%s|%s" % ("|".join(swapped), "|".join(MR.CONTEXT_NAMES))).encode("utf-8")
        ).hexdigest()[:16]
        self.assertNotEqual(other, MR.FEATURE_ORDER_HASH)

    def test_build_is_deterministic(self) -> None:
        kwargs = dict(obs_age_ms=300.0, obs_source="carried",
                      border_stats={(HERE_MAP, 147063298): (0, 4)})
        first = MR.build(HERE_MAP, 147065346, EXITS, **kwargs)
        second = MR.build(HERE_MAP, 147065346, EXITS, **kwargs)
        self.assertEqual(first, second)

    def test_one_row_per_candidate_in_order(self) -> None:
        rows, _ctx, cands = MR.build(HERE_MAP, None, EXITS)
        self.assertEqual(len(rows), len(EXITS))
        self.assertEqual([c["direction"] for c in cands],
                         [e["direction"] for e in EXITS])

    def test_unusable_rows_are_dropped(self) -> None:
        rows, _ctx, _c = MR.build(HERE_MAP, None, [
            {"direction": "left", "map_id": 147063298},
            {"direction": "left", "map_id": 0},
            {"direction": "left", "map_id": "not-a-number"},
            "not-a-dict",
        ])
        self.assertEqual(len(rows), 1)

    def test_unknown_target_is_not_read_as_adjacent(self) -> None:
        # A target the index cannot reach must read as unknown (-1.0), never as
        # distance 0, or an unreachable target would look like the current map.
        rows, ctx, _c = MR.build(HERE_MAP, 999999999, EXITS)
        names = MR.FEATURE_NAMES
        for row in rows:
            self.assertEqual(row[names.index("dist_here_to_target")], -1.0)
            self.assertEqual(row[names.index("target_reachable")], 0.0)
        self.assertEqual(ctx[MR.CONTEXT_NAMES.index("ctx_dist_here_to_target")], -1.0)

    def test_no_target_is_the_explore_case(self) -> None:
        _rows, ctx, _c = MR.build(HERE_MAP, None, EXITS)
        self.assertEqual(ctx[MR.CONTEXT_NAMES.index("ctx_target_known")], 0.0)

    def test_border_failure_memory_moves_the_rate(self) -> None:
        names = MR.FEATURE_NAMES
        clean, _c1, _ = MR.build(HERE_MAP, None, EXITS)
        burnt, _c2, _ = MR.build(
            HERE_MAP, None, EXITS,
            border_stats={(HERE_MAP, 147063298): (0, 6)})
        idx = names.index("border_fail_rate")
        self.assertGreater(burnt[0][idx], clean[0][idx])
        # A never-asked border is 0.5 by the Laplace prior, not 0.0 or 1.0.
        self.assertAlmostEqual(clean[0][idx], 0.5, places=6)

    def test_self_edge_is_flagged(self) -> None:
        rows, _ctx, _c = MR.build(HERE_MAP, None,
                                  [{"direction": "left", "map_id": HERE_MAP}])
        self.assertEqual(rows[0][MR.FEATURE_NAMES.index("dest_is_here")], 1.0)

    def test_distance_matrix_matches_single_bfs(self) -> None:
        order, matrix = MR.all_distances()
        self.assertEqual(matrix.shape, (len(order), len(order)))
        # Bulk and single-target callers must use the same source/target order.
        for here, there in ((order[0], order[-1]), (order[5], order[9])):
            bfs = MR.distances_from(there).get(here)
            got = int(matrix[order.index(here), order.index(there)])
            self.assertEqual(-1 if bfs is None else bfs, got)

    def test_one_way_exit_is_scored_towards_the_quest_map(self) -> None:
        # The indexed top exit is direct. Coming back requires seven crossings.
        start, target = 122683392, 145687
        for distances in (MR.distances_from, MR.distances_from_matrix):
            self.assertEqual(distances(target)[start], 1)
            self.assertEqual(distances(start)[target], 7)
            self.assertEqual(MR.route_hop(start, target, distances(target)), (target, "top"))

    def test_depth_limit_does_not_create_a_reverse_route(self) -> None:
        start, target = 130023937, 130285572
        self.assertNotIn(target, MR.distances_from(start))
        for depth, expected in ((0, -1), (1, 1)):
            order, matrix = MR.all_distances(depth)
            self.assertEqual(matrix[order.index(start), order.index(target)], expected)
            self.assertEqual(matrix[order.index(target), order.index(start)], -1)

    def test_route_hop_shortens_the_distance(self) -> None:
        order, _matrix = MR.all_distances()
        here, target = order[0], order[1]
        dist = MR.distances_from(target)
        if here not in dist or dist[here] == 0:
            self.skipTest("sampled pair is not routable")
        hop = MR.route_hop(here, target)
        self.assertIsNotNone(hop)
        self.assertEqual(dist[hop[0]], dist[here] - 1)

    def test_describe_reports_the_contract(self) -> None:
        described = MR.describe()
        self.assertEqual(described["feature_order_hash"], MR.FEATURE_ORDER_HASH)
        self.assertEqual(described["feature_dim"], MR.FEATURE_DIM)


def _write_artifact(tmp: str, meta: dict, head: bool = True) -> Path:
    """A fake artifact: real file bytes, the sidecar, and optionally the head."""
    path = Path(tmp) / "m.onnx"
    path.write_bytes(b"not really onnx")
    path.with_suffix(".json").write_text(json.dumps(meta), encoding="utf-8")
    if head:
        (Path(tmp) / "m_head.json").write_text(
            json.dumps({"w": [0.0] * MR.FEATURE_DIM, "b": 0.0, "hidden": 8}),
            encoding="utf-8")
    return path


def _good_meta() -> dict:
    return {
        "feature_order_hash": MR.FEATURE_ORDER_HASH,
        "feature_dim": MR.FEATURE_DIM,
        "context_dim": MR.CONTEXT_DIM,
        "max_candidates": MA.MAX_CANDIDATES,
    }


class RuntimeGuardTests(unittest.TestCase):
    """Behaviour that must hold whether or not a model is installed."""

    def setUp(self) -> None:
        MA.reset_cache()

    def tearDown(self) -> None:
        MA.reset_cache()

    def test_missing_model_is_not_an_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(MA.load(Path(tmp) / "nope.onnx"))

    def test_model_without_sidecar_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "m.onnx"
            path.write_bytes(b"not really onnx")
            self.assertIsNone(MA.load(path))

    def test_model_without_a_head_is_refused(self) -> None:
        # The trunk alone cannot score a border, so refusing is the honest
        # answer rather than falling back to something uninitialised.
        with tempfile.TemporaryDirectory() as tmp:
            path = _write_artifact(tmp, _good_meta(), head=False)
            self.assertIsNone(MA.load(path))

    def test_drifted_feature_order_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            meta = _good_meta()
            # Earlier datasets measured distance out of the target map.
            meta["feature_order_hash"] = "a2e4001a2fca009e"
            self.assertIsNone(MA.load(_write_artifact(tmp, meta)))

    def test_wrong_dimensions_are_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            meta = _good_meta()
            meta["feature_dim"] = MR.FEATURE_DIM + 1
            self.assertIsNone(MA.load(_write_artifact(tmp, meta)))

    def test_rank_exits_returns_none_without_a_model(self) -> None:
        MA._TRIED = True
        MA._CACHED = None
        self.assertIsNone(MA.rank_exits(HERE_MAP, None, EXITS))
        self.assertIsNone(MA.best_exit(HERE_MAP, None, EXITS))

    def test_observe_without_a_model_is_a_no_op(self) -> None:
        MA._TRIED = True
        MA._CACHED = None
        self.assertIsNone(MA.observe(HERE_MAP, 147063298, False))
        self.assertIsNone(MA.head_diagnostics())

    def test_over_wide_scene_is_refused_not_truncated(self) -> None:
        # Truncating would silently drop a border the caller offered.
        MA._TRIED = True
        MA._CACHED = None
        wide = EXITS + [{"direction": "bottom", "map_id": 147063811},
                        {"direction": "x", "map_id": 147063812}]
        self.assertIsNone(MA.rank_exits(HERE_MAP, None, wide))


class TTTHeadTests(unittest.TestCase):
    """The gradient is the claim; these check it rather than trust it."""

    def test_gradient_matches_finite_differences(self) -> None:
        import numpy as np
        from agent.ttt_head import TTTHead, sigmoid

        rng = np.random.default_rng(5)
        d = 6
        w0 = rng.normal(size=d) * 0.3
        b0 = 0.2
        h = rng.normal(size=d)
        y = 1.0

        def loss(w, b):
            p = float(sigmoid(h @ w + b))
            return -(y * np.log(p) + (1 - y) * np.log(1 - p))

        p = float(sigmoid(h @ w0 + b0))
        analytic = (p - y) * h
        eps = 1e-6
        numeric = np.array([
            (loss(w0 + np.eye(d)[i] * eps, b0) - loss(w0 - np.eye(d)[i] * eps, b0))
            / (2 * eps) for i in range(d)])
        self.assertLess(float(np.abs(analytic - numeric).max()), 1e-7)

    def test_step_is_a_descent_direction(self) -> None:
        import numpy as np
        from agent.ttt_head import TTTHead, sigmoid

        rng = np.random.default_rng(9)
        d = 6
        w0 = rng.normal(size=d) * 0.2
        h = rng.normal(size=d)
        y = 1.0
        p = float(sigmoid(h @ w0 + 0.0))
        grad = (p - y) * h
        head = TTTHead(w0, 0.0, lr=0.1, step_cap=100.0, drift_cap=100.0)
        head.update(h, y)
        self.assertLess(float((head.w - w0) @ grad), 0.0)

    def test_loss_decreases_for_both_labels(self) -> None:
        import numpy as np
        from agent.ttt_head import TTTHead, sigmoid

        rng = np.random.default_rng(2)
        d = 5
        for y in (0.0, 1.0):
            w0 = rng.normal(size=d) * 0.2
            h = rng.normal(size=d)
            head = TTTHead(w0, 0.0, lr=0.1, step_cap=100.0, drift_cap=100.0)
            p0 = float(sigmoid(h @ w0))
            before = -(y * np.log(p0) + (1 - y) * np.log(1 - p0))
            head.update(h, y)
            p1 = float(sigmoid(h @ head.w + head.b))
            after = -(y * np.log(p1) + (1 - y) * np.log(1 - p1))
            self.assertLess(after, before)

    def test_joint_caps_bound_the_bias_too(self) -> None:
        # Bounding w alone let the bias run to 11.7 while w sat on its cap.
        import numpy as np
        from agent.ttt_head import TTTHead

        rng = np.random.default_rng(3)
        d = 6
        head = TTTHead(np.zeros(d), 0.0, lr=5.0, step_cap=100.0, drift_cap=0.5)
        for _ in range(500):
            head.update(rng.normal(size=d) * 10, 1.0)
        self.assertLessEqual(head.drift, 0.5 + 1e-9)
        self.assertLessEqual(abs(head.b), 0.5 + 1e-9)
        self.assertTrue(np.isfinite(head.w).all())

    def test_capped_steps_still_descend(self) -> None:
        import numpy as np
        from agent.ttt_head import TTTHead, sigmoid

        rng = np.random.default_rng(4)
        d = 6
        for _ in range(120):
            w0 = rng.normal(size=d) * 0.2
            b0 = float(rng.normal() * 0.1)
            h = rng.normal(size=d) * float(rng.choice([1.0, 50.0]))
            y = float(rng.integers(0, 2))
            head = TTTHead(w0, b0, lr=2.0, step_cap=0.05, drift_cap=0.05)
            p0 = float(sigmoid(h @ w0 + b0))
            before = -(y * np.log(p0) + (1 - y) * np.log(1 - p0))
            head.update(h, y)
            p1 = float(sigmoid(h @ head.w + head.b))
            after = -(y * np.log(p1) + (1 - y) * np.log(1 - p1))
            self.assertLessEqual(after, before + 1e-9)

    def test_width_mismatch_raises(self) -> None:
        import numpy as np
        from agent.ttt_head import TTTHead

        head = TTTHead(np.zeros(4), 0.0)
        with self.assertRaises(ValueError):
            head.update(np.zeros(5), 1.0)

    def test_reset_returns_to_the_trained_initialisation(self) -> None:
        import numpy as np
        from agent.ttt_head import TTTHead

        head = TTTHead(np.zeros(4), 0.0, lr=1.0)
        for _ in range(20):
            head.update(np.ones(4), 1.0)
        self.assertGreater(head.drift, 0.0)
        head.reset()
        self.assertEqual(head.drift, 0.0)


class PlannerWiringTests(unittest.TestCase):
    def test_planner_records_border_outcomes(self) -> None:
        from agent.planner import QuestPlanner

        planner = QuestPlanner()
        scene = {"map_id": HERE_MAP,
                 "map": {"map_id": HERE_MAP,
                         "exits": [{"direction": "left", "map_id": 147063298}]}}
        planner._capture_border(
            [{"tool": "nav.goto", "args": {"direction": "left"}}], scene)
        self.assertEqual(planner._pending_border, (HERE_MAP, 147063298))
        # A refused crossing leaves the character where it was.
        planner._note_border_outcome({"map_id": HERE_MAP})
        self.assertEqual(planner._border_outcomes[(HERE_MAP, 147063298)], [0, 1])
        # A landing is recorded as a move.
        planner._capture_border(
            [{"tool": "nav.goto", "args": {"direction": "left"}}], scene)
        planner._note_border_outcome({"map_id": 147063298})
        self.assertEqual(planner._border_outcomes[(HERE_MAP, 147063298)], [1, 1])

    def test_unreadable_observation_is_not_counted_as_a_refusal(self) -> None:
        from agent.planner import QuestPlanner

        planner = QuestPlanner()
        scene = {"map_id": HERE_MAP,
                 "map": {"map_id": HERE_MAP,
                         "exits": [{"direction": "left", "map_id": 147063298}]}}
        planner._capture_border(
            [{"tool": "nav.goto", "args": {"direction": "left"}}], scene)
        planner._note_border_outcome({})
        self.assertEqual(planner._border_outcomes, {})

    def test_border_stats_shape(self) -> None:
        from agent.planner import QuestPlanner

        planner = QuestPlanner()
        planner._border_outcomes[(1, 2)] = [3, 4]
        self.assertEqual(planner._border_stats(), {(1, 2): (3, 4)})

    def test_rank_exits_is_a_permutation_or_unchanged(self) -> None:
        from agent.planner import QuestPlanner

        planner = QuestPlanner()
        scene = {"map_id": HERE_MAP,
                 "map": {"map_id": HERE_MAP, "exits": EXITS}}
        candidates = planner._observed_exits(scene)
        ordered = planner._rank_exits(candidates, scene)
        self.assertEqual(len(ordered), len(candidates))
        self.assertEqual({(c["direction"], c["map_id"]) for c in ordered},
                         {(c["direction"], c["map_id"]) for c in candidates})

    def test_explore_call_without_ranker_is_unchanged(self) -> None:
        from agent.planner import QuestPlanner

        scene = {"map_id": HERE_MAP, "map": {"map_id": HERE_MAP, "exits": EXITS}}
        without = QuestPlanner._explore_call({}, scene)
        with_none = QuestPlanner._explore_call({}, scene, rank=None)
        self.assertEqual(without, with_none)


if __name__ == "__main__":
    unittest.main()
