# G71-G100 audit (offline)

Scope: `dofus-network/docs/KNOWN_GAPS.md` entries G71-G100, including the documented G98-G100 identifier collisions. KNOWN_GAPS.md was **not** edited. No forbidden files were changed.

## Method

- Read G71-G100 body entries from `dofus-network/docs/KNOWN_GAPS.md` (lines ~5084-6480 cover first set; collision set at ~6263/6314/6439).
- Verified presence/status of referenced code/tests with `rg`, `git ls-files`, targeted file reads, and test runs.
- Ran offline tests only (no live client/game).

## Fixes made

1. **`dofus-network/agent/equipment_utils.py` — `worn_slot_for` possible_positions fallback (G99.3 gap)**
   - Issue: G99.3 documents that `_worn_slot_for` falls back to the row's `possible_positions`; the implementation only looked for a worn sibling slot by gid and returned `None` when no sibling was worn. This left `inv.equip` slotless even when the bag row carried the template slot.
   - Fix: capture `possible_positions` from the matched bag row and, when no worn sibling slot is found, return the first valid position as wire-form string. Preserves existing contract (returns `str` or `None`).
   - Evidence: before fix `tools/test_tutorial_dialog_reply.py` failed `test_an_open_window_skips_its_own_dead_press` with `AssertionError: None != 1`; after fix 8/8 pass.

2. **`tools/test_tutorial_dialog_reply.py` — slot wire-form assertion**
   - Issue: test expected `slot == 1` (int) but `inv.equip.slot` schema/worn_slot_for contract is wire-form string (`"1"`).
   - Fix: `assertEqual(call.args.get("slot"), "1", ...)`.

## Offline verification

| Check | Result |
|---|---|
| `python tools/test_tutorial_dialog_reply.py` | 8/8 OK |
| `python tools/test_bridge_port_follow.py` | 3/3 OK |
| `node tools/test_equip_slot_inference.js` | 12/12 OK |
| `node tools/test_door_arrival.js` | 15/15 OK |
| `node tools/test_nav_edge_step_off.js` | 10/10 OK |
| `node tools/test_dialog_close.js` | 13/13 OK |
| `node tools/test_reply_text_fallback.js` | 12/12 OK |
| Regression: `test_npc_map_fact_is_routed`, `test_map_graph_live_wins`, `test_read_streak_is_bounded`, `test_session_report_play_quality`, `test_explore_returns_replay` | OK |

## G71-G100 status (evidence-based)

### First set

