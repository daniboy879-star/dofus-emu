# Ranker Ablation & Calibration Decisions

- **2026-12-01 — Generated lane `1.0` AUC is a fixture, not evidence:**
  `python3 tools/ranker_ablation.py --lane generated` measured `A_all_full.auc = 1.0`, `B_all_no_pre.auc = 0.4972` (`mask_gap = 0.5028 LEAKY`), and `C_legal_full.auc = 0.5` (single-class val). The `1.0` figure only reflected re-learning `pre_vector` / `is_legal`.
- **Serve parity:** `train_ranker.py` now defaults to `--label-task legal_only` and `ranker_loader.py` hard-fails on any artifact with `label_task != "legal_only"`, `schema_version != 1`, `feature_order_hash` drift, or `failure_class_vocab` drift.

## 2026-12-01 - Conditional label degeneracy (legal_only)

- Ran `python3 tools/cond_label_report.py corpus/generated/val.jsonl` on old generated corpus: `no legal candidates` / EXIT 1 (report format mismatch vs record-level schema). After adapting report to record-level `is_legal/verifier_verdict|verdict`, old corpus was DEGENERATE: `farm 13/13, fight 13/13, quest 33/33, ALL 59/59, H=0.000, EXIT 2`. Confirmed full corpus: train legal 242/242 moved, val 59/59 moved; verdicts moved/no_change only, legal==moved.
- Root cause: generator emitted moved iff pre_true/legal; no legal-but-no-change. A_all_full 1.0, B_all_no_pre 0.4972, C_legal_full 0.5 (single-class) was mask leakage + constant conditional label.
- Fix: `dofus-network/tools/build_mission_corpora.py` now rolls `LEGAL_FAIL` per tool (farm 0.30 total, fight 0.25, quest 0.30), emits `executed_no_change` with `failure_class`, explicit `is_legal`, `pre_vector`, `verifier_verdict`. Asserts per-tool moved/legal in [0.45,0.85].
- Regenerated corpus (seed 42): farm 87/133=0.6541, fight 94/133=0.7068, quest 233/333=0.6997. cond_label_report on new `corpus/generated/val.jsonl`: `farm 14/26=0.538 H=0.996, fight 19/26=0.731 H=0.840, quest 44/66=0.667 H=0.918, ALL 77/118=0.653 H=0.932, EXIT 0`.
- Post-fix ranker_ablation (generated): `A_all_full=0.8161, B_all_no_pre=0.5265, C_legal_full=0.538, D_legal_no_pre=0.538, mask_gap=0.2896 LEAKY`. Legal-only prob distribution (n=118,pos=77,neg=41): min=0.682 max=0.706 mean=0.698 sd=0.0097, share>=0.5=1.000, share>=0.7=0.559. `sd<0.01` => constant output.
- Stamped `ranker_disabled=true` in artifact/metrics (train_ranker.py), exposed via ranker_loader meta+fn attr, honoured explicitly by policy_loop.select_action; smoke_policy updated to accept disabled fallback. Retrained `models/ranker_generated.pkl` (model_id=d8e6d8f5ac1c, val_auc=0.538, val_prob_sd=0.009877, ranker_disabled=true). `python3 tools/smoke_policy.py` => PASS.
- 2026-12-01 Merged prompts (ranker): candidates_per_record.py shows multi_legal 176/180=0.978 on flattened generated val (not 0.66; prior 0.66 was record-level count). Regenerated corpus as flattened per-candidate rows (3150 rows, 900 decisions) with decision_id, target, relational_features.legal_alternatives.
- Shared feature schema: `dofus-network/agent/feature_schema.py` (FAILURE_VOCAB, FEATURE_NAMES, FEATURE_ORDER_HASH, build_feature_row). Wired train_ranker, ranker_loader, ranker_ablation. ranker_fn receives target+legal_count from rel_feats. policy_loop injects rel_feats["target"] and legal_alternatives.
- Ablation (generated, flattened): A_all_full auc=1.0 brier=0.0187 const=0.1879; B_all_no_pre auc=0.9535 brier=0.0862; C_legal_full auc=1.0 brier=0.0180 const=0.2047 base=0.2873 prob_sd=0.378; D_legal_no_pre auc=0.9996 brier=0.0355. Gates pass (auc>=0.6, brier<const-0.01, multi_legal>=0.4) => ranker_disabled_recommended False by gate. **Caveat: AUC 1.0 is synthetic shortcut (state.snapshot/nav.goto always no_change, tool/alignment features trivial). Do not treat as measured ranking quality; keep ranker disabled on real runs until measured corpus passes same gates.**
- train_ranker: ranker_disabled derived from 3 gates; sd/base_rate/constant_brier/multi_legal_share recorded as diagnostics. Retrained model_id=df20c88f3a2d, ranker_disabled=false, smoke_policy PASS.
- Added tools/test_state_seeker_coverage.py (no-window skip, nav target==map skip, MAX_REPEAT escalation, absent open_windows, exhausted ladder) PASS.

