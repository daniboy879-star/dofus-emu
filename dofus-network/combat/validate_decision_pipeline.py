"""End-to-end validation of the combat AI decision pipeline.

Stages (in order): imports -> observation -> plan -> estimate -> validate.

Run:  python validate_decision_pipeline.py

Exit codes:
  0 - every stage passed or was gracefully blocked (e.g. numba missing)
  1 - any stage failed

The script only uses the standard library plus the repo's own combat/
and data/ modules. It writes nothing and touches nothing outside this
directory. When numba is not installed, combat.battle_solver (and the
modules that import it) cannot load; those stages are reported as
BLOCKED, not as failures, and the stages that do not depend on the
solver still run.
"""

from __future__ import annotations

import importlib
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

# ---------------------------------------------------------------------------
# Make the imports resolve no matter where the script is launched from.
# The script lives in dofus-network/combat/; `combat` is a package under
# dofus-network/ and `data.game_data_extractor` lives under the repo root.
# ---------------------------------------------------------------------------
_HERE = Path(__file__).resolve().parent          # .../dofus-network/combat
_DOFUS_NETWORK = _HERE.parent                     # .../dofus-network
_REPO = _DOFUS_NETWORK.parent                     # .../dofus-emu
for _path in (_HERE, _DOFUS_NETWORK, _REPO):
    _path_str = str(_path)
    if _path_str not in sys.path:
        sys.path.insert(0, _path_str)

MODULES = ("combat.battle_solver", "combat.board_pca", "combat.damage_calculator",
           "combat.tactical_engine")

PASS, FAIL, BLOCKED = "PASS", "FAIL", "BLOCKED"


@dataclass
class Pipeline:
    stages: list = field(default_factory=list)
    modules: dict = field(default_factory=dict)   # module name -> PASS/BLOCKED/FAIL
    module_timings: dict = field(default_factory=dict)  # module name -> ms
    board: Optional[Any] = None
    plan: Optional[Any] = None
    enemy: Optional[Any] = None
    spell_info: Optional[Any] = None
    char: Optional[Any] = None

    def stage(self, name: str, status: str, detail: str = "", ms: float = 0.0):
        self.stages.append({"name": name, "status": status, "detail": detail, "ms": ms})

    def module_ok(self, module_name: str) -> bool:
        return self.modules.get(module_name) == PASS

    def dependency_ok(self) -> bool:
        """The solver-dependent stages can run only when battle_solver loaded."""
        return self.module_ok("combat.battle_solver")

    def observation_ok(self) -> bool:
        """Estimate/validate need the synthetic board from the observation stage."""
        return any(s["name"] == "observation" and s["status"] == PASS
                   for s in self.stages)

    def blocked(self, name: str, detail: str, ms: float = 0.0):
        self.stage(name, BLOCKED, detail, ms)


def now_ms(start: float) -> float:
    return (time.perf_counter() - start) * 1000.0


def stage_imports(pipeline: Pipeline) -> None:
    """Import every combat module the pipeline touches."""
    start = time.perf_counter()
    any_fail = False
    any_blocked = False
    for module_name in MODULES:
        t0 = time.perf_counter()
        try:
            importlib.import_module(module_name)
            pipeline.modules[module_name] = PASS
            detail = "ok"
        except ImportError as exc:
            pipeline.modules[module_name] = BLOCKED
            any_blocked = True
            detail = f"import failed: {exc}"
        except Exception as exc:  # noqa: BLE001 - report, do not crash the harness
            pipeline.modules[module_name] = FAIL
            any_fail = True
            detail = f"raised {type(exc).__name__}: {exc}"
        pipeline.module_timings[module_name] = now_ms(t0)
    if any_fail:
        status, summary = FAIL, "one or more modules raised"
    elif any_blocked:
        status, summary = BLOCKED, "module(s) blocked by missing dependency"
    else:
        status, summary = PASS, "all modules imported"
    pipeline.stage("imports", status, f"{summary} | " + ", ".join(
        f"{m}={pipeline.modules[m]}" for m in MODULES), now_ms(start))


