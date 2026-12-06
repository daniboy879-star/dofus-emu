# Failures and exact errors

Recorded once per approach. No approach is retried unchanged.

## 2026-12-03 — git state and LFS

Command: `git status --short --branch` in `/home/sao/Documents/dofus-emu`

Impact: git-lfs filter-process may fail if git-lfs is not installed. The repository had a history rewrite on 2026-11-07 that reduced `.git` size and moved documents to `docs/archive/`. If LFS is needed, install git-lfs or use `--no-lfs`.

## 2026-12-03 — proto extractor module resolution

Command: `DOFUS_CLIENT_VERSION=e2725d96ce82 node proto/extract_protocol.js`

Cause: `@babel/parser` was installed in `capture/node_modules`, not repo root. Fixed by running with `NODE_PATH=/home/sao/Documents/dofus-emu/capture/node_modules`. The `proto/` directory contains schema extraction tools that require Node.js dependencies from the capture directory.

## 2026-12-03 — guest OAuth authorize blocked by WAF (measured)

Command:

```bash
python3 -c "import requests,..."  # POST /token/create-guest then GET /login/ankama-guest
```

Observed result: `POST /token/create-guest` returned `200` with a guest token. `GET /login/ankama-guest?...` returned `HTTP 202` with an AWS WAF JS challenge page (`window.awsWafCookieDomainList`, challenge script) instead of a code redirect. Headless deeplink watcher (`auth/deeplink.js`, 45s) captured no `dofustouch://authorized` navigation; last URL remained the guest authorize URL.

Impact: fully unattended guest-account provisioning/login is blocked in this environment without a WAF-capable browser solve. Token exchange/refresh code is implemented (`auth/exchange.py`, `auth/refresh.py`, `auth/auth.py`); first-login code capture requires human/browser handoff.

## 2026-12-03 — headless client smoke: no live game WS frames

Command: `DOFUS_INSTANCE=selftest2 ... timeout 30 node capture/driver.js` against `http://127.0.0.1:8765/standalone.html?capture=1&appVersion=3.14.3&buildVersion=1.74.8&versionCode=3014003`

Observed log tail:

```
[driver ...] console.log: [capture] hook installed {"instance":"selftest2","generation":"web-boot","pageSeq":0,"dropped":0,...}
[driver ...] console.log: [CordovaShim] Standalone Cordova environment shim initializing...
[driver ...] console.log: [CordovaShim] Dispatching deviceready event...
[driver ...] log.error: Failed to load resource: the server responded with a status of 404 (Not Found)
[driver ...] duration elapsed, stopping
```

Impact: capture hook installed, but no live Dofus game-server WebSocket frames were captured in the 20s smoke (no authenticated session/live server connectivity). Capture pipeline verified instead with synthetic wire smoke tests (`wire/smoke`, `play_smoke.jsonl`, `playtime.jsonl`, `unknown.jsonl`) and collector kill -9 resume test.

## 2026-12-03 — reconciliation with coverage.md and server scaffold

- **Emulator status**: `coverage.md` now documents that `server/` provides a loopback Primus scaffold (M0 `/__identity`, M3 policy core, verified SMOKE-OK). The original "no emulator in this repository" verdict is outdated; a local scaffold exists.
- **T1–T6 remain UNSUPPORTED** for production client → local session, but the server scaffold is a working foundation for M0/M3 verification.
- **Harness validation**: bridge-based directive POST to `127.0.0.1:8893` is functional; `node harness.js selftest` → `BRIDGE-OK`. Raw-Primus + crypto blockers removed; `login` NOT encrypted; order/names corrected from `client/beautified`; `HelloGame`, `ProtocolRequired`, `CharactersList`, `CharacterSelectedSuccess` all present in current code.
- **Known gaps**: `KNOWN_GAPS.md` G5 (forecaster dark), G6 (verifier head circular), G8 (test gate removed) still apply. M1a-1 (unmodified client + real login, synthetic=false) still not verifiable without production capture.
## 2026-12-06 — live bridge bug hunt (mobile-disguise.js handlers)

Drove the logged-in instance (Myai) through the directive bridge: read tools,
error paths, walks, edge crossings, quest claim, UI windows, fight/farm loop.

Bugs found and fixed in `scripts/mobile-disguise.js` (all verified live after):

- `nav.goto` accepted out-of-range cells: cell 99999 sent a
  `GameMapMovementRequestMessage` and answered ok; session disconnected
  moments later. Now refuses outside the map grid (0..559).
