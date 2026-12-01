# Self-Auditing Execution-Grounding Stack (5-Year Research Program)

This directory holds scaffolding for a 5-year research program to move the Dofus agent from a reactive, partially-heuristic loop toward a **self-auditing execution-grounding stack**: a system that lifts observations into semantic state, models latent/residual dynamics, compiles verification into executable checks, plans under calibrated uncertainty, and transfers the resulting contracts across domains.

The program is grounded in the current codebase, not a greenfield design. Every year has a falsifiable exit criterion; a year is "done" only when its artifact beats the named baseline on a pre-registered metric, or the criterion is explicitly failed and recorded.

## Current Repo Mapping

| Area | Existing files | Role today | Research hook |
|---|---|---|---|
| Observation / flattening | `dofus-network/agent/observe.py`, `obs_spec.md`, `schema/*.json` | Normalizes nested snapshots to flat keys; redacts packet secrets; documents UI capture contract | Year 1 semantic lifter consumes raw observations and emits typed IR |
| Feature / action schema | `dofus-network/agent/features.py`, `dofus-network/agent/schema.py`, `schema/tool_call.schema.json` | Single featuriser for planner/training; tool registry and validation | Year 1 IR diff and Year 3 compiler anchor on declared tools/predicates |
| Execution loop | `dofus-network/agent/autopilot.py`, `dofus-network/agent/executor.py`, `dofus-network/agent/bridge.py` | Observe→choose→guard→execute→settle→verify→decide loop; directive bridge | All years instrument or constrain this loop; Year 3 gates execute |
| Verification / gating | `dofus-network/agent/verifier.py`, `dofus-network/agent/gate.py`, `dofus-network/agent/consult_gate.py`, `dofus-network/agent/constraint_corpus.py` | Rule/model/human verdicts; repeat-streak shadow gate; consultation gating | Year 2 residual labels feed Year 3 compiled checks; Year 4 uses calibrated abstention |
| Foresight / world model | `dofus-network/agent/foresight.py`, `dofus-network/sim/rollout.py`, `dofus-network/sim/world.py` | Candidate-conditioned move/gain prediction; simulation rollout | Year 2 latent-state/residual miner extends beyond move/no-move |
| Planning / uncertainty | `dofus-network/planning/planner.py`, `dofus-network/planning/risk.py`, `dofus-network/ai/conformal.py`, `dofus-network/planning/bandit.py` | AND/OR item planning, CVaR/Thompson risk, split-conformal tool abstention | Year 4 conformal planner composes symbolic plans with calibrated risk |
| Knowledge / memory | `dofus-network/agent/knowledge_store.py`, `dofus-network/planning/kb.py`, `dofus-network/planning/graph_memory.py` | Mutable fact store with provenance; static KB; decision graph | Year 1 IR entities/facts; Year 5 cross-domain memory contracts |
| Evaluation / tests | `tests/`, `dofus-network/tests` (if present), `obs_spec.md`, `dofus-network/docs/CURRENT.md` | Regression/gate tests, observation contract, runtime map | Year 3 adversarial suite and Year 5 benchmark spec become executable gates |

## Five Layers

| Year | Layer | Core question | Primary artifact | Baseline to beat |
|---|---:|---|---|---|
| 1 | Semantic Lifter | Can raw observations be lifted into a stable, typed environment IR with auditable diffs? | `env_ir_schema.json`, `lifter.py`, `ir_diff.py` | `agent/observe.py:flatten` + ad hoc `verifier.STATE_KEYS` change detection |
| 2 | Latent-State / Residual Miner | Which state changes are not explained by the explicit IR, and can active probes reduce that residual? | `residual_miner.py`, `active_probe.py` | Foresight move/gain prediction and rule verifier verdicts on unexplained transitions |
| 3 | Verification Compiler | Can safety/progress claims be compiled into executable, adversarially-tested checks before action execution? | `compiler.py`, `adversarial_suite.yaml` | `agent/gate.RuleGate` shadow streak veto + schema validation |
| 4 | Conformal Planner | Can planning choose actions with finite-sample coverage/risk guarantees over symbolic+learned predictions? | `conformal.py`, `symbolic_planner.py` | `planning/planner.py` expected-minutes ranking + `ai/conformal.py` tool acceptance |
| 5 | Cross-Domain Execution Grounding | Do the IR/check/planner contracts transfer to at least one non-Dofus domain with measured audit cost? | `benchmark_spec.md` | Dofus-only scripts and domain-specific heuristics |

## Status

| Year | Status | Next concrete step | Exit criterion |
|---|---|---|---|
| 1 | scaffold | Implement lifter against recorded `state.snapshot` fixtures; emit IR + diff on trajectory rows | See `year1_semantic_lifter/README.md` |
| 2 | scaffold | Mine residuals from verifier/foresight disagreements on historical trajectories | See `year2_latent_state/README.md` |
| 3 | scaffold | Compile `obs_spec` predicates + gate rules into check IR; run adversarial suite in CI | See `year3_verification_compiler/README.md` |
| 4 | scaffold | Wrap planner branches with conformal cost intervals and abstain/replan policy | See `year4_conformal_planner/README.md` |
| 5 | scaffold | Instantiate benchmark in a second domain with same IR/check/report format | See `year5_cross_domain/README.md` |

## Conventions

- **Skeletons are runnable**: Python files must pass `python -m py_compile`. They expose typed dataclasses/interfaces and raise `NotImplementedError` where research logic is pending.
- **No runtime behavior change by default**: scaffolding lives under `research/` and is not imported by `dofus-network/agent/autopilot.py` or production entry points until an exit criterion is met.
- **Ground claims in artifacts**: new metrics should point to trajectories, tests, or generated reports. Avoid qualitative "seems better" conclusions.
- **Falsify early**: each README includes a negative result that would stop or redirect the year.

## Suggested Reading Order

1. `dofus-network/docs/CURRENT.md` - runtime wiring and known gaps.
2. `obs_spec.md` - observation contract and per-tool gating predicates.
3. `dofus-network/agent/autopilot.py` - live loop and decision stages.
4. `dofus-network/agent/verifier.py` and `dofus-network/agent/gate.py` - current verification/gating baseline.
5. `dofus-network/planning/planner.py`, `dofus-network/planning/risk.py`, `dofus-network/ai/conformal.py` - planning and uncertainty baseline.
6. This directory's year READMEs.
