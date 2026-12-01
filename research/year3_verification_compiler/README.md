# Year 3 — Verification Compiler

## Goal

Compile semantic/precondition/safety claims into **executable checks** that run before, during, or after action execution. The compiler turns documented rules and mined residuals into auditable check artifacts, not scattered `if` statements.

## Current Repo Grounding

| Existing artifact | What it does now | Gap Year 3 addresses |
|---|---|---|
| `dofus-network/agent/gate.py` | `RuleGate` shadow veto on repeat streaks; no behavior change | Single heuristic, shadow-only; not a compiled check suite with coverage/audit |
| `dofus-network/agent/verifier.py` | Post-hoc verdict/drift labeling; rule/model/human arbitration | Verification is after execution; checks are not compiled from specs into pre-execution guards |
| `dofus-network/agent/consult_gate.py`, `dofus-network/agent/constraint_corpus.py` | Consultation/constraint mechanisms | Constraints exist but are not unified into a compiled, testable check IR |
| `dofus-network/agent/schema.py` | Tool arg validation, tool classes (read_only/moves/lists) | Validates shape, not rich semantic preconditions from obs_spec/residuals |
| `obs_spec.md` | Per-tool gating predicates table | Human-readable predicates; not executable or adversarially tested |
| `schema/*.json` | Wire/tool schema contracts | No compiled semantic guard schema or adversarial case format |
| `tests/` | Regression/unit tests | No systematic adversarial suite for verification compiler behavior |

## Deliverables

- `compiler.py` - compiles check specs into executable check objects / IR.
- `adversarial_suite.yaml` - 20 named adversarial cases with placeholders for inputs, expected decisions, and evidence.
- This README - check model, falsifiable exit criteria.

## Check Model

A compiled check has:

- **id**: stable name (`pre.nav.goto.path_exists`).
- **phase**: `pre | post | invariant`.
- **target**: tool/action pattern or global invariant.
- **predicate**: executable predicate over IR/observation/action/context.
- **severity**: `info | warn | block | abort`.
- **evidence**: source spec (`obs_spec.md` row, residual record, test id).
- **fallback**: `abstain | replan | probe | ask_human | safe_stop`.

Compilation sources:
1. `obs_spec.md` gating predicates.
2. `agent/schema.py` tool shape/class constraints.
3. Year 2 residual patterns promoted as guards.
4. Hand-authored safety invariants (e.g., no credential leak, no world-changing probe).

## Falsifiable Exit Criteria

Year 3 passes only if all are true:

1. **Compilation coverage**: >= 90% of `obs_spec.md` per-tool gating predicates are compiled into executable checks with traceable evidence.
2. **Adversarial detection**: the compiled suite catches >= 85% of adversarial cases in `adversarial_suite.yaml` (after cases are fully specified), with zero false allows on `block/abort` safety cases.
3. **False-block rate**: on a held-out benign trace set (>= 1,000 steps), false blocks are <= 2%.
4. **Runtime budget**: median pre-execution check overhead <= 10 ms per candidate action on the reference dev machine; p95 <= 50 ms.
5. **Auditability**: 100% of block/abort decisions emit check id, phase, predicate evidence, and fallback.

## Negative Result / Stop Condition

Stop or redesign Year 3 if:

- Compiled checks cannot reach 85% adversarial detection without >5% benign false blocks; or
- Predicate compilation requires pervasive hand-written special cases per tool, indicating the spec/IR abstraction is insufficient.

If negative, fall back to a smaller verified core: schema validation + a hand-audited safety invariant set, and defer general compilation until Year 1/2 abstractions mature.

## Adversarial Suite

`adversarial_suite.yaml` defines 20 initial case names/placeholders spanning:
- schema/arg smuggling,
- stale observation/replay,
- hidden UI/precondition bypass,
- repeat-streak/resource exhaustion,
- credential/provenance leakage,
- planner overconfidence and unsafe fallback.

Cases are placeholders until populated with fixtures from trajectories/tests.

## Non-Goals

- No formal proof of full game correctness.
- No replacement of human review for novel safety cases.
- No production enforcement before shadow metrics pass.