- Two outstanding movements: manual `_movePlayerOnMap` calls (step-off, door
  walk, same-map walk, fight.join, quest talk walk) raced the previous walk's
  confirmation; server answered the second request with
  `GameMapNoMovementMessage` and both walks died. All manual walks now go
  through `_agentWalkCell` (the client's own `cancelMoveAndDo` gate).
- Step-off crossing used `gotoNeighbourMap` for the walk back; that call
  cancels actor movement to retry itself, dropping the step-off callback, so
  the crossing never fired. Replaced with manual walk-back + `_requestMapChange`
  on arrived==cell.
- Fabricated exits: border-geometry inference invented exits where the client
  flags none (map 145490435 bottom). Every inferred cell was refused by the
  server. Inference now only runs when `getChangeMapFlags` is unavailable;
  direction/map fallbacks only fire on doorless-exit interiors.
- Door fallback reported the neighbour id as `to_map` while walking a door to
  a different map. Now reports the door's actual destination.
- `fight.pass` answered ok outside any fight; `nav.follow` answered ok when
  the commander was unavailable. Both now refuse/propagate.
- `ui.close_window` failed on display paths ("grimoire > spells") that
  `getOpenWindows` itself reports; manager keys are plain ids. Suffix stripped.
- FarmBot scope bug: `openFight`/`closeFight` and the `GameFightEndMessage`
  record called `_agentSnapshot`/`_challenges`/`_battleLog` by bare name from
  a scope where they are undefined (`ReferenceError` at every fight end;
  session counters frozen at fights=1/wins=0/xp=0, `last_fight_end` null).
  Now via `window.__agentSnapshot/__agentChallengeList/__agentBattleLog` with
  per-field guards; xp/kamas fall back to the end message's own results;
  monster count recounts after the board loads and falls back to dead
  non-self results. Verified: wins=1, kills=2, xp counted.
- `farm.start` with no monster/resource only arms the bot (character idled
  beside three groups answering ok). Result now carries `armed_only: true`.
- Snapshot `transition.incoming` logged every message twice ('data' envelope
  + named emit), halving the 20-row window. Adjacent twins deduped.

Findings not fixed:

- Edge crossings occasionally fail on first attempt (~1 in 4 hops in the
  southern pocket: walk stops short or server ignores the change); the
  planner's retry/edge-rotation covers this, single-shot callers see ok with
  no map change. Handler now records `walk_stopped_short` evidence.
- Zaap element 513208 never carries a skill in the renderer list we read
  (even adjacent), so `tap.interactive` refuses it with `skill_uid_required`.
  The planner passes recorded skill_uids in some contexts; the walk-to-zaap
  flow needs the contextual-menu path the client uses for skill-less objects.
- `quest.advance {quest_id}` for an unknown id still sends
  `QuestStartRequestMessage` once and answers ok (now flagged
  `unverified: true`); the Python side retires a quest after three
  unactivated attempts. A bogus id therefore costs one junk packet.
- Astrub City (subarea 95, quest 4278 objective 14068) is not reachable
  overland from the southern pocket (12 maps fully explored live); entry is
  via zaap fast-travel, blocked by the skill-less interactive above.
- Host process exited twice during the session with no crash file
  (watchdog/user relaunch recovered it); cause unestablished. Note the host
  also accepts a second `--launch` process instead of forwarding on Linux,
  binding the bridge fallback port (8895) — launch one host only.

Evidence: node harnesses `tools/test_nav_edge_step_off.js`,
`tools/test_nav_doorless_exit.js`, `tools/test_nav_walk_beside.js` pass
(46 assertions); live retests after each fix on the reloaded build.

Addendum (same day, later): the skill-less element 513208 is not a zaap — the
planner already knew it as map 145490432's only element, targeted by a
QuestObjectiveFreeForm (planner.py `_free_form_calls`). Probed live with
`debug.inspect`: the client's InteractiveElement for 513208 has
`enabledSkills: []`, `disabledSkills: []`, `elementTypeId: -1` in both
renderer lists, at any distance. `tap.interactive` now falls back to the
client's own skill-less path — `gui.openContextualMenu("interactive", el, pos)`
— returning `via: contextualMenu, unverified: true`; the menu that opens
offers only Cancel, so the element remains unusable on this build's data
(the healthy corpus shape, elementTypeId 155 with a skill instance, is not
what this build's map data assigns). `tools/test_interactive_use.js` still
passes (its stub has no menu API, so the refusal path is preserved).

Addendum 2 (same day): Astrub City (subarea 95, quest 4278 objective 14068)
is unreachable from the spawn component on this build. Evidence chain:

- Live graph exploration (trek2/trek3/trek4): spawn pocket = 12 maps
  (y -62..-59); Kanojedo = 2 maps (146014208 port, 146014720 zaap);
  Belladonna = 4 maps (145752064 zaap, 145752576, 145752833 keeper 3908,
  145752835 dead end subarea 875). No exits between components except boats.
- Boat network (Jarl's Mariner 3890 at 947/Kanojedo/Belladonna) is a closed
  triangle: 947 -> Kanojedo; Kanojedo -> Belladonna + Albuera; Belladonna ->
  Kanojedo + Albuera (= 947 dock). No Astrub service. Master Jedo (3914,
  Kanojedo) is an intro NPC, not transport.
- Map 145490435's relay-served JSON has zero bottom-flagged cells under the
  client's own getChangeMapFlags logic (computed offline); the server also
  refused ChangeMap to its bottom neighbour 145490436 from six candidate
  cells. The enclosure is build data (assets 3.4.6_Mmz), not a shim bug:
  pristine mode is the JS facade compat table (compat-shim.js), unrelated
  to map flags, and skills are server-assigned (513208's empty skill list
  is server data; the healthy corpus shape with type 155 + skill is from an
  older build).
- Zaap travel works mechanically (generic tap on type-16 terminals ->
  ZaapOpenDialog flow -> teleporterList window; verified on Belladonna and
  Kanojedo) but the server list contains only VISITED zaaps
  ([145752064, 146014720] inspected live). Astrub's zaap (map 191102976)
  stays locked until visited, and no route visits it.
- `tap.interactive` gained a teleporter branch: when the server list has an
  entry for the current map's coords, `teleport_map_id` sends
  TeleportRequestMessage with the server entry's type/mapId (the buttonOk
  wire action; rows are a virtualized table with no DOM nodes to tap).
  Verified refusal for the unvisited Astrub map listing available entries.
  Skill 184 is generic object use (513196 is the inn door, measured: using
  it transported the character into the inn), NOT a zaap marker.

Addendum 3 (same day): Keeper of Belladonna's Dungeon lead tested to
exhaustion. Zaap teleport positive path verified (Kanojedo -> Belladonna,
50 kamas charged). NPC 3908 on 145752833 is not the keeper; the keeper is
4737 on 145752835 ("Larizia" on second talk). Talking gave key item 18986
and completed quest 4280 (removed from active; finished count 7). No door
exists to use it on: 833 and 835 both report zero interactives after
settle, 835 exits only back to 833, far-cell walk probes (28/84/140/210)
produce no transition and the key stays in inventory. Second talk text:
"Belladonna seems to have left his domain for now" — the dungeon is
flavor-closed in this build's data. Objective 14068 (Astrub City) still
unreached; no new area opened. Also observed: snapshot dialog state lags
one talk behind (read after talk shows the previous NPC's dialog); poll
until dialog.npc_id matches the intended NPC before replying.

Addendum 4 (same day): quest chain 4284 completed (Jedo tour: Kanojedo
208 -> training hall ground 146800640 via tap 513201 -> first floor
146801664 via stairs 513197 -> last floor 146800642 via stairs 513200 ->
talks at each floor). 4282 advanced to 14018 "Take the zeppelin to Astrub
once quest4284 is complete" (dock map 146014465 = top neighbour of
146014208 in its JSON). Zaap travel verified both directions between
Belladonna 145752064 and Kanojedo 146014720 (50 kamas). Keeper 4737 gave
key item 18986; quest 4280 completed by talking to 3908 on 145752833.

Unresolved: no exit from training-hall ground floor back to 146014208 was
found. Entry was tap-use on 513201 (208 side). Ground-side renderer lists
(identifiedElements and interactiveElements, probed repeatedly) contain
only the stairs object 513197; map JSON midground has no door graphic
either (only 513197 carries an id). Walk-onto probes (316/317/328/329/
330/340/343/344/406/437), direction-door fallback, NPC dialogs (Jedo,
Bellaphone master 5001 incl. transformation, class master 3868) offer no
exit. Character is currently inside the hall (level 16, Bellaphone
transformed, stats 300). Suspected same class of build-data gap as
513208's missing skills: the ground-side door object is absent from this
build's data. Zeppelin boarding object candidate 513205 (146014208 cell
142) still untested because it needs being back on 208.

Addendum 5 (same day): training-hall exit (146800640 -> 146014208) not
found after exhaustive probes: walk-onto on cells 315/316/317/323/328/
329/330/340/343/344/406/437/438, step-off-and-back on 329/437, DOM
leave/exit/quit scan (none visible), Jedo dialogs on all three floors
(tour/fight/class-info replies only), Bellaphone master incl. transformation
removal, class masters 3868/3854/3882 (transformers only), renderer lists
contain only stairs 513197, map JSON midground has no door graphic/element
with id besides stairs. Entry was tap-use on 513201 from 146014208;
ground-side counterpart object is absent from this build's data (same
class of gap as 513208's missing skills). Character remains inside the
hall (free to move between its three floors). Zeppelin dock 146014465 is
146014208's top neighbour in JSON; boarding candidate 513205 (cell 142 on
146014208) still untested pending an exit.