- 2026-12-01 Hidden-cause leak fix + mask-only gate: generator was leaking outcome `failure_class` into `relational_features.last_failure_class` (input feature). Fixed to `last_failure_class="none"` (prior-step, not outcome). Regenerated corpus (4050 rows, 900 decisions, multi_legal 1.0, val 810). Per-tool moved/legal: farm 376/703=0.5349, fight 193/313=0.6166, quest 257/400=0.6425, nav 349/450=0.7756 (expected 0.782=NAV_SUCCESS*(1-HIDDEN_FAIL[nav])), state.snapshot 0/900, ui.close_window 0/900.
- Ablation (generated, hidden-fail, leak fixed): A_all_full auc=1.0 brier=0.0063 const=0.2028 mask_only=0.6148; B_all_no_pre auc=0.9744 brier=0.0556 mask_only=0.6148; C_legal_full auc=1.0 brier=0.0035 const=0.2158 mask_only=0.685; D_legal_no_pre auc=1.0 brier=0.0035 mask_only=0.685; auc_excl_observation auc=1.0 brier=0.0012 const=0.2346 mask_only=0.376; E_active_legal auc=0.8954 brier=0.0833 const=0.245 mask_only=0.4296 delta=0.3463. Per-tool AUC: farm 0.9188, fight 0.8911, nav 0.5923, quest 0.8858, state.snapshot 0.5 (control, weak-gate excluded), ui.close_window 0.5 (control). mask_gap=0.0287 ok. Gates pass (incl. E_active_legal_brier_lt_mask_only_minus_0_01).
- train_ranker --lane generated: ranker_disabled=true, ranker_disabled_tools=[farm.start,fight.join,nav.goto,quest.advance], allow_generated_live=false, force_disable=false, model_id=917a32402b4c. Generated lane auto-disabled by policy; do not enable live until measured corpus passes same gates and beats mask_only_brier on E_active_legal.
- Caveat: mask_only on legal slices is worse than constant in this synthetic corpus because mask predicts 1.0 for all legal candidates; beating it is necessary but not sufficient. Real redundancy gate is measured: ranker must beat measured mask_only_brier - 0.01 per tool/slice.
- Control tools excluded from weak-tool gate (state.snapshot, ui.* never weak-disabled). policy_loop returns source="ranker_suppressed" when ranked tool is per-tool disabled; global ranker_disabled skips model scoring. smoke_policy PASS, test_state_seeker_coverage PASS, test_policy_suppression PASS.
- Recon: c border-bit mapping added to recon/cell_bits.json with literal->direction evidence/offsets from getChangeMapFlags (s:16,8|32 left; a:1,2|128 right; o:64,32|128 top; r:4,2|8 bottom). farm_positive_control recorded as unverified (l&32 present in 131876.json but no definitive interactive/harvest semantic field in map JSON alone; needs runtime/server MapComplementaryInformationsDataMessage confirmation).
- Year 1-5 audits and research scaffolding landed under research/ (EnvIR/lifter, residual miner/probe, verification compiler/adversarial suite, conformal/symbolic planner skeletons, cross-domain benchmark spec). Tools added: per_tool_auc.py, calibration_report.py, ope_report.py, conformal_eval.py, verification_compiler skeleton, target_enricher resolution floors.

