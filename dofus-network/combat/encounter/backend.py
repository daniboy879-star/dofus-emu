"""The array backend the learned fight models run on: jax when it is there, numpy when it is not.

Why this exists: `models/encounter_selfplay.pkl` -- the trained fight policy -- ships in the
installer, and until now an installed copy could not *use* it. `combat/encounter/model.py`,
`combat/plan_value.py` and `combat/live_policy.py` imported jax at module level, and the interpreter
the payload ships (3.11.9) has no jax: PyPI publishes no cp311 jaxlib wheel at all, and the newest
one that does costs 59.9 MB and is eighteen months old (ARCH_REASSESSMENT.md §L.5). So every
installed fight fell back to the deterministic solver and `/health` said
`backend=solver-only (jax absent)` -- a decided feature that was not in the product.

Everything these modules need from an array library is dense linear algebra -- matmul, layernorm,
relu, masked softmax, `einsum`, `argmax`, `where`, `stack` -- and numpy has all of it. jax stays the
preferred backend on the training box (its `jit` compiles the batch value function); numpy is the
fallback, not a second implementation of the model, so the two cannot drift.

`DOFUS_FIGHT_BACKEND=numpy` forces the fallback even where jax is installed. That is what makes the
parity claim testable on one machine: the same checkpoint, the same boards, both backends, in one
process per run, compared by `combat/plan_benchmark.py`.
"""
from __future__ import annotations

from combat.array_backend import load as _load

globals().update(_load("DOFUS_FIGHT_BACKEND", wrap_jax_at=False))

__all__ = ["XP", "BACKEND", "HAS_JAX", "FORCE_NUMPY", "Array", "f32",
           "relu", "softmax", "log_softmax", "rsqrt", "jit", "tree_map", "random", "at"]