<<<<<<< Updated upstream
<<<<<<< Updated upstream
Addendum 8 (same day): input-data fixes. (1) Snapshot NPC names were
always null: _listNpcActors read si.name/d.name/a.name, but the resolved
name lives at actor.data.npcData.nameId (already a UI string on this
build). Producer now reads it first; live snapshot shows "Master Jedo",
"Class-Changing Sorcerer", "Procrastinator" on 146801664. (2) Dialog
staleness is now measurable: _agentDialogState stamps seq (increments on
content change) + age_ms; world_state parses dialog_seq/dialog_age_ms
into WorldState and to_dict context. Verified live: seq 1->2 on talk
open (age 590ms), ->4 after close; age grows between polls otherwise.
An additive `actions` field on NPC rows was reverted to keep
test_npc_actor exact-shape green. Snapshot payload audit: 71KB total,
prices already capped (20 rows), no bloat fix needed there.

Addendum 9 (same day): snapshot UI/DOM input gaps closed.
- Structured windows now ride the snapshot (snap.windows from
  _agentUIState, previously dropped after deriving ui_open/top_window):
  per window {type,title,close_button,buttons,inputs,focused}, bounded
  by the producer (24 windows).
- _agentUIWindows lookup used the display path ("grimoire > spells") as
  the manager key, so every tabbed window vanished; now splits the tab
  suffix like _agentCloseWindow. _agentWindowDom also learned the
  rootElement key (equipment window previously reported no DOM at all).