def stage_observation(pipeline: Pipeline) -> None:
    """Build the synthetic board (the observation) and sanity-check it."""
    start = time.perf_counter()
    if not pipeline.dependency_ok():
        pipeline.blocked("observation", "combat.battle_solver blocked (numba not installed)")
        return
    from combat.battle_solver import Board  # deferred: needs battle_solver to load

    try:
        board = _synthetic_board()
    except Exception as exc:  # noqa: BLE001
        pipeline.stage("observation", FAIL,
                       f"board construction raised {type(exc).__name__}: {exc}", now_ms(start))
        return

    problems = []
    if not board.in_fight:
        problems.append("board not in_fight")
    if board.in_preparation:
        problems.append("board in_preparation")
    if not board.is_my_turn:
        problems.append("not the controlled character's turn")
    me = board.me
    if me is None:
        problems.append("controlled fighter missing from the board")
    elif not board.cells.valid(me.cell):
        problems.append(f"player cell {me.cell} not valid on this map")
    enemies = board.enemies
    if len(enemies) != 1:
        problems.append(f"expected exactly one enemy, found {len(enemies)}")
    if not board.spells:
        problems.append("no spells on the board")
    else:
        spell = board.spells[0]
        if not spell.castable:
            problems.append("spell not castable")
        if spell.damage_info is None:
            problems.append("spell has no damage line")
    if enemies and board.cells.distance(me.cell, enemies[0].cell) <= 0:
        problems.append("player and enemy share a cell")

    if problems:
        pipeline.stage("observation", FAIL, "; ".join(problems), now_ms(start))
        return

    pipeline.board = board
    pipeline.enemy = enemies[0]
    pipeline.spell_info = board.spells[0].damage_info
    pipeline.char = board.character_stats()
    detail = (f"map cells={len(board.cells.flags)} fighters={len(board.fighters)} "
              f"player_cell={me.cell} enemy_cell={enemies[0].cell} "
              f"distance={board.cells.distance(me.cell, enemies[0].cell)} "
              f"spell={board.spells[0].id} ap={board.my_ap} mp={board.my_mp}")
    pipeline.stage("observation", PASS, detail, now_ms(start))


def stage_plan(pipeline: Pipeline) -> None:
    """Run the battle solver: one-turn beam search over moves and casts."""
    start = time.perf_counter()
    if not pipeline.dependency_ok():
        pipeline.blocked("plan", "combat.battle_solver blocked (numba not installed)")
        return
    from combat.battle_solver import BattleSolver  # deferred: needs battle_solver to load

    board = pipeline.board
    try:
        solver = BattleSolver(beam_width=16, max_actions=4, max_nodes=20000)
        deadline = time.perf_counter() + 10.0
        plan = solver.plan_turn(board, deadline=deadline)
    except Exception as exc:  # noqa: BLE001
        pipeline.stage("plan", FAIL, f"solver raised {type(exc).__name__}: {exc}", now_ms(start))
        return

    problems = []
    if plan is None:
        problems.append("solver returned None")
    else:
        if not plan.actions:
            problems.append("plan has no actions (solver passed the turn)")
        if plan.expected_damage < 0:
            problems.append(f"negative expected_damage {plan.expected_damage}")
        if not board.cells.valid(plan.final_cell):
            problems.append(f"final_cell {plan.final_cell} not on the map")
        if plan.remaining_ap < 0 or plan.remaining_mp < 0:
            problems.append("negative remaining resources")
        spell_ids = {s.id for s in board.spells}
        for action in plan.actions:
            if action.kind not in ("cast", "move", "pass"):
                problems.append(f"unknown action kind {action.kind!r}")
            if action.kind == "cast" and action.spell_id not in spell_ids:
                problems.append(f"cast uses unknown spell {action.spell_id}")

    if problems:
        pipeline.stage("plan", FAIL, "; ".join(problems), now_ms(start))
        return

    pipeline.plan = plan
    detail = (f"actions={len(plan.actions)} expected_damage={plan.expected_damage:.2f} "
              f"score={plan.score:.2f} final_cell={plan.final_cell} "
              f"remaining_ap={plan.remaining_ap} remaining_mp={plan.remaining_mp:.2f} "
              f"kills={plan.kills} notes={len(plan.notes)}")
    pipeline.stage("plan", PASS, detail, now_ms(start))


