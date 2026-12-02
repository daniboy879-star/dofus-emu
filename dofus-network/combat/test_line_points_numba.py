"""Numba's line_points kernel must match the client's getLine exactly.

line_points decides line of sight, so one disagreeing cell is a gameplay bug.
There is no Python fallback in the product now: this suite keeps an independent
pure-Python copy of the client port only as the test oracle. The compiled kernel
is installed from prebuilt Numba/llvmlite wheels on both Linux and Windows, so
this suite runs everywhere and never skips for a missing compiler.
"""

import itertools
import math
import random
import unittest

from combat import battle_solver as bs


def _js_round(value):
    """Math.round semantics (half toward +infinity), not Python's banker's rounding."""
    return math.floor(value + 0.5)


def _oracle(x1, y1, x2, y2):
    """Pure-Python getLine port, used only to check the compiled implementation."""
    out = []
    sx, sy = x1 + 0.5, y1 + 0.5
    cx, cy = x2 + 0.5, y2 + 0.5
    if abs(sx - cx) == abs(sy - cy):
        steps = int(abs(sx - cx))
        dx = 1 if cx > sx else -1
        dy = 1 if cy > sy else -1
        for _ in range(steps):
            out.append((math.floor(sx + dx), math.floor(sy + dy)))
            sx += dx
            sy += dy
        return out

    along, across = "y", "x"
    if abs(sx - cx) > abs(sy - cy):
        along, across = "x", "y"
    pos = {"x": sx, "y": sy}
    end = {"x": cx, "y": cy}
    steps = int(abs(pos[along] - end[along]))
    step = {"x": 0.0, "y": 0.0}
    step[along] = 1.0 if end[along] >= pos[along] else -1.0
    if steps == 0:
        return out
    step[across] = (abs(pos[across] - end[across]) / steps
                    if end[across] > pos[across]
                    else -abs(pos[across] - end[across]) / steps)
    for _ in range(steps):
        low = _js_round(1e4 * pos[across] + 5e3 * step[across]) / 1e4
        high = _js_round(1e4 * pos[across] + 1.5e4 * step[across]) / 1e4
        if math.floor(low) == math.floor(high):
            cells = [math.floor(pos[across] + step[across])]
            if low == cells[0] and high < cells[0]:
                cells = [math.ceil(pos[across] + step[across])]
            if high == cells[0] and low < cells[0]:
                cells = [math.ceil(pos[across] + step[across])]
        elif math.ceil(low) == math.ceil(high):
            cells = [math.ceil(pos[across] + step[across])]
            if low == cells[0] and high < cells[0]:
                cells = [math.floor(pos[across] + step[across])]
            if high == cells[0] and low < cells[0]:
                cells = [math.floor(pos[across] + step[across])]
        else:
            cells = [math.floor(low), math.floor(high)]
        for value in cells:
            if along == "x":
                out.append((math.floor(pos["x"] + step["x"]), value))
            else:
                out.append((value, math.floor(pos["y"] + step["y"])))
        pos["x"] += step["x"]
        pos["y"] += step["y"]
    return out


class NumbaLinePointsAgrees(unittest.TestCase):
    def assert_same(self, x1, y1, x2, y2):
        expected = _oracle(x1, y1, x2, y2)
        actual = bs.line_points(x1, y1, x2, y2)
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
        # diagonal, and both zero-delta axes.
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

    def test_public_wrapper_uses_the_compiled_kernel(self):
        cache_clear = getattr(bs.line_points, "cache_clear", None)
        if cache_clear is not None:
            cache_clear()
        args = (1, -4, 12, 7)
        self.assertEqual(bs.line_points(*args), _oracle(*args))
        self.assertEqual(bs.line_points(*args), bs.line_points(*args))

    def test_no_python_fallback_is_exposed(self):
        # The whole point of the change: no native module import and no Python
        # implementation that can silently take over when a wheel is missing.
        self.assertFalse(hasattr(bs, "_native_line_points"))
        self.assertFalse(hasattr(bs, "_line_points_python"))
        self.assertTrue(hasattr(bs, "_line_points_numba"))


if __name__ == "__main__":
    unittest.main()