- 2026-12-01 Phase 1+ hardening: auth_probe.py now writes recon/auth_blocked.md and exits 2 when no ticket obtained (deletes stale auth_ok.md); added --from-session mode. auth_matrix.py (12 variants, guest bearer/form/json/game fields) against haapi.ankama.com returned 422 "Missing required parameters 'login'" on all CreateApiKey variants (guest 200 token obtained). Automated auth blocked without real account credentials; manual/session capture path required for Gate 3.
- Built recon/static/items.db (13688 items, 244 types, 338 sets, 701 effects, 4337 recipes) and recon/static/world.db (2697 maps, 454 with l&32>0, 2696 midgroundLayer, _meta.farm_bit_verified=false, build ba39ac83aa03) from real dumped static/maps. Added tools/measured_readiness.py (offline Gate 3/4 readiness check).
- text.db currently has 15948 UI strings, 0 numeric i18n; build_i18n_text.py added to fetch referenced numeric IDs via /data/text (pending run/result). recon/session.template.json + tools/ticket_replay.py added for manual session replay path.

## 2026-12-01 - Game transport is WSS/443, not raw TCP 5555 (hard fact correction)

- `nmap -Pn -p 443,5555 --reason` on `dt-proxy-production-login.ankama-games.com`, `dt-proxy-production-early.ankama-games.com`, `dt-proxy-production-canada.ankama-games.com`: **443/tcp open (syn-ack), 5555/tcp filtered (no-response)** on all three.
- `SelectedServerDataMessage.port=5555` observed in trajectory is metadata; retained for schema fidelity, never dialled from outside Ankama's network. No raw TCP tap, ever. Game path is WSS over TLS on 443 via Primus (`/primus/spec`: version 7.2.3, parser json, transformer websockets, pingInterval 30000).
- Capture implications: `connect_mode` is `browser_replay | wss_direct` (never raw TCP). Live `wss://` URL from DevTools is authoritative for path/port/query; copy verbatim. Plaintext requires TLS key capture (`SSLKEYLOGFILE`) + mitmproxy; first capture uses mitmdump, not a bespoke WS client. Bespoke wss client is second attempt only (must answer `{"type":"pong"}` to ping, set `Sec-WebSocket-Protocol: primus`).

## 2026-12-01 - First live capture path

- First capture: `SSLKEYLOGFILE=/tmp/keys.log mitmdump --mode regular@8080 -w recon/sessions/<sid>/flows.mitm` (mitmproxy 11+: `connection_strategy=lazy` is default; `stream_large_bodies` is HTTP-only, irrelevant for WS). `SSLKEYLOGFILE` is a bonus on desktop; on Android Dofus Touch TLS is Conscrypt/BoringSSL so keylog callback is a no-op. mitmproxy regular mode terminates TLS with its own cert; CA trust + pinning gate capture: (1) rooted device/emulator: install mitmproxy CA into system trust (`/system/etc/security/cacerts/<hash>.0`, Magisk module or bind-mount), reboot; (2) if handshake still fails, pinning: `frida -U -f com.ankama.dofustouch` with standard SSL unpinning script (prefer Frida over apktool repack; repack breaks signature checks); (3) only if 1-2 fail, fallback `wss_direct` with replayed live URL.
- Export `flows.mitm` -> `frames.jsonl`: `t_recv = msg.timestamp - t0` where `t0` is flow-start monotonic origin; store `t0_wall` and `clock_source: "mitmproxy_wallclock"` in export header/meta (NTP step safety). Keep `flows.mitm` as raw archive.
- `wss_direct` is second attempt only; must answer `{"type":"pong"}` to ping and set `Sec-WebSocket-Protocol: primus`. Never hand-construct connect URL - copy live `wss://` URL from DevTools. `browser_replay`/`wss_direct` must re-drive login if `_access` ticket is one-shot (common in Ankama WSS); record whether ticket appears in query param and its TTL. Confirming `_access` host is necessary but not sufficient.
- Close cleanly: client sends close frame (log out to menu), not task-kill. Before login, smoke-test decryption against a benign HTTPS host from the device so CA/pin problems cost 2 minutes, not a burned ticket.

