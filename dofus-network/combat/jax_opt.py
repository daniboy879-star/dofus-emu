"""Shared JAX optimizer helpers for combat training scripts."""

from __future__ import annotations

from typing import Any

import jax
import jax.numpy as jnp


def _tree_zeros(params) -> Any:
    return jax.tree_util.tree_map(jnp.zeros_like, params)


def adam_init(params) -> Any:
    return {"m": _tree_zeros(params), "v": _tree_zeros(params), "t": 0}


def adam_update(params, grads, opt, lr: float = 3e-4) -> Any:
    b1, b2, eps = 0.9, 0.999, 1e-8
    t = opt["t"] + 1
    norm = jnp.sqrt(sum(jnp.sum(g * g) for g in jax.tree_util.tree_leaves(grads)))
    scale = jnp.minimum(1.0, 1.0 / (norm + 1e-6))
    grads = jax.tree_util.tree_map(lambda g: g * scale, grads)
    m = jax.tree_util.tree_map(lambda m, g: b1 * m + (1 - b1) * g,
                               opt["m"], grads)
    v = jax.tree_util.tree_map(lambda v, g: b2 * v + (1 - b2) * g * g,
                               opt["v"], grads)
    mh = jax.tree_util.tree_map(lambda x: x / (1 - b1 ** t), m)
    vh = jax.tree_util.tree_map(lambda x: x / (1 - b2 ** t), v)
    params = jax.tree_util.tree_map(
        lambda p, mh, vh: p - lr * mh / (jnp.sqrt(vh) + eps), params, mh, vh)
    return params, {"m": m, "v": v, "t": t}