| Gap | Status | Notes / evidence |
|---|---|---|
| G71 | Fixed | `PROMOTION_DELTA_POINTS` enforced by `_promotion_ok` in `tools/live_outcome_probe.py:898,1110+`. |
| G72 | Fixed | `_retire_with_budget`, `RETIRE_REPEAT_LIMIT`, `TUTORIAL_PATIENCE_S` present in `agent/autopilot.py`; regression `test_stall_retirement_is_bounded` exists. |
| G73 | Partially mitigated, live-unverified | Entry marked "Not fixed, deliberately" for live cause. HP precondition guard `_dead_for_fight` exists and is wired into all 4 `fight.join` emission sites in `agent/planner.py` (lines ~2416,2442,2922,2977 in working tree). Zero-group/farm path gating and live recurrence remain live questions. |
| G74 | Fixed | NPC map fact routed through `_travel_call`; `test_npc_map_fact_is_routed` passes. |
| G75 | Fixed | `_direction` skips self-edges/blocked; covered by plan_stack tests (entry). |
| G76 | Fixed in code, live-unverified | Door arrival store in page; `tools/test_door_arrival.js` passes (15/15). |
| G77 | Fixed | `_MapGraph.observe` merges live exits; `test_map_graph_live_wins` passes. |
| G78 | Fixed | Read streak bounded; `test_read_streak_is_bounded` passes. |
| G79 | Fixed | Play census reads page-shaped rows / no-verdict handling; `test_session_report_play_quality` passes. |
| G80 | Fixed | Dialog reply/nav settle predicates; `test_settle_waits_for_promised_effect` named in entry. |
| G81 | Fixed | Border-cell step-off; `tools/test_nav_edge_step_off.js` passes (10/10). |
| G82 | Fixed | Close reports sent, not failed; `tools/test_dialog_close.js` passes (13/13). |
| G83 | Fixed | Explore avoids return edge; `test_explore_returns_replay` passes. |
| G84 | Fixed | Session report reads inner page refusal; `test_session_report_play_quality` passes. |
| G85 | Fixed | Single-reply text fallback; `tools/test_reply_text_fallback.js` passes (12/12). |
| G86 | Fixed | Level-gate empty-kill-map budget; tests named in entry. |
| G87 | Fixed | Objective travel funnel bounded; tests named in entry. |
| G88 | Fixed | Explore memory; tests named in entry. |
| G89 | Fixed | Normal-build duel harness mirror comparison; tests named in entry. |
| G90 | Observability fixed, behavior live-dependent | `last_no_call` reason recorded; `test_no_call_is_explained` exists in regression. Terminal no-call decision is intentional per entry. |
| G91 | Fixed | Online learn scripted/unknown-members filter; tests named in entry. |
| G92 | Fixed | Corpus rebuilt/stamped; `tools/data_janitor.py` checks; entry notes labeler_sha follow-up. |
| G93 | Open (data/volume), not offline-fixable | Cleaned live corpus small/out of coverage; move head gate refuses on calibration/rows. Needs live non-tutorial volume. |
| G94 | Fixed | `objectives_done` published alongside step-index sum; session/progress report updated. |
| G95 | Resolved on this tree (per entry re-measure) | Named files tracked; `git ls-files` confirms representative tracked files. Not a code fix performed here. |
| G96 | Partly closed, remainder not offline-fixable here | Evidence capture landed; raw autopilot rows still outside repo and capture requires machine with live logs. |
| G97 | Fixed | Log newline/write+reader salvage in `agent/jsonio.iter_rows` and adopters. |
| G98 | Fixed | Tool CLIs/sys.path/root handling; `test_tools_scripts_find_the_repo_root` named. |
| G99 | Fixed | Planner replay collector append restored; snippet/harness seam guarded. |
| G100 | Fixed | `labeler_sha`/label identity survives cleaning; janitor/cross-file checks. |

### Collision set (KNOWN_GAPS header notes G98-G100 reused)

| Gap | Status | Notes / evidence |
|---|---|---|
| G98 (2026-11-06, bag tutorial stall) | Fixed in code, one deliberate bound remains | French surface aliases, equip after spent press, dialog reply carries npc_id; `tools/test_tutorial_dialog_reply.py` passes (8/8). Entry notes wait-escalation bound is deliberate, not changed. |
| G99 (2026-11-06, inv.equip slot/uid/fallback chain) | Fixed in code, live-unverified | G99.3/G99.4 code fixes described; `tools/test_equip_slot_inference.js` passes (12/12). Found and fixed missing `possible_positions` fallback in `equipment_utils.worn_slot_for` (see Fixes). Running-client live verification still required per entry. |
| G100 (2026-11-07, dialog stall bound) | Fixed | `DIALOG_STALL_LIMIT` closes stalled dialog; covered by `test_a_conversation_that_never_moves_the_objective_is_closed` in `tools/test_tutorial_dialog_reply.py` (passes). |

## Remaining offline-fixable candidates (not changed)

- **G73 live behavior**: HP guard is already present; remaining causes (no-group joins on fresh sessions, fight.join not starting fight) require live observation. No speculative behavior change made.
- **G93/G96**: require live data capture/volume, not offline code edits.
- **G98-collision wait escalation**: entry explicitly says bound is deliberate; changing it needs calibration/product decision.

## Files changed

- `dofus-network/agent/equipment_utils.py`
- `tools/test_tutorial_dialog_reply.py`
- `recon/gaps_G71_G100.md` (this report)
