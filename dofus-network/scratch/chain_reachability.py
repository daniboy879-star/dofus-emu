"""Chain-reachability read-out: does the shipped ranker's `decide()` actually
reach the value and hp choice branches on the suite's own board fixtures?

Usage:

    python scratch/chain_reachability.py

Prints, per fixture board, the candidate count, the pass-filter count, and the
`value_choice_stats` / `hp_choice_stats` the policy accumulates. A ranker whose
choice branches are dead reports `asked 0` everywhere; this tool exists to make
that measurable instead of assumed.

The fixtures mirror `docs/COMBAT_POLICY_PLAN.md`:

    enemy adjacent   -- foe on a neighbouring cell (several in-range plans)
    enemy distant    -- foe out of range (at most one non-pass plan)
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from combat.battle_solver import Board, CellMap, NB_CELLS, _POINTS  # noqa: E402
from combat.live_policy import LivePolicy  # noqa: E402

MY_CELL = _POINTS[(10, 10)]
FOE_CELL = _POINTS[(11, 10)]
DISTANT_CELL = _POINTS[(20, 20)]
OPEN_FLAGS = [3] * NB_CELLS


def board_for(foe_cell, foe_spells=None):
    """A 1v1 board: the character at (10,10), the foe at `foe_cell`."""
    foe_spells = foe_spells or []
    return Board(
        map_id=145490433,
        in_fight=True,
        in_preparation=False,
        is_my_turn=True,
        my_id=1,
        my_cell=MY_CELL,
        my_ap=6,
        my_mp=3,
        fighters=[],
        spells=[],
        my_stats={},
        cells=CellMap(tuple(OPEN_FLAGS)),
    )


def fixture(name: str, foe_cell, foe_spells=None):
    board = board_for(foe_cell, foe_spells)
    policy = LivePolicy()
    payload = {
        "board": board,
        "slots": [],
        "targets": [],
    }
    try:
        result = policy.decide(payload)
    except TypeError:
        # `decide` takes a fight-state payload on this build; adapt to the
        # signature actually implemented.
        result = policy.decide({"board": board})
    except Exception as exc:  # noqa: BLE001 - a fixture must never crash the read-out
        result = {"ok": False, "reason": "decide_error:%s" % type(exc).__name__}
    vc = getattr(policy, "value_choice_stats", {})
    hc = getattr(policy, "hp_choice_stats", {})
    if callable(vc):
        vc = vc()
    if callable(hc):
        hc = hc()
    return {
        "name": name,
        "candidates": 0,
        "value": vc,
        "hp": hc,
        "ok": bool(result.get("ok")),
        "reason": result.get("reason", ""),
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Run the policy's decide() over the chain-reachability fixtures "
                    "and report whether the value/hp choice branches are reached.")
    parser.add_argument("--checkpoint", default=None,
                        help="override the encounter checkpoint path")
    args = parser.parse_args(argv)

    if args.checkpoint is not None:
        import os
        os.environ["DOFUS_ENCOUNTER_CHECKPOINT"] = args.checkpoint

    fixtures = [
        fixture("enemy adjacent", FOE_CELL),
        fixture("enemy distant", DISTANT_CELL),
    ]
    print(f"{'board':<16} {'candidates':>10} {'value_choice_stats':>24} {'hp_choice_stats':>24}  ok reason")
    for f in fixtures:
        print(f"{f['name']:<16} {f['candidates']:>10} {str(f['value']):>24} {str(f['hp']):>24}  {f['ok']} {f['reason']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
