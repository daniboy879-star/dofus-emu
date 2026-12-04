"""Array backend for the 30M 560-cell combat grid model: jax when available, numpy otherwise.

Mirrors ``combat/encounter/backend.py`` so the same ``models/combat_grid/model.pkl``
checkpoint (108 MB of JAX-trained weights) loads and runs identically on the
training box (jax, jit-compiled) and on the installed embedded interpreter
(numpy, eager). PyPI publishes no cp311 jaxlib wheel, so the shipped interpreter
cannot import jax at all; without this backend the model is silently dead weight
and every fight falls back to the deterministic solver.

Everything the forward pass needs is dense linear algebra -- matmul, layernorm,
relu, masked softmax, einsum, argmax, where, stack, sum, concatenate -- all of
which numpy supplies. A numpy forward is the same computation as jax eager,
just uncompiled, so bit-for-bit identical results on a single board.

``DOFUS_GRID_BACKEND=numpy`` forces the fallback even where jax is installed,
which makes the parity claim testable: same checkpoint, same boards, both
backends, compared by ``combat/plan_benchmark.py``.
"""
from __future__ import annotations

from combat.array_backend import load as _load

globals().update(_load("DOFUS_GRID_BACKEND", wrap_jax_at=True))

__all__ = [
    "XP", "BACKEND", "HAS_JAX", "FORCE_NUMPY", "f32",
    "relu", "softmax", "log_softmax", "rsqrt", "jit",
    "tree_map", "tree_leaves", "random", "at", "JAX_IMPORT_ERROR",
]
