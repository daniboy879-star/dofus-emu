"""Compatibility shim: objective helpers inlined into agent.planner.

Single prod consumer is planner.py; kept because regression_suites/quest.py
source-inspects this module name.
"""
from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

from agent.planner import QuestPlanner


def level_gate_target(obj: Dict[str, Any]) -> Optional[int]:
    return QuestPlanner._level_gate_target(obj)


def kill_objective_target(obj: Dict[str, Any]) -> Tuple[Optional[int], Optional[int]]:
    return QuestPlanner._kill_objective_target(obj)


def objective_from_observation(entry: Any) -> Optional[Dict[str, Any]]:
    return QuestPlanner._objective_from_observation(entry)
