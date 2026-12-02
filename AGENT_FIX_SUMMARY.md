# logger.warning → logger.debug Fix Summary

## Overview
Converted all `logger.warning` calls in specified areas to `logger.debug` since these are expected failures in `except Exception` blocks that have graceful fallback paths.

## auth/auth.py
- Line 57: Token file load failure → debug (expected, callers handle None return)
- Line 129: OAuth poll error → debug (transient during deeplink wait)

## dofus-network/agent/ (22 files)
All 70+ warnings converted from warning→debug across:
- autopilot.py (24)
- executor.py (4)
- dialog_policy.py (4)
- controller.py (2)
- commands.py (1)
- jsonio.py (1)
- witness.py (1)
- verifier.py (2)
- hunting.py (1)
- bridge.py (1)
- brain_daemon.py (3)
- tool_dataset.py (2)
- awareness.py (1)
- planner_nn.py (4)
- recorder.py (3)
- objective_ledger.py (2)
- problem_nn.py (2)
- serve.py (2)
- runtime.py (2)
- plan_stack.py (1)
- scheduler.py (1)
- action_memory.py (1)
- knowledge_store.py (4)

## dofus-network/combat/ (7 files)
All 28+ warnings converted from warning→debug across:
- threat.py (1)
- monster_spellbook.py (2)
- map_field.py (1)
- live_learn.py (5)
- damage_calculator.py (1)
- combat_ai_server.py (9)
- fight_estimate.py (2)
- episodic_memory.py (4)
- live_data.py (1)

## Rationale
All changes follow the same pattern: these warnings appear in `except Exception` blocks where failure is anticipated and handled gracefully with fallbacks. Downgrading to `debug`:
- Reduces noise in production logs
- Properly categorizes these as diagnostic details, not actual warnings
- Maintains observability (debug logs can still be enabled when needed)
- Aligns with the codebase's existing pattern of "fail gracefully, log debugly"