- Button scan: wui buttons are divs; the <button> tag query found none.
  Now scans visible [class*=Button] with own-text then descendant-text
  fallback and class preserved. Live: grimoire shows selector/sort/+-
  controls; equipment shows category filters, Bank, quantity input.
- world_state.py: "windows" registered in ENCODED_TOP (typed, not
  encoded), parsed into WorldState.windows and to_dict context.
  dialog_seq/dialog_age_ms from Addendum 8 ride the same path.

Addendum 10 (same day): snapshot input completeness continued.
_agentWindowFocused now uses mgr.getLastFocusedWindowId() (measured on
this build's managers; field guesses read undefined). snap.controls
added: bounded digest of visible [class*=Button] DOM nodes outside
window-manager windows (fight HUD leaveButton/tacticalMode/fightLock,
popup OK buttons), menu-bar icons excluded (already in menu_icons).
world_state.py: "controls" typed like "windows" (ENCODED_TOP, parsed
into WorldState.controls, carried in to_dict context). Verified live:
grimoire focused resolves, fight controls captured mid-fight, surrender
via leaveButton + ConfirmPopup yesButton still works.
=======
=======
>>>>>>> Stashed changes
Addendum 6 (same day): canvas-tap avenue tested. ui.tap gained a
client_target 'cell:<id>' branch (isoEngine._tapInteractive at the cell's
screen position, mirroring close:<window>); test_ui_tap_client_target
still passes. On ground floor 146800640 the arch graphics at cells
284/323 (401550) refuse the tap (return false): scenery only, not in
_getAllInteractives. identifiedElements/interactiveElements re-probed
settled near the arch: still only 513197. No door object exists
ground-side in this build's client data; entry from 146014208 was
tap-use on 513201, whose counterpart is absent here. Walk-onto, dialog,
DOM and renderer avenues all exhausted.

Ingball fight (Jedo reply 1, 0% resistance): soft-locked — Bellaphone
spellbook (melee hammer only) cannot damage the ~49,987 HP dummy beyond
glyph self-ticks; bot plan reports no_mp/no reachable cast. Escaped via
fight UI .leaveButton -> ConfirmPopup .yesButton (ui.accept_window does
not cover this popup: no getValidateBtn/getConfirmBtn/getOkBtn/
getApplyBtn). Fight persisted across relogin until surrendered.

Addendum 7 (same day): remaining training-hall exit avenues exhausted.
All 13 ground-floor class masters are Bellaphone transformers (level
50/100/200 + remove; no leave reply). First-floor Jedo replies 1-4 start
Poutch Ingball fights (resistance choice); with the real spellbook the
auto-fighter still deals ~26 dmg/round to the ~49,987 HP dummy (bot
spell choice ineffective here; surrender via .leaveButton ->
ConfirmPopup .yesButton verified twice). Class-Changing Sorcerer 3920
peeked only (no class change chosen). Canvas tap on arch graphics
(401550 at cells 284/323) via new ui.tap client_target cell:<id>
(isoEngine._tapInteractive) correctly refused: scenery, not clickable.
Renderer lists on 146800640 contain only stairs object 513197 in every
probe. No exit from the hall exists in this build's client data; the
entry door counterpart object is absent ground-side. Zeppelin route
(513205 on 146014208 -> dock 146014465 -> Astrub) remains untested
pending an exit.
<<<<<<< Updated upstream
>>>>>>> Stashed changes
=======
>>>>>>> Stashed changes

Addendum 11 (same day): rules->model shrink slice 1. dialog_policy:
deleted dead discrete rules _needs_travel/_travel_bias (zero callers;
the scorer's fact block now also carries the DiscoverMap case the old
rule had: verified travel_probability==1.0 for a DiscoverMap objective
with no map_id); elemental-build choice deduplicated into one
_elemental_matching helper used by both rank_dialog sites (primary +
tie-break). planner: start-refusal retirement consolidated into
_retire_start (both sites; plan-loop site now also records
_start_refused, aligning code with its own comment). Net LOC:
dialog_policy 565->546, planner 4851->4859 (helper ahead of site
dedupe), combined -11 with two duplicated rule expressions removed.
Offline smoke: elemental primary picks earth for a strength build;
DiscoverMap/other-map travel facts = 1.0. Full regression gate result
PENDING (background run sh_24d0c7d56001i6CKHkChR5Q6pJ at time of writing;
do not cite as passed until it completes). Next candidates: NNPlanner
deterministic fallback paths (planner_nn.py) duplicating QuestPlanner
rules, consult_gate floor coverage (model-first where margin allows).

Addendum 12 (same day): rules->model shrink slice 2 -- total orphan removal.
Repo-wide single-pass AST/token scan (agent+tools+ai) found 16 zero-reference
top-level defs; all deleted totally (no stubs left): commands.command_row,
features.objective_features_world, latent_mind.symlog_inv,
map_relations.feature_row_for, persistent_memory.parse_key,
plan_stack.next_goal, ranker_loader.load_ranker (+55 lines and its now-dead
REQUIRED dict + 6 imports), schema.add_capability, tool_dataset._example_id,
weight_space._set/load_sidecar/onnx_tensor_shapes, regression_utils.
_builder_host_sources. objective_utils.py (22-line shim, zero consumers;
quest-suite count check contributed 0) deleted as a file; its two references
removed (regression_suites/quest.py, tools/mutate_cause_gate.py OBJ_UTILS
constant, itself orphaned). Stale comments naming dead functions fixed in
ai/lexical_policy.py and tools/check_case.py. Fallout imports removed
(map_relations.Sequence, regression_utils.re, tool_dataset argparse/hashlib/
Counter/Iterable/Sequence/Tuple, weight_space argparse/shutil/time/datetime);
schema.py latent undefined-Tuple fixed. Two re-export mistakes caught by the
gate and restored with noqa rationale: planner_nn ToolBiasTracker/
apply_tool_bias (test_calibration, tools/test_fit_tool_bias import from
planner_nn) and planner.map_walk (regression patches planner.map_walk).
Kept after verification (real ai/ callers): ensemble.fit_listwise/soft_targets,
schema.capability_descriptions. Verification: 79 unit tests OK
(test_weight_space/history_block/tool_registry_vs_head/layers/policy_replay/
problem_nn/planner_steering); targeted regression sections RAN clean
(dialog x7, quest objective x2, starts, fork, npc rotation, page_s_word);
full gate 2469 checks / 6 failed -- all pre-existing or concurrent-session
(build counts, encoding in their regression.py:3073 + kaggle tools, corpus
labeller x3, combat timing 37ms under load avg 13.8). Zero references to any
deleted name remain tree-wide. Net: ~255 deletions tree-wide vs HEAD.
Next: planner_nn deterministic fallback + consult_gate floor (model-first
coverage), then the two-featurizer retrain unification.

Addendum 13 (same day): rules->model shrink slice 3 -- model-first proposal.
NNPlanner.plan_objective now offers the model's top tool even when the rules
did not candidate it, provided planner_utils.args_for_tool can build real
args for this objective (empty dict = not applicable, so fight.join on a
text-only objective stays impossible -- existing quest check). Rule
candidates are never removed; the augmented candidate ranks by its own
score. Both source-checked strings in the quest suite preserved verbatim.
New coverage: agent/test_nn_proposal.py (4 tests: buildable proposal ranks
first with plumbing args; unbuildable top tool never proposed; no duplicate
when rules already offer it; no-model keeps rule order) + a quest-suite case
(model top nav.goto proposed with {"direction": "left"} on a freeform
objective whose only rule call is quest.advance). Bug found en route: the
quest suite's _Head fake never actually loaded its model (_ensure_model is
an external trigger, called by autopilot/tests, not by plan_objective) --
its checks had been passing on rule order alone; now explicitly triggered,
and all pass with the model genuinely active. Consult-gate widening
evaluated and REJECTED with evidence: models/consult_gate.dedicated.json
records the fitted floor (1.05) as not installed -- deferring low-margin
rows to rules trades +0.40pp label agreement for a significant -0.46pp task
optimality on val.jsonl; the dedicated head already runs ungated by design.
Verification: 128 unit tests OK (test_nn_proposal/consult_gate/policy_replay/
problem_nn/planner_steering/stack_mode/calibration); quest objective sections
clean. Full gate 2470 checks / 7 failed, none from this slice: Kaggle entry
stale (concurrent session edited tools/build_kaggle_entry.py CUDA template
without regenerating kaggle_entry.py -- diff verified unrelated), build
counts (pre-existing), encoding (their regression.py:3073 + kaggle tools),
corpus labeller x3 (stale manifests), combat timing 26ms under load.
Remaining rule mass (untouched, next slices): QuestPlanner candidate
cascade in planner.py (~4.9k lines, generation stays rule-side; proposal
extends it by one buildable tool), autopilot.py loop rules (~6.1k lines),
and the two-featurizer unification (retrain tool_policy on the
features.py layout first -- trainer-domain work).

