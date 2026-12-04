"""Shared tiny NN primitives for encounter models."""
from __future__ import annotations

from typing import Tuple

from combat.encounter.backend import Array, XP, random


def dense(key: Array, fan_in: int, fan_out: int,
          scale: float = 2.0) -> Tuple[Array, Array]:
    w = random.normal(key, (fan_in, fan_out)) * XP.sqrt(XP.float32(scale / max(1, fan_in)))
    return w, XP.zeros((fan_out,), dtype=XP.float32)
