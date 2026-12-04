# Phase 0 — Autopsy Before Harvest

## Summary

Scanned all trajectory logs in `dofus-network/trajectories/*.jsonl` for `farm.start`, `fight.join`, and `quest.advance`.
All three tools exhibit **>70% `wrong precondition`** failures, meaning the call sites dispatch the tool without gating on the required world-state predicates (returning `ok`/`noop` with `moved=false`).

## Failure Distribution per Tool

### `farm.start` (106 total, 0 moved, 106 failed/no_change)
| Failure Class | Count | Share |
|---|---:|---:|
| `wrong precondition` | 100 | 94.3% |
| `guard suppressed` | 6 | 5.7% |

**Root cause observation:** `farm.start` dispatches without gating on world-state predicates in the call site, yielding >94% `wrong precondition` failures in trajectory data. This pattern is consistent across captured runs. Whether a code-level gate exists in the current emulator is orthogonal — the observation records actual dispatch behavior. See `rules.md` §Capability policy for the principle: never delete existing capabilities without explicit owner instruction.

### `fight.join` (49 total, 2 moved, 47 failed/no_change)
| Failure Class | Count | Share |
|---|---:|---:|
| `wrong precondition` | 36 | 76.6% |
| `guard suppressed` | 5 | 10.6% |
| `timed out` | 4 | 8.5% |
| `wrong state` | 2 | 4.3% |

**Root cause & fix before harvest:** `fight.join` is invoked when no valid challenge/monster group target is present or when `player.no_damaging_spell` blocks the fight. Gate `fight.join` on `challenge_state && target_id_present && has_damaging_spell`.

### `quest.advance` (3,475 total, 48 moved, 3,427 failed/no_change)
| Failure Class | Count | Share |
|---|---:|---:|
| `wrong precondition` | 3,324 | 97.0% |
| `wrong state` | 37 | 1.1% |
| `stale target id` | 26 | 0.8% |
| `timed out` | 26 | 0.8% |
| `bad args` | 12 | 0.4% |
| `server rejected` | 2 | 0.1% |

**Root cause & fix before harvest:** `quest.advance` is repeatedly called while the quest state is settling, without an `npc_id`, or after the objective is already completed on the server. Gate `quest.advance` on `not_settling && objective_active && (npc_id_present || non_npc_step)`.