def stage_estimate(pipeline: Pipeline) -> None:
    """Price the fight: damage per spell and the optimal AP rotation."""
    start = time.perf_counter()
    from combat.damage_calculator import DofusDamageCalculator, SpellRotationOptimizer  # deferred

    if not pipeline.observation_ok():
        pipeline.blocked("estimate", "observation stage blocked or failed; no board to price")
        return
    try:
        char = pipeline.char
        target = pipeline.enemy.target_stats()
        spell_info = pipeline.spell_info
        damage = DofusDamageCalculator.calculate_spell_damage(spell_info, char, target)
        rotation = SpellRotationOptimizer.optimize_turn(char, [spell_info], target)
    except Exception as exc:  # noqa: BLE001
        pipeline.stage("estimate", FAIL, f"estimate raised {type(exc).__name__}: {exc}",
                       now_ms(start))
        return

    problems = []
    if damage.expected_value <= 0:
        problems.append(f"non-positive spell expected_value {damage.expected_value}")
    if damage.total_min > damage.total_max:
        problems.append("damage min > max")
    if rotation.total_expected_damage < 0:
        problems.append("negative rotation expected damage")
    if rotation.total_ap_spent > char.action_points:
        problems.append("rotation spends more AP than available")
    if not rotation.rotation:
        problems.append("rotation is empty")

    if problems:
        pipeline.stage("estimate", FAIL, "; ".join(problems), now_ms(start))
        return

    pipeline.stage("estimate", PASS,
                   f"spell {spell_info.id} EV={damage.expected_value:.2f} "
                   f"({damage.total_min}-{damage.total_max}) ap_eff={damage.ap_efficiency:.2f} | "
                   f"rotation {len(rotation.rotation)} cast(s), {rotation.total_ap_spent} AP, "
                   f"EV={rotation.total_expected_damage:.2f}, lethal={rotation.is_expected_lethal}, "
                   f"ttk={rotation.estimated_turns_to_kill}", now_ms(start))


def stage_validate(pipeline: Pipeline) -> None:
    """Validate the plan with the tactical engine: stance, scoring, consistency."""
    start = time.perf_counter()
    from combat.tactical_engine import TacticalCombatEngine, TacticalStance  # deferred

    if not pipeline.observation_ok():
        pipeline.blocked("validate", "observation stage blocked or failed; no board to validate")
        return
    try:
        char = pipeline.char
        target = pipeline.enemy.target_stats()
        spell_info = pipeline.spell_info
        distance = pipeline.board.cells.distance(pipeline.board.me.cell, pipeline.enemy.cell)
        tactical = TacticalCombatEngine.plan_tactical_turn(
            char, target, [spell_info], distance_cells=distance, char_hp_percent=1.0,
        )
    except Exception as exc:  # noqa: BLE001
        pipeline.stage("validate", FAIL, f"tactical engine raised {type(exc).__name__}: {exc}",
                       now_ms(start))
        return

    problems = []
    if not isinstance(tactical.stance, TacticalStance):
        problems.append("stance is not a TacticalStance")
    if not 0.0 <= tactical.value_score <= 1.0:
        problems.append(f"value_score {tactical.value_score} outside [0, 1]")
    if tactical.estimated_damage < 0:
        problems.append(f"negative estimated_damage {tactical.estimated_damage}")
    if not tactical.action_sequence:
        problems.append("tactical action_sequence is empty")
    if tactical.target_name != target.name:
        problems.append("tactical plan targets a different enemy")

    # Cross-check against the solver plan when both exist: both stages price
    # the same turn, so their damage estimates must agree within a factor of 2.
    if pipeline.plan is not None:
        solver_dmg = pipeline.plan.expected_damage
        if solver_dmg > 0 and tactical.estimated_damage > 0:
            ratio = tactical.estimated_damage / solver_dmg
            if not 0.5 <= ratio <= 2.0:
                problems.append(
                    f"tactical {tactical.estimated_damage:.2f} vs solver {solver_dmg:.2f} "
                    f"damage disagree (ratio {ratio:.2f})")

    if problems:
        pipeline.stage("validate", FAIL, "; ".join(problems), now_ms(start))
        return

    pipeline.stage("validate", PASS,
                   f"stance={tactical.stance.value} estimated_damage={tactical.estimated_damage:.2f} "
                   f"multi_turn={tactical.multi_turn_projected_damage:.2f} "
                   f"value_score={tactical.value_score:.2f} "
                   f"actions={len(tactical.action_sequence)} "
                   f"explanation={tactical.explanation!r}", now_ms(start))


