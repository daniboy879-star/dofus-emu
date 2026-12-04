# Kaggle Fight-Calibration Run

Status: design. Scope: **sim-sourced calibration and coverage**, not live promotion.

## 1. What this run is for

`models/fight_calibrator.json` is absent, so `fight.estimate` returns `p_win: null`
and unattended fights are refused by design (`docs/CURRENT.md:295-300`). The live
promotion path is `combat/online_learn.py`, which requires at least 40 resolved
live fights (12 in the out-of-time slice), AUC >= raw_score + 0.02, Brier >=
raw_score + 0.02, ECE <= 0.10, and a 500-draw permutation check at p <= 0.10
(`docs/CURRENT.md:384-402`). Sim labels are silver and must not be installed at
the live path (`combat/encounter/calibrate.py:6-9`; `docs/PLANNING.md:828`).

This run therefore produces four things:

1. A **sim calibrator** for offline and simulation use.
2. A **coverage atlas** of where the analytic estimator is reliable.
3. A **pre-registered evaluation harness** for the eventual live rows.
4. A **descriptive sim-vs-live check** on the existing live corpus.

It does **not** satisfy the live gate and must not be presented as live evidence.

## 2. Inputs

- A private Kaggle dataset containing the `dofus-network` snapshot and
  `data/cache/official_class_spells.json`, `data/cache/monsters_full.json`.
- `models/encounter_selfplay.pkl` (config: allies=1, enemies=4, spells=4,
  max_rounds=24).
- `trajectories/fight_outcomes.jsonl` for the descriptive check (22 rows, 9 wins
  at the time of writing).
- Optional `--touch-dir` from `fetch_touch_data.py`. Without it the enemy attack
  lines are invented (`combat/encounter/build_dataset.py:9-12`).

## 3. Shard plan

The checkpoint fixes the board shape, so every shard keeps `allies=1`,
`enemies=4`, `slots=4`. A party policy needs a separately trained checkpoint.

### 3a. The checkpoint reads the legacy observation (49, not 81)

`env.observe` widens the per-spell token when the corpus carries the optional
mechanics and summon columns (`combat/encounter/env.py:485-505`), and
`build_dataset.build()` now emits both. That makes a freshly built board 81
features wide, while every shipped checkpoint — `encounter_selfplay`,
`encounter_pbt`, `encounter_wsp_*` — records `feat_dim=49`. Running them
together dies on the first matmul:

```
TypeError: dot_general requires contracting dimensions to have the same shape, got (81,) and (49,).
```

Every one of those columns is also optional in `env.step`
(`if "spell_kill" in tables`, `env.py:322-333`), and `initial_state` only adds
the swarm pools when `SUMMON_TABLES` is present (`env.py:120`). Dropping the
block therefore reproduces the legacy fight *bit for bit* rather than merely
padding zeros. `_project_tables` does that, keyed off the checkpoint's own
`feat_dim`, and records the result as `observation_mode` in the manifest and the
report:

| `feat_dim` | width | mode | blocks |
|---|---|---|---|
| 49 | 13 + 4×9 | `legacy` | base + 9 spell numbers |
| 69 | 13 + 4×14 | `mechanics` | + kill/push/AP/MP/duration |
| 81 | 13 + 4×17 | `full` | + summon bodies/HP/damage |

Consequence for interpretation: with the shipped checkpoint the sim plays the
**legacy world**, without instant-kill, push, AP/MP-drain or summon mechanics.
The calibration describes the policy the product actually runs — `live_policy`
builds boards without those tables, so it is 49-wide too — but it does not
describe the mechanics the modern corpus can express. A checkpoint at 81 is a
training job, not a calibration job.

| family | levels | boss_prob | group_weights | purpose |
|---|---|---|---|---|
| `solo` | 1-60 | 0.15 | 0.25,0.35,0.25,0.15 | published distribution |
| `boss` | 1-60 | 0.35 | default | boss coverage |
| `groups` | 1-60 | 0.15 | 0.10,0.20,0.30,0.40 | hard groups |
| `ood` | 61-80 | 0.15 | default | extrapolation probe, **not fitted** |

Each family is built twice: train seed `S`, validation seed `S+1000`. The split
is by seed/shard, never by random rows, because adjacent boards are correlated.

## 4. Pipeline

1. Build each shard with `combat.encounter.build_dataset.build()`; save npz plus
   a meta JSON next to it.
2. Load the checkpoint once. `config_from_payload` -> `initial_state` ->
   `jax.jit(make_eval_rollout(cfg, 2 * max_rounds, opponent="heuristic"))`.
3. Run chunked rollouts (default 4096 boards per JIT call). Keep the JIT warm
   across chunks; fold the PRNG key per chunk.
4. For each board, reuse `labels._player_facts`, `labels._enemy_facts`, and
   `estimate_from_facts` to get the exact feature contract and `raw_score`.
