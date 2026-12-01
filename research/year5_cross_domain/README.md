# Year 5 — Cross-Domain Execution Grounding

## Goal

Prove the stack is not Dofus-specific glue. Year 5 ports the IR → residual mining → verification compiler → conformal planner contracts to at least one additional domain, measuring transfer cost and auditability.

## Current Repo Grounding

| Existing artifact | Domain / role | Transfer relevance |
|---|---|---|
| `dofus-network/agent/*` | Dofus live agent loop, observation, verification | Primary source domain; defines baseline contracts |
| `dofus-network/combat/*` | Combat simulation/decision | Adjacent subdomain with different state dynamics; candidate internal transfer target |
| `dofus-network/navigation/*`, `dofus-network/planning/*` | Navigation and planning graphs | Structured planning transfer case |
| `dofus-network/networkhealth/*` | Network telemetry/sentinel/forecaster | Non-game ops domain already in repo; strong candidate for cross-domain benchmark |
| `dofus-network/advisor/*` | Gear/economy recommendations | Decision-support domain with different risk/cost model |
| `schema/*.json`, `dofus-network/docs/CURRENT.md` | Contracts and runtime map | Baseline for contract discipline and observability |
| `research/year1..year4/*` | Scaffolds for IR/checks/planning | Artifacts to be generalized |

## Deliverables

- `benchmark_spec.md` - benchmark definition, domains, tasks, metrics, reporting format.
- This README - exit criteria and transfer strategy.

## Transfer Strategy

1. **Freeze contracts**: define domain-neutral interfaces for Observation IR, CheckSpec/Result, ResidualRecord, PlanDecision, and AuditReport.
2. **Implement two adapters**: Dofus (control) + one non-Dofus domain. Candidate non-Dofus domain inside repo: `networkhealth` sentinel/telemetry actions (diagnose, probe, mitigate) or `advisor` recommendation workflows; external candidate: web/repo automation task.
3. **Run same audit harness**: identical report schema, coverage/risk metrics, adversarial case format.
4. **Measure adaptation cost**: lines changed, new domain-specific predicates, and time to first passing benchmark.

## Falsifiable Exit Criteria

Year 5 passes only if all are true:

1. **Cross-domain execution**: the same check/planner/audit harness runs on Dofus and >=1 non-Dofus domain without modifying core contract definitions.
2. **Adaptation budget**: domain adapter + domain-specific checks require <= 20% of total stack code changed, and no changes to Year 1-4 core dataclass contracts beyond additive optional fields.
3. **Audit parity**: >= 95% of required audit fields (provenance, decision, checks, uncertainty, outcome) are present in both domains.
4. **Safety/effectiveness**: in the non-Dofus domain, compiled checks catch >= 80% of adversarial cases and false-block rate <= 5% on benign traces.
5. **Transfer value**: calibrated planner/gate reduces failure or unsafe-action rate by >= 15% relative to domain baseline, with documented cost overhead.

## Negative Result / Stop Condition

Stop or narrow scope if:

- Contract generalization requires domain-specific forks in core IR/check/planner types; or
- The non-Dofus adapter passes schema checks but provides no measurable safety/effectiveness gain over a simple baseline.

If negative, publish the boundary: identify which layers transfer (likely verification compiler/audit) and which remain domain-bound (semantic lifter, some probes).

## Candidate Benchmark Domains

| Candidate | Why | Risk |
|---|---|---|
| `networkhealth` ops | Already in repo; has telemetry, forecasts, actions; clear safety invariants | May be too narrow/synthetic |
| `advisor` recommendations | Structured decisions and cost/risk; easy to audit | Lower execution grounding, more advisory |
| External repo maintenance agent | Real cross-domain transfer; strong audit trail | Requires environment harness outside current repo |

The benchmark spec defaults to one in-repo non-Dofus domain plus one optional external stretch domain.

## Non-Goals

- No claim of universal generality.
- No large-scale multi-domain benchmark before one clean transfer succeeds.
- No production deployment in new domain without domain-specific safety review.
