# Execution Status — Self-Auditing Execution-Grounding Stack

Date: 2026-12-01
Objective: execute the 5-year plan (merged with immediate corpus/ranker fixes) using parallel agents.

## Active agents (20)

| Session | Scope | Type |
|---|---|---|
| ses_dccf68c41ffete2OXpJ8GYJETG | Hidden-fail term, nav delta/rate fix, regen corpus | general |
| ses_dccf68c3effe2Y082UkR6AAFRw | mask_only_brier baseline+gate, control-tool weak exclusion, per-tool auc updates | general |
| ses_dccf68c1effeVcuZUVUrDlMIC3 | TargetEnricher loud resolution floors | general |
| ses_dccf68c1dffeDhEVKiZeSvsr5k | c border-bit mapping evidence + farm positive control | general |
| ses_dccf68c1dffdp8RKKJXl9KZRCK | policy/loader control-tool weak handling + suppression test | general |
| ses_dccf68c19ffdVXRPryDhWD0MfM | Year 1 semantic lifter audit (read-only) | explore |
| ses_dccf68c06ffeYNssNieRbIqirI | Year 2 latent-state synthesizer audit (read-only) | explore |
| ses_dccf68c02ffemLVEC4dMxNtWOC | Year 3 verification compiler audit (read-only) | explore |
| ses_dccf68bc7ffesdgEr8Eis1x4KO | Year 4 conformal planner audit (read-only) | explore |
| ses_dccf68bc5ffdySJ0BTPLSfRgFr | Year 5 cross-domain benchmark audit (read-only) | explore |
| ses_dccf68bc2ffdT697ny50mB0s3e | Research scaffolding dirs/skeletons (5 years) | general |
| ses_dccf68bbfffepMSVmf9dZT2QKN | mask-only runtime metric logging | general |
| ses_dccf68bbeffe2ZhhHBoYgGHcrF | dump_static/build_text_join robustness + smoke | general |
| ses_dccf68b63ffeAKkqbyJzVbKRyM | c border-bit mapping evidence (read-only) | explore |
| ses_dccf68b62ffeqLoUU5MAv69kAj | farm bit positive-control evidence (read-only) | explore |
| ses_dccf688deffe2H4Di30mhCMF7P | verification compiler skeleton + 20 adversarial cases | general |
| ses_dccf6883cffeBZTZARrFFGvU6x | calibration_report.py + ope_report.py | general |
| ses_dccf6883affethdRSUv55yrm0u | conformal prediction skeleton + eval | general |
| ses_dccf68839ffeC7QPvO68tOhAUf | symbolic planner skeleton | general |
| ses_dccf68837ffePrfe7U9vX4kwrW | env IR skeleton tests | general |

## Merged immediate fixes (from latest two prompts)

1. **Hidden-cause failure term**: add `HIDDEN_FAIL` per tool so per-tool AUC is not deterministic/1.0; target ~0.85-0.95. If still 1.0, find leak.
2. **Mask-only baseline/gate**: `mask_only_brier` on E_active_legal; gate `E_active_legal.brier < mask_only_brier - 0.01`; report delta in decisions.md. Ranker stays redundant until it clears mask-only on measured.
3. **Control tools not weak**: exclude `state.snapshot`, `ui.*` from weak-tool gate; keep in reporting/candidate set.
4. **nav.goto 0.8778**: explain inflation vs NAV_SUCCESS=0.85, assert on observed mechanism; delta must count position.
5. **TargetEnricher loud**: resolution report per field; fail capture when quest.advance step_id <0.9 while DBs present; floors step_id 0.9, objective_id 0.8, expected_reply_ids 0.7.
6. **c bit naming**: map getChangeMapFlags literals to {left,right,top,bottom} with byte offsets; no mass border decode before table exists.
7. **Farm positive control**: confirm client/map evidence for l&32 cell, record map/cell/l/evidence in recon/cell_bits.json.

## 5-year stack scaffolding

- Year 1: Protocol & Client Semantic Lifter (Env-IR, diff, contract tests)
- Year 2: Causal Residual & Latent-State Synthesizer (residual mining, active probing)
- Year 3: Anti-Shortcut Verification Compiler (typed contracts, fuzzing, OPE/calibration, promotion certs)
- Year 4: Conformal Neuro-Symbolic Planner (conformal bounds, symbolic planner, graceful degradation)
- Year 5: Cross-Domain Execution Benchmark & Port (web/API, infra/devops)

## Next consolidation step

When agent results land: rerun generator->ablation/per_tool_auc->smoke/state-seeker tests, update decisions.md with mask_only delta and per-tool AUCs, then continue with static dump/coverage and measured-capture prep.
