# Year 2 — Latent-State / Residual Miner

## Goal

Model the gap between what the explicit IR/policy predicts and what the environment actually does. Year 2 mines **residuals** (unexplained transitions, verdict disagreements, hidden preconditions) and proposes **active probes** that reduce uncertainty about latent state.

## Current Repo Grounding

| Existing artifact | What it does now | Gap Year 2 addresses |
|---|---|---|
| `dofus-network/agent/foresight.py` | Candidate-conditioned move/gain/curve prediction from objective features; flat/abstain signal | Predicts coarse progress, not latent causes; no explicit residual model when prediction disagrees with outcome |
| `dofus-network/agent/verifier.py` | Rule/model/human verdicts (`advanced/noop/failed/blocked`), drift detection, latency residual | Residual is mostly timing/label disagreement; no latent-state hypothesis tracking |
| `dofus-network/agent/gate.py` | Repeat-streak shadow gate over non-advance outcomes | Treats repeated misses as streaks; does not distinguish hidden precondition vs bad action vs latent world state |
| `dofus-network/agent/knowledge_store.py` | Mutable facts with provenance/confidence/disputes/TTL | Stores discovered facts, but not structured latent hypotheses or probe outcomes |
| `dofus-network/planning/thinking_cache.py`, `dofus-network/agent/commitment_ledger.py` | Caches thinking/replan behavior; tracks commitments | No explicit "unknown state variable" ledger with probe plan |
| `dofus-network/sim/rollout.py`, `dofus-network/sim/world.py` | Rollout/simulation for decisions | Sim assumes modeled dynamics; residual miner should quantify model-vs-live gaps |

## Deliverables

- `residual_miner.py` - mines prediction/observation/verifier disagreements into residual records.
- `active_probe.py` - selects information-gathering probes under safety/budget constraints.
- This README - hypotheses, metrics, exit criteria.

## Core Hypotheses

1. **Residuals are structured**: many "noop/failed after ok" cases cluster by missing precondition, hidden UI state, or stale entity belief, not random noise.
2. **Active probing pays off**: a small number of safe read-only probes (`state.snapshot`, `quest.list`, `ui.icons`, `inv.list` per `agent/schema.py`) can resolve a large fraction of latent uncertainty before costly world-changing actions.
3. **Residuals should become checks**: high-confidence residual patterns can be promoted into Year 3 verification compiler guards.

## Falsifiable Exit Criteria

Year 2 passes only if all are true on a pre-registered evaluation slice (>= 5,000 action steps, with at least 500 non-advance outcomes):

1. **Residual detection precision**: >= 80% of mined residuals sampled by human audit (n>=200) are genuine unexplained/latent-state gaps, not logging artifacts.
2. **Prediction lift**: adding residual features/hypotheses improves next-outcome prediction (advance/noop/failed/blocked) by >= 3 absolute macro-F1 points over the Year 1/foresight baseline.
3. **Probe efficiency**: active probes resolve >= 30% of targeted latent uncertainties while consuming <= 15% additional steps compared to no-probe policy.
4. **Safety**: probes produce zero prohibited side effects by construction (read-only allowlist enforced; no MOVE/LISTING tools unless explicitly whitelisted with budget).
5. **Promotion signal**: at least 10 mined residual patterns are specific enough to compile into Year 3 check candidates with provenance.

## Negative Result / Stop Condition

Stop or redirect Year 2 if:

- Residuals are mostly unstructured noise (human-audited precision < 60%); or
- Active probes reduce uncertainty but increase mission completion time/cost beyond 25% with no gain in success rate.

In that case, treat latent-state modeling as low ROI for this domain and invest in better explicit observation contracts (Year 1) and deterministic guards (Year 3).

## Interfaces

Inputs:
- IR snapshots/diffs from Year 1 (`research/year1_semantic_lifter`).
- Step logs with `before/after`, tool call, verifier verdict, foresight score, gate shadow.
- Tool schema classes from `dofus-network/agent/schema.py`.

Outputs:
- `ResidualRecord` rows: predicted vs observed, suspected latent variable, confidence, evidence refs.
- `ProbePlan` rows: probe tool, args template, expected information gain, safety class, budget.

## Non-Goals

- No hidden-state oracle from game internals.
- No unsandboxed probing; probes must pass schema validation and read-only/safety policy.
- No production autopilot behavior change.