5. Fit a standardised logistic on the train shards with the same update as
   `fit_calibrator`, vectorised in NumPy; export through `FightCalibrator.to_dict()`.
6. Evaluate on the validation shards; write the artifacts below.

## 5. Statistical protocol

- Split by shard/seed, never random rows.
- Require at least 20 rows with both classes to fit; target >= 20k train and
  >= 5k validation.
- Report ECE (10 bins), Brier, log-loss, accuracy, and AUC against `raw_score`
  as the baseline; add 500-draw bootstrap confidence intervals.
- Report per-bucket ECE for `level_gap`, `group_size`, `has_boss`, `hp_ratio`.
- Gate for the sim artifact: held-out ECE <= 0.10, Brier <= raw_score, and
  AUC >= raw_score. The stricter target is AUC >= raw_score + 0.02.
- Compute the support envelope (min/max of every feature on train) and count
  validation rows outside it.
- Do not report in-sample ECE as evidence: `calibration_report` itself says it
  is optimistic (`combat/fight_estimate.py:393-395`).

## 6. Artifacts

| file | contents |
|---|---|
| `fight_calibrator.sim.json` | `FightCalibrator.to_dict()` schema, `source: "sim"` |
| `calibration_report.json` | held-out metrics, CIs, bins, baseline comparison, gate |
| `coverage_atlas.json` | bucket x (n, win_rate, mean_p, ece, supported), support envelope, bootstrap shadow |
| `sim_vs_live.json` | descriptive comparison on the live corpus |
| `manifest.json` | git SHA, checkpoint SHA-256, config, args, versions, device |
| `labels_train.jsonl`, `labels_val.jsonl` | per-board provenance |

The atlas also carries a **bootstrap shadow**: for every sim board it runs the
current live guard (`estimate_from_facts(..., bootstrap=True)`) and reports how
often it authorizes, how many sim wins it refuses, how many sim losses it
allows, and the top refusal reasons. That is a safety case for the current
envelope, not a replacement for it.

## 6a. What the atlas is for

1. **Audit the current guard.** The shadow's refused-win and allowed-loss
   fractions show where the bootstrap envelope is over- or under-conservative.
   A cell with many refused wins is a candidate for a narrower, evidence-backed
   envelope later; a cell with allowed losses is a bug or a missing fact.
2. **Prioritize live collection.** The live gate needs 40 resolved fights with
   12 in the evaluation slice. The atlas names the cells with the highest
   uncertainty, so the agent can record those fights first instead of
   re-measuring the easy ones.
3. **Seed the online calibrator.** The sim coefficients can initialize
   `online_learn.py` as a prior, so the live fit starts from a sensible
   probability surface. Promotion still requires the live AUC/Brier/ECE gate;
   the prior is not evidence.

## 7. Kaggle mechanics

- T4 x2 or P100. `jax[cuda12]` on T4; the script falls back to CPU and reports
  the device in the manifest.
- 9-hour session limit: checkpoint per shard and resume by file existence.
- 20 GB working disk: eight shards at 8192 boards are well under 1 GB; the
  labels are roughly 100 MB at 65k rows.
- Keep the dataset private. Do not publish Ankama assets.
- No inbound network. Download the artifacts at the end of the session.

## 8. Integration

- Done 2026-12-04: `fight_calibrator.sim.json` is installed as
  `models/fight_calibrator.sim.json` (byte-identical to the Kaggle artifact).
  It is **not** over `models/fight_calibrator.json`, which is still absent, so
  the live guard still runs under the bootstrap envelope.
- `FightAdvisor(calibrator_path=...)` already accepts a path, so offline and
  benchmark runs can opt in without touching the live default. Verified: the
  installed path loads with `source: "sim"`, `n: 24576`, and flips that
  advisor's `bootstrap` to `False`, while a default `FightAdvisor()` still has
  `calibrator: None` and `bootstrap: True`.
- `combat/online_learn.py` remains the only promotion path for the live guard.
- Rejected follow-up: a global `DOFUS_FIGHT_CALIBRATOR` env override. Loading a
  calibrator sets `FightAdvisor.bootstrap = False`, which drops the entire
  bootstrap envelope — boss opt-in, the four-member cap and the HP floor
  included. An env var is process-wide and easy to inherit into a live run; a
  per-call `calibrator_path=` is explicit and cannot leak. Offline runs should
  pass the path.

## 9. Risks and edge cases

- **Sim-to-live shift**, especially the invented enemy attack lines in the
  non-touch path. Prefer `--touch-dir` when the client tables are available.
- **Policy and opponent dependence**: the label is the outcome under
  `encounter_selfplay.pkl` against the scripted heuristic. Changing either
  invalidates the calibrator.
