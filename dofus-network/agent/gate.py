"""Repeat-streak gate (shadow-only). Consecutive non-advance outcomes per call, minus volatile args."""
from __future__ import annotations
import json, os
from collections import OrderedDict
from typing import Any, Dict, Optional
from agent.verifier import READ_ONLY_TOOLS

VETO_AT = int(os.environ.get("DOFUS_GATE_VETO_AT", "2"))
MAX_MISS_KEYS = int(os.environ.get("DOFUS_GATE_MAX_MISS_KEYS", "10000"))
VOLATILE_ARGS = set(os.environ["DOFUS_GATE_VOLATILE_ARGS"].split(",")) if os.environ.get("DOFUS_GATE_VOLATILE_ARGS") else {"lang", "skill_uid", "cell"}


class RuleGate:
    """Consecutive non-advance outcomes per call, minus its volatile arguments."""

    def __init__(self, veto_at: int = VETO_AT) -> None:
        self._misses: OrderedDict[str, int] = OrderedDict()
        self.veto_at = veto_at

    @staticmethod
    def key(tool: str, args: Optional[Dict[str, Any]]) -> str:
        clean = {k: v for k, v in (args or {}).items() if k not in VOLATILE_ARGS}
        try:
            payload = json.dumps(clean, sort_keys=True, default=str)
        except (TypeError, ValueError):
            payload = str(clean)
        return f"{tool}|{payload}"

    def observe(self, tool: str, args: Optional[Dict[str, Any]], verdict: str) -> None:
        if tool in READ_ONLY_TOOLS:
            return
        key = self.key(tool, args)
        if verdict == "advanced":
            self._misses.pop(key, None)
        elif verdict in ("noop", "failed"):
            self._misses[key] = self._misses.get(key, 0) + 1
            while len(self._misses) > MAX_MISS_KEYS:
                self._misses.popitem(last=False)

    def streak(self, tool: str, args: Optional[Dict[str, Any]]) -> int:
        return self._misses.get(self.key(tool, args), 0)

    def shadow(self, tool: str, args: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        key = self.key(tool, args)
        streak = self._misses.get(key, 0)
        return {"rule": key[:160], "streak": streak, "would_veto": streak >= self.veto_at}

    def clear(self) -> None:
        self._misses.clear()
