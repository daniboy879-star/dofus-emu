# Year 1 — Semantic Lifter

## Goal

Lift raw runtime observations into a **typed Environment IR** with stable entity IDs, explicit relations, and auditable diffs. The IR is the contract that downstream residual mining, verification, and planning consume instead of ad hoc dict keys.

## Current Repo Grounding

| Existing artifact | What it does now | Gap Year 1 addresses |
|---|---|---|
| `dofus-network/agent/observe.py` | `flatten()` lifts nested snapshot keys (`position.map_id`, `character.level`) into flat planner keys; `redact_packet_secrets()` scrubs credentials | Flattening is key aliasing, not semantic typing; no entity identity, no relation graph, no diff contract |
| `dofus-network/agent/features.py` | `objective_features()` builds fixed-width numeric vectors from objective/state/history | Feature vector is model input, not auditable IR; lossy by design |
| `dofus-network/agent/verifier.py` | `STATE_KEYS` and `drift()` detect coarse world changes/conflicts | Change detection is a hand-picked key list; cannot express "same entity changed field X from A to B" |
| `obs_spec.md` | Defines required UI capture fields and per-tool gating predicates | Spec is documentation, not executable schema/validator |
| `schema/*.json` | JSON schemas for tool calls, bridge directives/health, proxy telemetry | No schema for environment observations or semantic IR |
| `dofus-network/agent/schema.py` | Tool registry, argument validation, read-only/move/listing classes | Tool semantics exist, but observation semantics are implicit |

## Deliverables

- `env_ir_schema.json` - draft JSON Schema for Environment IR v0.
- `lifter.py` - typed dataclasses/interfaces for lifting `state.snapshot`-style observations into IR.
- `ir_diff.py` - typed diff over IR snapshots; classifies entity/field/relation changes.

## IR Design (v0)

The IR has four top-level blocks:

1. **meta** - observation id, timestamp, source (`state.snapshot`, replay, synthetic), schema version.
2. **entities** - typed entities with stable IDs: `player`, `map`, `npc`, `monster_group`, `item_stack`, `quest`, `dialog`, `ui_panel`, `fight`.
3. **relations** - explicit edges: `player@map`, `quest@objective`, `item_stack@owner`, `npc@map`, `dialog@option`.
4. **provenance** - per-field source path, confidence, and redaction status.

IDs are deterministic where possible (`player:self`, `map:<map_id>`, `quest:<quest_id>`, `item:<gid>`). Volatile or ambiguous IDs must carry `id_confidence < 1.0`.

## Falsifiable Exit Criteria

Year 1 passes only if all are true on a held-out trajectory slice (minimum 1,000 consecutive observations, pre-registered before implementation tuning):

1. **Schema validity**: >= 99% of lifted observations validate against `env_ir_schema.json` without manual patching; invalid rows are categorized.
2. **Diff soundness**: >= 95% of `verifier.STATE_KEYS` changes are represented as IR diffs, and sampled false-positive diffs are < 5% on a human-audited 200-diff sample.
3. **Identity stability**: entity ID churn for unchanged player/map/quest entities is < 1% across consecutive observations.
4. **Downstream utility**: a simple planner/verifier prototype consuming IR diffs matches or exceeds the current `flatten + STATE_KEYS` baseline on action-outcome labeling agreement by >= 2 absolute points.
5. **Auditability**: every diff can be traced to source observation paths via provenance; 100% of sampled diffs have a non-empty provenance chain.

## Negative Result / Stop Condition

Stop or redesign Year 1 if, after two iterations on the schema/lifter:

- Schema validity cannot reach 95% without per-fixture special cases; or
- IR diff does not improve labeling agreement over `STATE_KEYS` and adds >20% runtime overhead per observation in the autopilot loop.

A negative result is recorded as evidence that the current flat observation contract is already the right abstraction boundary, and Year 2 should start from residuals over `flatten()` rather than a richer IR.

## Planned Integration Points

- `agent/observe.py`: add optional `lift_to_ir()` path beside `flatten()`; keep `flatten()` as compatibility layer.
- `agent/verifier.py`: compare IR diffs against `STATE_KEYS` during shadow evaluation.
- `agent/recorder.py` / trajectory logs: store IR hash/diff summary alongside raw observation.
- `tests/`: add schema validation and diff regression fixtures before any production wiring.

## Non-Goals

- No change to live autopilot behavior.
- No model training.
- No attempt to infer hidden game state beyond what observations support; unknowns remain explicit.