Addendum 14 (same day): rules->model shrink slice 4 -- top-k model proposal.
The slice-3 top-1 proposal extended to top-k: NNPlanner.plan_objective now
appends up to PROPOSAL_LIMIT=3 unoffered tools, in descending model score,
that (a) the shared plumbing can build non-empty args for and (b) score at
least the best rule-offered candidate. Condition (b) was added after the
first top-k gate run failed the quest hunt check: zero-score tie-order tools
(nav.goto/quest.advance/farm.start at logit 0 under the fake head) were
being proposed merely for sitting early in _tools order; the hunt must plan
exactly [fight.join]. With (b): below-best never proposes, tie proposes and
the stable sort keeps the rule call first. 7 unit tests now pin: buildable
proposal, score-ordered multi-proposal (nav.goto + inv.equip on a hunt with
object_uid), unbuildable never proposed, no duplicates, below-best
suppressed, tie behavior, cap of 3 (patched plumbing). Noted en route:
quest.join is buildable in args_for_tool but absent from the model vocab
(only quest.list/quest.advance), so it can never be model-proposed.
Verification: 131 unit tests OK; quest sections clean; full gate 2470
checks / 7 failed -- none from this slice (build counts pre-existing,
encoding + single-instance addressee shape = concurrent session's files,
corpus labeller x3 stale manifests, combat timing 21.5ms vs 20ms gate
under load). LOC: planner_nn.py 174 -> 212 across slices 2-4 (proposal
machinery ~35 lines, dead-import removal offsets), planner.py 4859 -> 4852,
test_nn_proposal.py new (~110 lines). Remaining rule mass unchanged:
QuestPlanner candidate cascade (planner.py 4852 lines; generation rule-side,
model now extends + re-ranks), autopilot.py loop rules (6087 lines),
two-featurizer unification pending retrain on the features.py layout.
