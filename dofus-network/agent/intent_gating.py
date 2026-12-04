"""Repeat-streak gate (shadow-only).

Same call re-issued after two misses meets ~2-3% (G48/G51); unchanged retry
succeeds 99% less often than a changed one (G54: streak>=2 keeps 99%+ wins on
four rolling-origin cuts). Records what the gate *would* do; never vetoes live.
"""

from __future__ import annotations

import json
import os
from collections import OrderedDict
from typing import Any

from agent.verifier import READ_ONLY_TOOLS

VETO_AT = int(os.environ.get("DOFUS_GATE_VETO_AT", "2"))
# Bounded: 200k obs left 110k keys resident (2026-11-07). Only streak>=2 matters.
MAX_MISS_KEYS = int(os.environ.get("DOFUS_GATE_MAX_MISS_KEYS", "10000"))
# Volatile per-intent args (2026-10-29): skill_uid rotates per tap, lang is a
# renderer hint, cell is stand position not target.
_DEFAULT_VOLATILE = {"lang", "skill_uid", "cell"}
_env_volatile = os.environ.get("DOFUS_GATE_VOLATILE_ARGS")
VOLATILE_ARGS = set(_env_volatile.split(",")) if _env_volatile else set(_DEFAULT_VOLATILE)


class RuleGate:
    """Consecutive non-advance outcomes per call, minus volatile args."""

    def __init__(self, veto_at: int = VETO_AT) -> None:
        self._misses: OrderedDict[str, int] = OrderedDict()
        self.veto_at = veto_at

    @staticmethod
    def key(tool: str, args: dict[str, Any] | None) -> str:
        clean = {k: v for k, v in (args or {}).items() if k not in VOLATILE_ARGS}
        try:
            payload = json.dumps(clean, sort_keys=True, default=str)
        except (TypeError, ValueError):
            payload = str(clean)
        return f"{tool}|{payload}"

    def observe(self, tool: str, args: dict[str, Any] | None, verdict: str) -> None:
        if tool in READ_ONLY_TOOLS:
            return
        k = self.key(tool, args)
        if verdict == "advanced":
            self._misses.pop(k, None)
            return
        if verdict in ("noop", "failed"):
            self._misses[k] = self._misses.get(k, 0) + 1
            while len(self._misses) > MAX_MISS_KEYS:
                self._misses.popitem(last=False)

    def streak(self, tool: str, args: dict[str, Any] | None) -> int:
        return self._misses.get(self.key(tool, args), 0)

    def shadow(self, tool: str, args: dict[str, Any] | None) -> dict[str, Any]:
        k = self.key(tool, args)
        s = self._misses.get(k, 0)
        return {"rule": k[:160], "streak": s, "would_veto": s >= self.veto_at}

    def clear(self) -> None:
        self._misses.clear()