- **Class imbalance**: most sim fights may be wins; the fit refuses a one-class
  set, and the report must include the base rate.
- **Mechanic-table difference**: `labels._load` loads only the seven core
  `spell_*` tables; `env.step` treats the eight mechanic/summon tables as
  optional (`combat/encounter/labels.py:34-37` vs
  `combat/encounter/env.py:151-160`). The runner loads every `spell_*` key, so
  boards with forced effects or summons play with those columns instead of
  zeros. That is the richer behavior, but it means the runner's outcomes are
  not bit-identical to `labels.export` on the same corpus.
- **Fitter parity**: `fit_calibrator` is pure Python. The runner uses a
  vectorised equivalent; `--parity` compares both on a subsample.
- **Live transfer**: 22 rows is far too few for a transfer claim. The
  `sim_vs_live.json` report is descriptive only.

## 10. Verified in code

- Checkpoint config: allies=1, enemies=4, spells=4, max_rounds=24.
- Feature contract: eight features (`level_gap`, `group_size`, `turns_to_kill`,
  `turns_to_die`, `hp_ratio`, `hp_loss_fraction`, `has_boss`,
  `unknown_members`) at `combat/fight_estimate.py:110-119`.
- Calibrator schema and `predict()` at `combat/fight_estimate.py:193-275`.
- `p_win` is only computed when confidence is not `low`
  (`combat/fight_estimate.py:678-686`).
- `raw_score` is bounded in (0, 1): `turns_to_die / (turns_to_die + turn_cost)`
  at `combat/fight_estimate.py:642`.

## 11. Run 1 result (2026-12-04, Kaggle 2x T4, jax 0.11.1)

65,536 simulated fights: 4 families x (train seed 7, val seed 1007) x 8,192
boards, plus a 16,384-board OOD probe at levels 61-80. Wall clock 65 s for the
full run, 25 s for the smoke gate. Artifacts in `kaggle/fight_calibration/out/`.

| metric | sim calibrator | `raw_score` baseline |
|---|---|---|
| ECE | **0.0134** (95% CI 0.0106-0.0179) | 0.2682 |
| Brier | **0.1104** | 0.2443 |
| log loss | **0.3504** | 0.7222 |
| AUC | **0.9241** | 0.8488 |
| accuracy | **0.8441** | 0.6120 |

Gate `ece <= 0.10 and brier <= raw_score and auc >= raw_score`: **pass**. Fitter
parity against the pure-Python `fit_calibrator` on the same 500 rows:
**1.9e-15** max coefficient difference.

Class balance was healthy enough to fit (wins per family: solo 4,845/8,192,
boss 4,591, groups 3,395, ood 4,126), so no one-class refusal.

### 11a. Where the guard actually bites

Every refusal, grouped by the rule that fired first (validation corpus, 24,576
boards):

| rule | n | win% | reading |
|---|---|---|---|
| level gap (`-level_gap > 0`) | 12,493 | 62.6% | over-conservative |
| boss opt-in | 5,285 | 46.2% | preference, not safety |
| group size (>3) | 4,812 | **10.4%** | earning its keep |
| expected HP loss | 110 | 62.7% | marginal |
| raw score floor (0.65) | 77 | **18.2%** | earning its keep |
| expected turns (>20) | 1 | 0% | inert |
| *allowed* | 1,798 | 94.3% | 0.74% of these lost |

The aggregate "86.5% of refusals were winnable" is true but misleading. The
group-size rule looks like the obvious thing to relax, and it is the one rule
that should not be: those 4-member groups win 10.4% of the time, and lifting the
cap alone adds 14 fights (1,798 -> 1,812) because the survivors then fail the
raw-score and HP-loss limits behind it. The level gap is the only lever with
real reach.

### 11b. What the live rows say, and why they do not promote anything

`sim_vs_live.json` has 13 usable rows and **all 13 are wins** (mean predicted
0.645). Two readings, and the data cannot separate them: the live log is
selection-biased toward successful fights, or the sim opponent is harder than
live play. Either way `combat/online_learn.py` still owns promotion, and the
sim calibrator stays out of `models/`.

## 12. Envelope settings, measured

`tools/fight_envelope_sweep.py` replays the envelope over the labelled corpus at
other constants. It refuses to print a table unless it first reproduces every
recorded decision at the current settings — it does, 0 mismatches on 24,576
boards — so the numbers below are the same rule order the product runs, not an
approximation of it.

`DOFUS_BOOTSTRAP_LEVEL_GAP` is already an environment override
(`combat/fight_estimate.py:86`), so every row here is a restart, not a patch.

