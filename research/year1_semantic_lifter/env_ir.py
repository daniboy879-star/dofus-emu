"""Environment IR skeleton.

Defines minimal intermediate representation types for semantic lifting.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class Entity:
    """A named entity observed in the environment."""

    id: str
    kind: str
    attributes: Dict[str, Any] = field(default_factory=dict)


@dataclass
class Observation:
    """A structured observation snapshot."""

    entities: List[Entity] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class Action:
    """A candidate or executed action."""

    name: str
    args: Dict[str, Any] = field(default_factory=dict)
    preconditions: List[str] = field(default_factory=list)
    effects: List[str] = field(default_factory=list)


@dataclass
class EnvIR:
    """Top-level environment intermediate representation."""

    observations: List[Observation] = field(default_factory=list)
    actions: List[Action] = field(default_factory=list)
    entities: List[Entity] = field(default_factory=list)
    schema_version: str = "0.1-skeleton"

    def validate(self) -> bool:
        """Minimal structural validation for the skeleton."""
        return isinstance(self.schema_version, str) and self.schema_version != ""
