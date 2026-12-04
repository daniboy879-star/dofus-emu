"""The exploration quota buys losing samples without letting unsafe fights through.

The guard only authorises fights it expects to win, so the live ledger had 13
resolved outcomes and 13 wins on 2026-12-04 -- a one-class set that
`fit_calibrator` refuses. These tests pin the two properties that make the quota
safe to use: it never overrides a missing measurement or the boss opt-in, and one
board gets one verdict however often it is re-estimated.
"""
import unittest
from unittest import mock

from combat import fight_estimate as fe

# Same five keys `combat/encounter/labels.py` builds; duplicated rather than
# imported because that module pulls in jax and this test must run without it.
ELEMENTS = ("neutral", "earth", "fire", "water", "air")


def player(level=50, damage=60.0, hp=1000.0):
    return fe.PlayerFacts(
        level=level, current_hp=hp, max_hp=hp, ap=6,
        dpt_by_element={"fire": damage} if damage > 0 else {},
        damage_lines=1 if damage > 0 else 0, heal_per_turn=0.0,
        resist_percent={name: 0.0 for name in ELEMENTS},
        missing=[], notes=[])


def enemy(levels, boss=False):
    members = [
        fe.EnemyMember(
            monster_id=100 + index, name=f"monster:{100 + index}",
            level=level, hp=200.0, ap=6,
            resist_percent={name: 0.0 for name in ELEMENTS},
            fixed_res=0.0, is_boss=boss)
        for index, level in enumerate(levels)
    ]
    return fe.EnemyFacts(group_id=-1, members=members, missing=[], notes=[])


def estimate(target, rate, boss=False):
    with mock.patch.object(fe, "BOOTSTRAP_EXPLORE_RATE", rate):
        return fe.estimate_from_facts(player(), target, bootstrap=True)


class ExplorationQuotaTest(unittest.TestCase):
    def test_default_rate_is_off(self):
        self.assertEqual(fe.BOOTSTRAP_EXPLORE_RATE, 0.0)
        verdict = estimate(enemy([53]), 0.0)
        self.assertFalse(verdict["allowed"])
        self.assertIn("bootstrap refused", verdict["blocked_reason"])
        self.assertFalse(verdict["exploration"])

    def test_full_rate_authorises_a_near_miss_level_gap(self):
        verdict = estimate(enemy([52]), 1.0)  # two levels over a zero-level gap
        self.assertTrue(verdict["allowed"])
        self.assertEqual(verdict["authorization"], "exploration")
        self.assertTrue(verdict["exploration"])
        self.assertIsNone(verdict["blocked_reason"])
        self.assertIn("group level 52", verdict["exploration_of"])
        self.assertTrue(any("exploration authorisation" in note
                            for note in verdict["assumptions"]))

    def test_a_far_miss_is_not_explored(self):
        verdict = estimate(enemy([60]), 1.0)  # ten levels over the gap
        self.assertFalse(verdict["allowed"])
        self.assertFalse(verdict["exploration"])

    def test_several_failed_rules_are_not_a_near_miss(self):
        # Two levels over AND four members: the envelope is not being fussy, the
        # fight is a bad idea, so a full rate still refuses it.
        verdict = estimate(enemy([52, 52, 52, 52]), 1.0)
        self.assertFalse(verdict["allowed"])
        self.assertFalse(verdict["exploration"])

    def test_group_size_is_never_explored(self):
        # 4-member groups win 10.4% of the time in the corpus; that rule is right.
        verdict = estimate(enemy([50, 50, 50, 50]), 1.0)
        self.assertFalse(verdict["allowed"])
        self.assertFalse(verdict["exploration"])
        self.assertIn("members is more than", verdict["blocked_reason"])

    def test_boss_is_never_explored(self):
        verdict = estimate(enemy([53], boss=True), 1.0)
        self.assertFalse(verdict["allowed"])
        self.assertIn("opt-in", verdict["blocked_reason"])
        self.assertFalse(verdict["exploration"])

    def test_missing_measurement_is_never_explored(self):
        # A board with no damaging spell is refused upstream as "insufficient
        # data", before the envelope is even consulted. The point of the test is
        # that a full exploration rate does not rescue it either way.
        with mock.patch.object(fe, "BOOTSTRAP_EXPLORE_RATE", 1.0):
            blind = fe.estimate_from_facts(player(damage=0.0), enemy([50]),
                                           bootstrap=True)
        self.assertFalse(blind["allowed"])
        self.assertFalse(blind["exploration"])
        self.assertIn("insufficient data", blind["blocked_reason"])

    def test_empty_group_is_refused_without_raising(self):
        # `_member_levels` returns [] for an empty group, and the envelope now
        # evaluates every rule instead of stopping at the first, so this is the
        # regression that would turn a refusal into a ValueError.
        verdict = estimate(enemy([]), 1.0)
        self.assertFalse(verdict["allowed"])
        self.assertFalse(verdict["exploration"])
        self.assertIn("insufficient data", verdict["blocked_reason"])
        # And the standalone helper, called directly, still refuses rather than
        # raising on `max([])`.
        self.assertEqual(
            fe._bootstrap_refusal(player(), enemy([]), 1.0, 0.9, 0.0, 3.0, False),
            "no group members")

    def test_one_board_gets_one_verdict(self):
        target = enemy([52, 51])
        first = estimate(target, 0.5)
        for _ in range(5):
            again = estimate(target, 0.5)
            self.assertEqual(first["authorization"], again["authorization"])
            self.assertEqual(first["blocked_reason"], again["blocked_reason"])

    def test_raising_the_rate_only_adds_boards(self):
        # A threshold on one uniform is nested: whatever 0.3 authorises, 0.6
        # authorises too, so a rate change never reshuffles earlier verdicts.
        targets = [enemy([50 + gap]) for gap in (1, 2)]
        low = [estimate(target, 0.3)["allowed"] for target in targets]
        high = [estimate(target, 0.6)["allowed"] for target in targets]
        for narrow, wide in zip(low, high):
            self.assertTrue(wide or not narrow)


if __name__ == "__main__":
    unittest.main()