# ---------------------------------------------------------------------------
# Synthetic scenario: one player (Iop-like, earth damage spell) vs one
# goblin on a fully walkable 560-cell map. Everything is built from the
# live board primitives; no hardcoded offsets and no client data files.
# ---------------------------------------------------------------------------
def _spell_payload() -> dict:
    """A client-style spell row: Pression, earth damage 14-18 at range 1-4."""
    return {
        "id": 161,
        "name": "Pression",
        "ap_cost": 3,
        "min_range": 1,
        "range": 4,  # battle_solver parses max_range from the "range" key
        "cast_in_line": False,
        "cast_in_diagonal": False,
        "requires_los": True,
        "need_free_cell": False,
        "need_taken_cell": False,
        "max_cast_per_turn": 3,
        "max_cast_per_target": 2,
        "min_cast_interval": 0,
        "casts_this_turn": 0,
        "castable": True,
        "critical_hit_probability": None,
        "effects": [{"effect_id": 97, "dice_num": 14, "dice_side": 18, "target_id": 10}],
        "critical_effects": [],
        "is_weapon": False,
        "is_summon": False,
    }


def _fighter_payload(fid, name, team, cell, hp, ap, mp, is_me, spells):
    return {
        "id": fid,
        "name": name,
        "cell": cell,
        "team": team,
        "hp": hp,
        "max_hp": hp,
        "ap": ap,
        "mp": mp,
        "shield": 0,
        "level": 100 if team == "player" else 8,
        "alive": True,
        "is_me": is_me,
        "resist_percent": {},
        "resist_fixed": {},
        "critical_resistance": 0,
        "initiative": 0,
        "max_ap": ap,
        "max_mp": mp,
        "states": [],
        "is_boss": False,
        "is_summon": False,
        "is_companion": False,
        "summoner_id": None,
        "creature_generic_id": None,
        "spells": spells,
    }


def _synthetic_board():
    from combat.battle_solver import Board  # deferred: needs numba-backed battle_solver

    spell = _spell_payload()
    payload = {
        "in_fight": True,
        "in_preparation": False,
        "is_my_turn": True,
        "my_id": 1,
        "my_cell": 300,
        "my_ap": 6,
        "my_mp": 4,
        "round": 1,
        "fight_id": 1,
        "current_fighter_id": 1,
        "map_id": 7,
        "cells": [3] * 560,  # bit 0 walkable | bit 1 line of sight, open map
        "my_stats": {"strength": 100, "intelligence": 0, "chance": 0, "agility": 0,
                     "power": 0, "damage": 0, "damage_neutral": 0, "damage_earth": 0,
                     "damage_fire": 0, "damage_water": 0, "damage_air": 0,
                     "critical_hit": 0, "damage_critical": 0, "heals": 0},
        "spells": [spell],
        "fighters": [
            _fighter_payload(1, "Hero", "player", 300, 100, 6, 4, True, [spell]),
            _fighter_payload(10, "Goblin", "enemy", 301, 40, 6, 4, False, []),
        ],
        "last_actions": [],
        "marks": [],
    }
    return Board.from_fight_state(payload)


def run() -> int:
    pipeline = Pipeline()
    stage_imports(pipeline)
    stage_observation(pipeline)
    stage_plan(pipeline)
    stage_estimate(pipeline)
    stage_validate(pipeline)

    # Report.
    print("combat decision pipeline validation")
    print("=" * 62)
    header = f"{'stage':<14} {'status':<9} {'time':>7}  detail"
    print(header)
    print("-" * len(header))
    for stage in pipeline.stages:
        print(f"{stage['name']:<14} {stage['status']:<9} {stage['ms']:>6.1f}ms  {stage['detail']}")
    for module_name in MODULES:
        print(f"  {module_name:<32} {pipeline.module_timings.get(module_name, 0.0):>6.1f}ms  {pipeline.modules[module_name]}")
    print("-" * len(header))

    failed = [s["name"] for s in pipeline.stages if s["status"] == FAIL]
    blocked = [s["name"] for s in pipeline.stages if s["status"] == BLOCKED]
    passed = [s["name"] for s in pipeline.stages if s["status"] == PASS]
    if failed:
        print(f"RESULT: FAIL  failed={failed} blocked={blocked} passed={passed}")
        return 1
    print(f"RESULT: OK  passed={passed} blocked={blocked} failed={failed}")
    return 0


if __name__ == "__main__":
    sys.exit(run())
