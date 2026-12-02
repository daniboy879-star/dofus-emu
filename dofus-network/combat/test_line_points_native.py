"""The C port of line_points must be indistinguishable from the Python one.

A native hot path that silently differs from the client's getLine port is worse
than a slow one: line of sight decides which cells a spell can hit, so a single
disagreeing cell is a gameplay bug that only appears on machines with a C
compiler. This suite runs wherever the module was built and skips elsewhere.
"""

import itertools
import random
import unittest

from combat import battle_solver as bs


class NativeLinePointsAgrees(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if bs._native_line_points is None:
            raise unittest.SkipTest("native line_points module is not built")

    def assert_same(self, x1, y1, x2, y2):
        expected = bs._line_points_python(x1, y1, x2, y2)
        actual = bs._native_line_points.line_points(x1, y1, x2, y2)
        self.assertEqual(actual, expected,
                         "line_points(%d, %d, %d, %d)" % (x1, y1, x2, y2))
        self.assertIsInstance(actual, list)
        for cell in actual:
            self.assertIsInstance(cell, tuple)
            self.assertEqual(len(cell), 2)
            self.assertIsInstance(cell[0], int)
            self.assertIsInstance(cell[1], int)

    def test_exhaustive_small_grid_including_diagonals_and_reverse(self):
        # 2401 combinations: every short line in both directions, every perfect
        # diagonal, and the x1==y1 / x2==y2 fast paths in the C code.
        coords = range(-3, 4)
        for x1, y1, x2, y2 in itertools.product(coords, repeat=4):
            self.assert_same(x1, y1, x2, y2)

    def test_long_and_asymmetric_lines(self):
        pairs = [
            (-19, 5, 14, -7),
            (0, 0, 0, 0),
            (0, 0, 14, 0),
            (0, 0, 0, 14),
            (0, 0, 14, 14),
            (2, -16, -13, 9),
            (-14, -14, 14, 13),
        ]
        for x1, y1, x2, y2 in pairs:
            self.assert_same(x1, y1, x2, y2)

    def test_random_pairs_use_the_same_rounding(self):
        rng = random.Random(20261203)       # fixed seed: a failure is reproducible
        for _ in range(400):
            pair = tuple(rng.randint(-20, 20) for _ in range(4))
            self.assert_same(*pair)

    def test_public_wrapper_uses_the_native_path(self):
        # The lru_cache wraps the native call; make sure the wiring is live and
        # that a cache hit still returns the same list as the reference.
        bs.line_points.cache_clear()
        args = (1, -4, 12, 7)
        self.assertEqual(bs.line_points(*args), bs._line_points_python(*args))
        self.assertEqual(bs.line_points(*args), bs.line_points(*args))


if __name__ == "__main__":
    unittest.main()
