"""Regression cases for the probability metrics used by both offline benchmarks."""

import math
import unittest

import numpy as np

from combat.metrics import auc, ece


class BenchmarkMetricsTest(unittest.TestCase):
    def test_auc_awards_half_credit_for_ties(self):
        labels = np.array([0, 1, 0, 1])
        scores = np.array([0.0, 0.5, 0.5, 1.0])
        self.assertEqual(auc(labels, scores), 0.875)
        self.assertTrue(math.isnan(auc(np.ones(4), scores)))

    def test_calibration_includes_probability_one(self):
        labels = np.array([0, 1, 0])
        probabilities = np.array([0.0, 0.5, 1.0])
        self.assertAlmostEqual(ece(labels, probabilities), 0.5)