- 2026-12-01 User runbook (Gate 3/4): ticket TTL short/single-use - do not hand-copy across envs; run capture on host network or pass fresh session immediately. Keep recon/session.json gitignored, chmod 600, never log raw tickets/keys. Gate 3: ranker_disabled=True, state_seeker+predicates; confirm live l&32 from MapComplementaryInformationsDataMessage and stamp recon/cell_bits.json + world.db _meta.farm_bit_verified=true; capture one complete non-vacuous PvE fight, validate_combat_shadow.py (0 null actors, pass<50%, clean per-turn). Pilot 100-200 decisions: quest_probe unresolved<20%, farm.start/fight.join moved>=10, verify_corpus --lane measured schema/hash 0 errors; then scale to >=200/200/500, >=20 val maps. Gate 4: build_measured_dataset -> verify_corpus --lane measured -> mine_hard_negatives (if CODE FIX share>=0.30 n>=10 patch predicates/relational_features first) -> verification_compiler -> train_ranker --lane measured --label-task legal_only; per-tool promotion only when beats mask_only_brier-0.01 on held-out val maps. 740 missing i18n IDs ignored unless hit in active quest/NPC pilot.

## 2026-12-01 - Measured corpus integrity notes

- `pre_vector` and `score` must be computed before dispatch; candidates snapshotted at `t_dispatch`, immutable after. `verifier_build` is a hash CI recomputes against `verifier.py` at validate time, not a logger-written convenience value.
- `missing_seq` non-empty inside a training window is a hard fail. Farm-control WARN/miss is persisted to `farm_control_check.json` in the session bundle.
- Corpus design for measured ranker data: require same map/cell with >=3 distinct pre_vectors, seed picker and log seed in meta, >=1 `is_legal:false` candidate per row, 3-5 `no_change` rows adjacent to each moved row for hard negatives.

## 2026-12-01 - P0 capture decisions (reconnect, verifier freeze)

- **Reconnect policy**: accept multi-connection sessions. Frames carry `connection_id` (default `"c1"` for single-connection exports). `seq` is monotonic within a `connection_id`; `missing_seq` is computed per `connection_id`. `frame_range` references seqs within the same `connection_id` (decision/window must include `connection_id` when multiple connections exist). Any reconnect must be explicit (`type`/event or connection boundary in frames); unaccounted gaps are hard fail. `end_reason=reconnect` is allowed only if the session is intentionally terminated on reconnect; otherwise reconnects are recorded and session continues.
- **Verifier freeze/build**: `verdict.verifier_build` is `sha256(verifier.py)[:12]` computed by CI/validator against the named verifier file. Missing verifier file at validate time = fail (no escape hatch). Policy: freeze verifier.py after first measured session; any verifier change requires new corpus version and full re-validate. If a deliberate constant is used instead, CI must assert constant == content hash.
- **Scrub**: replacement order longest-secret-first; count replacements; detect-and-fail if known secret not found in any known variant; skip measured/meta.json in absence-substring check but still scrub it; atomic write via `measured.tmp/` then rename.

## 2026-12-01 - Ranker arithmetic/naming corrections

- Historical ablation numbers in this file are mixed-run and partially mis-transcribed; do not treat them as reconciled. Current `tools/ranker_ablation.py` computes `brier=np.mean((p-y)^2)` (per-row mean), `constant_brier=base_rate*(1-base_rate)` on val slice, and reports `auc_mask_gap=A_all_full.auc-B_all_no_pre.auc` (AUC units). Any Brier/const mismatch must be reconciled against the same run's val base rate and per-row probs; use `tools/calibration_report.py`/reliability bins on the scored slice before trusting calibration.
- `--label-task legal_only` is an overloaded legacy name: it means slice=legal + target=moved, not "predict is_legal". Loader guard remains for artifact compat; next schema bump should split `slice` and `target`.
- Generated-lane `last_failure_class` is a known-unvalidated feature (constant "none" in generated, no t-1 state). Generated conclusions about it are void; measured ablation must re-run with t-1 populated.
- Constant-label tools excluded from training fit (kept as gate controls). Per-tool counts in decisions.md previously mixed legal/total denominators; corpus total is 4050 rows: farm.start 900, fight.join 400, nav.goto 450, quest.advance 500, state.snapshot 900, ui.close_window 900.
- Non-vacuous fight (Gate 3 runbook definition): both sides land damage, >=3 turns, no one-shot, no turn where all actors are null; actor resolution floor >=90% per validator.