| `--gap` | fights allowed | win% | loss% | vs today |
|---|---|---|---|---|
| 0 (today) | 1,798 | 94.3% | 5.7% | 1.00x |
| 1 | 3,230 | 91.5% | 8.5% | 1.80x |
| 2 | 5,117 | 88.2% | 11.8% | 2.85x |
| 3 | 6,872 | 86.3% | 13.7% | 3.82x |
| 4 | 8,429 | 85.0% | 15.0% | 4.69x |
| 6 | 10,101 | 83.2% | 16.8% | 5.62x |

Reading: the first point of gap is the cheapest — 1.8x the fights for 2.8 points
of loss rate. Beyond gap 2 the curve flattens, and each further point buys less
coverage for more losses. The shape holds inside each family rather than being
carried by one of them (gap 1 loss rate: solo 8.2%, boss 7.8%, groups 10.1%;
gap 2: 10.4%, 10.8%, 15.8%), so this is not an artefact of mixing distributions.

**Recommendation:** set `DOFUS_BOOTSTRAP_LEVEL_GAP=1` first, run it live for a
session, and compare the realised loss rate against the 8.5% predicted here.
Step to 2 only if live comes in under that. Do not touch the group-size cap: it
is the one rule the data defends.

Two limits on the transfer. Sim boards start at full HP, so the envelope's HP
term is 1.0 in every row and the sweep cannot speak to damaged players starting
a fight. And the opponent is the scripted heuristic, not a player, so the
absolute loss rates will not carry over — the monotone shape should. This is an
authorization-policy change, not a model change; it does not make the estimator
more accurate, it makes the guard less pessimistic.

## 13. The exploration quota

### 13a. Why the live calibrator was unreachable

The live ledger on 2026-12-04 held 18 fight outcomes, 13 of them resolved, and
**all 13 were wins**. That is not a logging bug: `FightLedger.resolve` leaves a
row unresolved rather than guessing (`combat/fight_estimate.py:1639-1680`), and
the guard only authorises fights it expects to win. The consequence is
structural — `fit_calibrator` returns `None` when the labels are one class
(`combat/fight_estimate.py:350-351`), so no number of sessions would ever
produce a live calibrator, and `online_learn.MIN_FIGHTS` of 40 could never be
met with a usable set. The guard was training its successor on a dataset with no
negatives.

### 13b. What the quota does

`DOFUS_BOOTSTRAP_EXPLORE` (default **0**, off) authorises a fraction of refused
fights anyway, tagged `authorization: "exploration"` with `exploration_of`
naming the rule that was overridden. Four properties keep it from being a
loosening of the guard in disguise:

- **Near misses only.** A row qualifies only if it fails *exactly one* rule, and
  by no more than that rule's band (`EXPLORE_BANDS`): 2 levels, 0.15 raw score,
  0.10 HP-loss fraction, 5 turns.
- **Group size and player HP are never explored.** Four-member groups win 10.4%
  of the time, so that rule is right; the HP floor fires when the *player* is
  hurt, which is a state to recover from.
- **One board, one verdict.** The draw is a blake2b hash of the board's own
  features and member levels, not a coin flipped per call. The brain
  re-estimates a group several times while deciding; a fresh draw would flap
  between authorised and refused and the agent would start and abandon the same
  fight. A threshold on that uniform also means raising the rate only adds
  boards instead of reshuffling them.
- **Boss opt-in and missing measurements are untouchable.** They are refused
  upstream of the envelope, and exploring them buys a label the fitter cannot
  use.

### 13c. Measured cost, on the same 24,576 boards

| `DOFUS_BOOTSTRAP_EXPLORE` | extra fights | wins | losses | marginal win% | total loss% |
|---|---|---|---|---|---|
| 0.05 | 172 | 153 | 19 | 89.0% | 6.19% |
| 0.10 | 345 | 307 | 38 | 89.0% | 6.58% |
| 0.20 | 676 | 580 | 96 | 85.8% | 8.04% |
| 0.50 | 1,722 | 1,464 | 258 | 85.0% | 10.26% |
| 1.00 | 3,387 | 2,866 | 521 | 84.6% | 12.03% |

Baseline is 1,798 fights at a 5.73% loss rate. For contrast, a quota that drew
uniformly from *all* refusals at 10% would add 1,772 fights for **900** losses,
because the general refusal population wins only 51% — 24x the losses for 5x the
fights. The band is what makes the trade acceptable.

It composes with §12: with `DOFUS_BOOTSTRAP_LEVEL_GAP=1` the remaining gap
refusals start at two levels over, so the same band explores gaps 2-3 rather
than 1-2.

### 13d. Reading the result

Exploration rows are legitimate labels but they are *not* a calibrated claim and
must not be read as one. Their purpose is to fill the negative class so
`combat/online_learn.py` can eventually fit and gate a real calibrator; until
that gate passes, `models/fight_calibrator.json` stays absent and every fight
remains bootstrap-authorised. A useful first check once rows accumulate: the
realised win rate of `authorization: "exploration"` rows against the 85-89%
predicted here.

