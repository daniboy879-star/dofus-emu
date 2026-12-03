# Project memory

## AI training policy

- Do **not** run local AI training for now. Training/export work is deferred to
  Kaggle GPU runs.
- Local validation should exercise the shippable runtime only. JAX-dependent
  training suites are opt-in in the gate via `--training`; broad local gate runs
  leave them out and report the omission.
- Keep Kaggle/CI able to run the full training harness with `--training` (and
  `--strict` when a missing wheel should fail a release run).
