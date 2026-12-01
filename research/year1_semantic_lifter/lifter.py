"""Year 1 semantic lifter skeleton.

Provides a minimal, testable lifting interface (EnvIR/Observation/Action/LiftResult)
and richer research scaffolding types (EnvironmentIR/Provenance/JsonSchemaValidator)
for the Env-IR pipeline.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Protocol, Sequence

try:
    from .env_ir import Action, Entity, EnvIR, Observation
except Exception:
    from env_ir import Action, Entity, EnvIR, Observation  # type: ignore

SCHEMA_VERSION = "env_ir.v0"
DEFAULT_SCHEMA_PATH = Path(__file__).with_name("env_ir_schema.json")


@dataclass
class LiftResult:
    """Result of a semantic lift operation."""

    ok: bool
    ir: EnvIR
    errors: List[str] = field(default_factory=list)
    diagnostics: Dict[str, Any] = field(default_factory=dict)


class SemanticLifter:
    """Minimal skeleton lifter compatible with smoke tests.

    Richer lifting/validation hooks live below as research scaffolding.
    """

    name = "semantic_lifter_skeleton"

    def supports(self, obj: Any) -> bool:
        return obj is None or isinstance(obj, dict)

    def lift(self, obj: Any) -> LiftResult:
        if obj is None:
            return LiftResult(ok=True, ir=EnvIR(), diagnostics={"empty": True})
        if not isinstance(obj, dict):
            return LiftResult(
                ok=False,
                ir=EnvIR(),
                errors=[f"unsupported_input_type:{type(obj).__name__}"],
            )

        metadata = dict(obj.get("metadata") or {})
        entities_raw = obj.get("entities") or []
        entities: List[Entity] = []
        for e in entities_raw:
            if isinstance(e, dict):
                entities.append(
                    Entity(
                        id=str(e.get("id", "")),
                        kind=str(e.get("kind", "unknown")),
                        attributes=dict(e.get("attributes") or {}),
                    )
                )
        obs = Observation(entities=entities, metadata=metadata)
        ir = EnvIR(observations=[obs], entities=entities)
        return LiftResult(ok=True, ir=ir)


# ---- Richer research scaffolding (Year 1 Env-IR v0) ----


@dataclass(frozen=True)
class Provenance:
    target_id: str
    field: str
    source_path: str
    confidence: float = 1.0
    redacted: bool = False
    transform: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "target_id": self.target_id,
            "field": self.field,
            "source_path": self.source_path,
            "confidence": self.confidence,
            "redacted": self.redacted,
            "transform": self.transform,
        }


@dataclass
class IREntity:
    id: str
    type: str
    attributes: Dict[str, Any] = field(default_factory=dict)
    id_confidence: float = 1.0
    source_paths: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "type": self.type,
            "attributes": self.attributes,
            "id_confidence": self.id_confidence,
            "source_paths": self.source_paths,
        }


@dataclass
class Relation:
    type: str
    subject: str
    object: str
    confidence: float = 1.0
    attributes: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "type": self.type,
            "subject": self.subject,
            "object": self.object,
            "confidence": self.confidence,
            "attributes": self.attributes,
        }


@dataclass
class IRMeta:
    observation_id: str
    timestamp_ms: int
    source: str
    session_id: Optional[str] = None
    step_index: Optional[int] = None
    notes: List[str] = field(default_factory=list)
    schema_version: str = SCHEMA_VERSION

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "observation_id": self.observation_id,
            "timestamp_ms": self.timestamp_ms,
            "source": self.source,
            "session_id": self.session_id,
            "step_index": self.step_index,
            "notes": self.notes,
        }


@dataclass
class EnvironmentIR:
    meta: IRMeta
    entities: List[IREntity] = field(default_factory=list)
    relations: List[Relation] = field(default_factory=list)
    provenance: List[Provenance] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "meta": self.meta.to_dict(),
            "entities": [e.to_dict() for e in self.entities],
            "relations": [r.to_dict() for r in self.relations],
            "provenance": [p.to_dict() for p in self.provenance],
        }


class ObservationSource(Protocol):
    def iter_observations(self) -> Iterable[Mapping[str, Any]]:
        ...


class IRValidator(Protocol):
    def validate(self, ir: EnvironmentIR) -> None:
        ...


class JsonSchemaValidator:
    """Lightweight validator hook; full Draft 2020-12 validation belongs in CI."""

    def __init__(self, schema_path: Path = DEFAULT_SCHEMA_PATH) -> None:
        self.schema_path = schema_path
        self.schema = json.loads(schema_path.read_text(encoding="utf-8")) if schema_path.exists() else {}

    def validate(self, ir: EnvironmentIR) -> None:
        payload = ir.to_dict()
        for key in self.schema.get("required", []):
            if key not in payload:
                raise ValueError(f"missing required top-level key: {key}")
        if payload["meta"].get("schema_version") != SCHEMA_VERSION:
            raise ValueError("unexpected schema_version")


class EnvIRLifter:
    """Rich Env-IR lifter scaffold (unimplemented)."""

    def __init__(self, validator: Optional[IRValidator] = None) -> None:
        self.validator = validator or JsonSchemaValidator()

    def lift(
        self,
        observation: Mapping[str, Any],
        *,
        observation_id: str,
        timestamp_ms: int,
        source: str = "state.snapshot",
        session_id: Optional[str] = None,
        step_index: Optional[int] = None,
    ) -> EnvironmentIR:
        raise NotImplementedError("Year 1: implement lifting from observe.flatten-compatible snapshots to env_ir.v0")