## 2026-12-01 - Verifier attribution (labels stop absorbing ambient churn)

- `agent/verifier.py`: `advanced` now requires a change the decision can claim. Per-tool
  claim table (`attributed_keys`, derived from `agent/schema.py` moves/read_only plus
  narrow per-tool entries); `split_attribution` returns (attributed, ambient). Ambient-only
  change => `noop` with `Verdict.ambient` populated; `ambient_keys` is written into the
  measured delta so the per-map ambient rate is measurable. Rationale: on live data other
  actors move every tick, so "any observable change" re-creates legal==moved, a degenerate
  mask, and unmineable hard negatives.
- `state.snapshot` is a read, not an action: it labels `no_change` (the corpus already
  reported 0/900 moved; now the verifier agrees for the right reason instead of the
  builder special-casing it).
- `agent/verifier.py:verdict_to_label` is the single verdict->label table (advanced->moved,
  noop->no_change, failed/blocked->no_change+failure_class). `measured_logger` normalises at
  write time and `tools/build_measured_dataset.py` maps on ingest, so a `failed` row becomes
  a labelled hard negative instead of an unlabelled one. Unknown verdicts raise.
- `tools/test_verifier_golden.py`: 42 fixtures with `expected_verdict` (locked) and
  `expected_verdict_desired`; `--strict` fails on either; bidirectional mutations (ambient
  drift into a no-op, small real change, dict reorder incl. failure_class); `verifier_build`
  = sha256(verifier.py)[:12], fails on a dirty verifier.py unless `--allow-dirty`.

## 2026-12-01 — Capture route: the page hook is the primary path, and it now actually runs

- **Primary route is `browser_replay`** (page hook `capture/inject.template.js` → `capture/collector.js` →
  `wire/<instance>/`), not mitmproxy. The hook sees frames at the JS boundary with no CA install and no
  pinning fight, which is the only difference that matters on a device we do not control. The mitmproxy
  route (`tools/export_flows.py`, `SSLKEYLOGFILE`, `--mode regular@8080`) is retained for `wss_direct`
  and as a cross-check when the hook yields nothing.
- **The hook was never injected.** `capture/driver.js` only navigated and polled `window.__captureStatus`;
  `capture/inject.template.js` was dead code. A capture would have produced an empty `wire/` and looked
  exactly like a quiet session. `driver.js` now renders the template (`capture/inject.js`, JSON-escaped
  substitution) and installs it with `Page.addScriptToEvaluateOnNewDocument` **before** `Page.navigate`,
  then refuses to run if the hook never reports in.
- **Clock source is `page_wallclock`** for this route (`ts_ms` from the hook, ms epoch), versus
  `mitmproxy_wallclock` for the TLS route. `frames.jsonl`/`meta.json` carry it, and the validators reject
  a clock source that cannot come from the declared `connect_mode`.
- **`frames.jsonl` is the same frame/reconnect contract on both routes**: header, `connection_boundary`
  open/close, per-connection `seq` 0..n-1, `t_recv` relative to `t0_wall`. The wire exporter additionally
  keeps `wire_seq`, so a decision recorded against the collector's global seq still resolves after
  per-connection renumbering. `session.local.json` is the only place the full ticket-carrying URL lives.
- **`end_reason` is derived, not declared**: the hook marks `close()` called while the socket is OPEN as
  client-initiated, and the bundle preflight fails `client_close`/`server_close` that contradicts the close
  record. A capture with no close record cannot claim either.

## 2026-12-01 — Measured lane: t-1 `last_failure_class` is captured, and training refuses without it

- `select_action` always accepted `last_failure_class`/`steps_since_world_change`, but no caller
  passed them, so every measured row would have recorded the constant `"none"` — the same value the
  generated corpus hardcodes, which is why the feature was marked known-unvalidated there.
