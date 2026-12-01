# Year 4 — Conformal Planner

## Goal

Plan over symbolic action/goal structures with **calibrated uncertainty**. Year 4 combines the existing symbolic AND/OR planner and split-conformal acceptance into a planner that can say: "this plan is feasible within risk bound α, this branch is ambiguous, abstain/replan/probe here."

## Current Repo Grounding

| Existing artifact | What it does now | Gap Year 4 addresses |
|---|---|---|
| `dofus-network/planning/planner.py` | AND/OR search over acquire/buy/farm/craft/quest with expected-minute ranking; alternatives kept | Ranks by expected minutes/estimate; no finite-sample coverage over branch outcomes |
| `dofus-network/planning/risk.py` | CVaR and Thompson sampling over posterior samples | Risk-sensitive, but not conformal coverage; no integrated abstention contract for planner branches |
| `dofus-network/ai/conformal.py` | Split-conformal prediction sets for tool acceptance (`score=1-p(y|x)`) | Calibrates tool choice only; not connected to multi-step symbolic plans or cost intervals |
| `dofus-network/planning/bandit.py`, `planning/experience.py` | Strategy ranking/posteriors from experience | Useful priors/posteriors, but no distribution-free guarantee on selected plan |
| `dofus-network/agent/foresight.py` | Candidate move/gain/curve prediction | Local action scoring; not integrated as calibrated branch predictor in symbolic planner |
| `dofus-network/agent/autopilot.py` | Chooses/executes actions; replans on failures | No plan-level conformal abstention/replan policy with auditable coverage target |

## Deliverables

- `conformal.py` - conformal wrappers for plan branch/action scoring and set-valued decisions.
- `symbolic_planner.py` - symbolic planner skeleton that consumes calibrated branch estimates and emits abstain/replan/probe decisions.
- This README - falsifiable exit criteria.

## Planning Contract

Year 4 planner output should include:

1. **Selected plan** - symbolic plan tree/steps.
2. **Prediction set / interval** - conformal set for action choice or interval for cost/risk.
3. **Coverage target** - `alpha`, calibration set identity, and score definition.
4. **Decision** - `execute | abstain | probe | replan | safe_stop`.
5. **Audit trail** - why branches were rejected, which checks/uncertainty triggered fallback.

## Falsifiable Exit Criteria

Year 4 passes only if all are true on a pre-registered offline replay + shadow-live evaluation:

1. **Coverage**: empirical coverage >= `1-alpha-0.02` for selected prediction sets/intervals at configured alpha levels (e.g., 0.1, 0.2).
2. **Abstention utility**: when planner abstains/replans due to ambiguity, downstream failure rate decreases by >= 20% relative to forced-argmax/mean baseline on ambiguous cases.
3. **Plan quality**: among executed plans, median realized cost regret vs oracle feasible plan is <= 15%.
4. **Safety**: zero block/abort-level Year 3 check violations caused by planner-selected actions in shadow mode.
5. **Latency**: p95 planning+calibration overhead <= 100 ms per decision on reference machine.

## Negative Result / Stop Condition

Stop or redesign Year 4 if:

- Coverage holds but abstention is too frequent (>40% of decisions) making the agent impractical; or
- Abstention improves safety but realized plan regret worsens by >30% with no recovery strategy.

If negative, keep conformal acceptance as a guardrail (`ai/conformal.py`) and restrict symbolic planning to deterministic low-risk domains.

## Integration Plan

- Shadow mode first: log conformal planner decisions beside `planning/planner.py` and `agent/autopilot.py`.
- Reuse Year 3 compiler checks as hard constraints before executing any selected action.
- Promote residual patterns (Year 2) into probe actions when prediction sets are ambiguous.

## Non-Goals

- No claim of conditional coverage for all states; marginal coverage only unless explicitly stratified/Mondrian.
- No replacement of symbolic planner with end-to-end black-box planning.
- No production auto-execution without shadow evaluation and Year 3 checks.
