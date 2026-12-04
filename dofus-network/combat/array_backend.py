"""Shared JAX/numpy array backend loader for combat models."""

from __future__ import annotations

import os
from typing import Any, Callable, Dict, List, Tuple


def load(env_var: str, *, wrap_jax_at: bool = False) -> Dict[str, Any]:
    force_numpy = os.environ.get(env_var, "").strip().lower() == "numpy"
    ns: Dict[str, Any] = {"FORCE_NUMPY": force_numpy, "Array": Any}

    try:
        if force_numpy:
            raise ImportError(f"{env_var}=numpy")
        import jax
        import jax.numpy as jnp
        from jax import lax as _lax

        ns.update({"jax": jax, "XP": jnp, "HAS_JAX": True, "BACKEND": "jax",
                   "JAX_IMPORT_ERROR": None, "f32": jnp.float32})

        def relu(x: Any) -> Any:
            return jax.nn.relu(x)

        def softmax(x: Any, axis: int = -1) -> Any:
            return jax.nn.softmax(x, axis=axis)

        def log_softmax(x: Any, axis: int = -1) -> Any:
            return jax.nn.log_softmax(x, axis=axis)

        def rsqrt(x: Any) -> Any:
            return _lax.rsqrt(x)

        def jit(fn: Callable, **kwargs: Any) -> Callable:
            return jax.jit(fn, **kwargs)

        def tree_map(fn: Callable, tree: Any) -> Any:
            return jax.tree_util.tree_map(fn, tree)

        def tree_leaves(tree: Any) -> List[Any]:
            return jax.tree_util.tree_leaves(tree)

        if wrap_jax_at:
            class _IndexAt:
                def __init__(self, array: Any) -> None:
                    self._array = array

                def __getitem__(self, index: Any) -> "_Indexed":
                    return _Indexed(self._array, index)

            class _Indexed:
                __slots__ = ("_array", "_index")

                def __init__(self, array: Any, index: Any) -> None:
                    self._array = array
                    self._index = index

                def set(self, value: Any) -> Any:
                    return self._array.at[self._index].set(value)

                def add(self, value: Any) -> Any:
                    return self._array.at[self._index].add(value)

            def at(array: Any) -> _IndexAt:
                return _IndexAt(array)
        else:
            def at(array: Any) -> Any:
                """jax's functional indexed update, `x.at[idx].set(v)` / `.add(v)`."""
                return array.at

        class _Random:
            """jax.random under a name the model can call without knowing the backend."""

            @staticmethod
            def split(key: Any, count: int) -> Any:
                return list(jax.random.split(key, count))

            @staticmethod
            def normal(key: Any, shape: Tuple[int, ...]) -> Any:
                return jax.random.normal(key, shape)

        random = _Random()

    except ImportError as _import_error:  # the installed copy lands here
        import numpy as XP

        ns.update({"jax": None, "XP": XP, "HAS_JAX": False, "BACKEND": "numpy",
                   "JAX_IMPORT_ERROR": "%s: %s" % (type(_import_error).__name__, _import_error),
                   "f32": XP.float32})

        def relu(x: Any) -> Any:
            return XP.maximum(x, 0.0)

        def softmax(x: Any, axis: int = -1) -> Any:
            shifted = x - XP.max(x, axis=axis, keepdims=True)
            exp = XP.exp(shifted)
            return exp / XP.sum(exp, axis=axis, keepdims=True)

        def log_softmax(x: Any, axis: int = -1) -> Any:
            shifted = x - XP.max(x, axis=axis, keepdims=True)
            return shifted - XP.log(XP.sum(XP.exp(shifted), axis=axis, keepdims=True))

        def rsqrt(x: Any) -> Any:
            return 1.0 / XP.sqrt(x)

        def jit(fn: Callable, **kwargs: Any) -> Callable:
            return fn  # no tracing, no compiled path

        def tree_map(fn: Callable, tree: Any) -> Any:
            if isinstance(tree, dict):
                return {key: tree_map(fn, value) for key, value in tree.items()}
            if isinstance(tree, (list, tuple)):
                return type(tree)(tree_map(fn, value) for value in tree)
            return fn(tree)

        def tree_leaves(tree: Any) -> List[Any]:
            if isinstance(tree, dict):
                leaves: List[Any] = []
                for value in tree.values():
                    leaves.extend(tree_leaves(value))
                return leaves
            if isinstance(tree, (list, tuple)):
                leaves = []
                for value in tree:
                    leaves.extend(tree_leaves(value))
                return leaves
            return [tree]

        class _Indexed:
            __slots__ = ("_array", "_index")

            def __init__(self, array: Any, index: Any) -> None:
                self._array = array
                self._index = index

            def set(self, value: Any) -> Any:
                out = self._array.copy()
                out[self._index] = value
                return out

            def add(self, value: Any) -> Any:
                out = self._array.copy()
                # Unbuffered, exactly like jax's `.add`: several rows landing on the same cell
                # accumulate instead of one silently winning. `out[idx] += v` would do the latter.
                XP.add.at(out, self._index, value)
                return out

        class _IndexAt:
            __slots__ = ("_array",)

            def __init__(self, array: Any) -> None:
                self._array = array

            def __getitem__(self, index: Any) -> _Indexed:
                return _Indexed(self._array, index)

        def at(array: Any) -> _IndexAt:
            """The same functional contract as `x.at[idx]`: the array is never mutated."""
            return _IndexAt(array)

        class _Random:
            """A deterministic stand-in so modules stay importable without jax.

            Training never runs here -- it needs jax's gradients -- but a module that cannot be
            imported is worse than a function that refuses, so the shapes exist and the calls refuse
            loudly instead of at import time.
            """

            @staticmethod
            def split(key: Any, count: int) -> Any:
                raise RuntimeError("the random stream needs the jax backend; the numpy fallback is "
                                   "for inference only (train on a machine with jax)")

            @staticmethod
            def normal(key: Any, shape: Tuple[int, ...]) -> Any:
                raise RuntimeError("the random stream needs the jax backend; the numpy fallback is "
                                   "for inference only (train on a machine with jax)")

        random = _Random()

    ns.update({
        "relu": relu, "softmax": softmax, "log_softmax": log_softmax, "rsqrt": rsqrt,
        "jit": jit, "tree_map": tree_map, "tree_leaves": tree_leaves, "at": at, "random": random,
    })
    return ns