- `agent/autopilot.py` now keeps `_measured_last_failure_class`, `_measured_steps_since_world_change`
  and passes both into `select_action` for the next measured decision. The flushed decision's
  `failure_class` (probe classification) becomes the next decision's t-1 input; `world_changed`/`moved`
  reset the stale counter, anything else increments it.
- Decisions carry a monotonically increasing index and flush updates are index-guarded: a decision
  whose probe completes late cannot overwrite a newer decision's t-1 state. The recorded value is
  therefore "the most recently *finalized* decision's failure class", which is the closest honest
  approximation when probes outlive their decision; it is never a constant.
- `tools/train_ranker.py`: measured lane now refuses to train when `relational_features.last_failure_class`
  is constant across train+val (`SystemExit`, names the observed values). The old
  `known_unvalidated` check was a no-op for measured (the list was empty by construction); the constant
  check is the measurable version of that intent. Metrics carry `last_failure_class_values` as evidence.
- `tools/test_autopilot_measured_hooks.py` pins the handoff (none -> flushed value -> next decision,
  stale flush ignored); `tools/test_train_ranker_t1.py` pins the guard (fires on constant, silent on varied).

## 2026-12-01 — Per-tool promotion with a seeded bootstrap CI

- `tools/ranker_ablation.py:per_tool_auc` now bootstraps the per-tool Brier: `BOOTSTRAP_N=2000`
  resamples with replacement over val rows for that tool, 95% percentile interval on
  `brier`, seeded. The per-tool seed is `(base_seed * 1000003 + int.from_bytes(sha256(tool)[:4],"big")) mod 2**32`
  — **not** Python's `hash(str)`, which is randomised per process and would make the
  interval irreproducible. `--bootstrap-n/--bootstrap-seed` control it; defaults are
  2000 / 20261201. Every tool row carries `brier_ci_low`, `brier_ci_high`, `n_boot`,
  `bootstrap_seed`, `promotion_eligible`, `promote`, `promotion_margin`, `promotion_rule`.
- Promotion is per-tool evidence, not a global threshold: `promote = n_val>=100 AND not control
  AND brier_ci_low < constant_brier - 0.01`, where `constant_brier` is that tool's own p(1-p)
  (const is the gate floor; matching const-0.01 at the top of the CI does not promote). Controls
  are never promoted. This is consistent with `C_brier_lt_constant_minus_0_01` in `train_ranker.py`;
  `n>=100` and the CI lower bound are what the point estimate alone cannot give.
- `out["promotion"]` summarises `promoted`, `ineligible_n`, thresholds. Note the standing caveat:
  a `--lane generated` run is a fixture check and cannot promote a live ranker; promotion requires
  `--lane measured` rows (and measured is still blocked on capture).
- `tools/test_ranker_bootstrap.py` pins determinism, stable seeds, coverage, narrowing, thresholds.

## 2026-12-02 — JSON Schema extraction for shared record shapes (item 7)

- `schemas/` holds shape-only JSON Schema (draft 2020-12): `frames-v1` (session_header +
  connection_boundary + frame `oneOf`), `session-meta`, `decision`. Shape lives in one place;
  `tools/schema_check.py` is the single loader/validator (`jsonschema`, errors returned not raised,
  `available()`, `validate`, `validate_or_raise`; CLI `python3 tools/schema_check.py <schema> <file>`).
- `tools/check_session_bundle.py` validates header/boundary/frame against `frames-v1`, `meta.json`
  against `session-meta`, and each decision against `decision`, **and keeps** its semantic checks
  (per-connection seq contiguity, boundary ordering/corroboration, `end_reason`/`connect_mode`
  evidence, `frame_range` scoping + overlap, tool vocabulary, `verifier_build`, secret absence, farm
  control). JSON Schema cannot express ordering, cross-file agreement, or absence-of-secret; those
  stay in code. No `measured-decision-v1` schema was added: the real measured shape (`verdict`
  object with `verifier_build`, `candidates`, `obs`, `build`) is checked semantically by
  `tools/verify_corpus.py`, and a schema drafted against a guess would contradict it.
- `tools/test_schema_check.py`.
