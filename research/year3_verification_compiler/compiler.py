"""Year 3 verification compiler skeleton.

Compiles human-readable/spec-derived checks into executable guard objects.
Grounded in:
- obs_spec.md (per-tool gating predicates)
- dofus-network/agent/schema.py (tool validation/classes)
- dofus-network/agent/gate.py (shadow veto pattern)
- dofus-network/agent/verifier.py (post-hoc verdicts/drift)
- Year 2 residual records (promoted latent-state guards)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence
import json


class CheckPhase(str, Enum):
    PRE = "pre"
    POST = "post"
    INVARIANT = "invariant"


class Severity(str, Enum):
    INFO = "info"
    WARN = "warn"
    BLOCK = "block"
    ABORT = "abort"


class Fallback(str, Enum):
    ABSTAIN = "abstain"
    REPLAN = "replan"
    PROBE = "probe"
    ASK_HUMAN = "ask_human"
    SAFE_STOP = "safe_stop"


PredicateFn = Callable[[Mapping[str, Any]], bool]


@dataclass
class CheckSpec:
    id: str
    phase: CheckPhase
    target: str  # tool name, glob, or "global"
    predicate_expr: str  # DSL or Python expression placeholder; compiled by compiler
    severity: Severity
    fallback: Fallback
    evidence: List[str] = field(default_factory=list)
    description: str = ""
    enabled: bool = True

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "phase": self.phase.value,
            "target": self.target,
            "predicate_expr": self.predicate_expr,
            "severity": self.severity.value,
            "fallback": self.fallback.value,
            "evidence": self.evidence,
            "description": self.description,
            "enabled": self.enabled,
        }


@dataclass
class CompiledCheck:
    spec: CheckSpec
    predicate: PredicateFn

    def evaluate(self, context: Mapping[str, Any]) -> "CheckResult":
        ok = bool(self.predicate(context))
        return CheckResult(
            check_id=self.spec.id,
            phase=self.spec.phase,
            ok=ok,
            severity=self.spec.severity,
            fallback=self.spec.fallback,
            evidence=self.spec.evidence,
            details={"target": self.spec.target},
        )


@dataclass
class CheckResult:
    check_id: str
    phase: CheckPhase
    ok: bool
    severity: Severity
    fallback: Fallback
    evidence: List[str] = field(default_factory=list)
    details: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "check_id": self.check_id,
            "phase": self.phase.value,
            "ok": self.ok,
            "severity": self.severity.value,
            "fallback": self.fallback.value,
            "evidence": self.evidence,
            "details": self.details,
        }


class VerificationCompiler:
    """Compiles CheckSpec into executable checks.

    The production compiler should use a safe predicate DSL (no eval on untrusted
    input). This scaffold only defines the interface and deterministic behavior.
    """

    def compile(self, spec: CheckSpec) -> CompiledCheck:
        if not spec.enabled:
            return CompiledCheck(spec=spec, predicate=lambda _ctx: True)
        raise NotImplementedError("Year 3: compile predicate_expr into safe executable predicate")

    def compile_many(self, specs: Sequence[CheckSpec]) -> List[CompiledCheck]:
        return [self.compile(spec) for spec in specs]

    def evaluate_all(self, checks: Sequence[CompiledCheck], context: Mapping[str, Any]) -> List[CheckResult]:
        return [check.evaluate(context) for check in checks]


class DecisionPolicy:
    """Maps check results to an execution decision."""

    def decide(self, results: Sequence[CheckResult]) -> Dict[str, Any]:
        blocks = [r for r in results if (not r.ok and r.severity in {Severity.BLOCK, Severity.ABORT})]
        if blocks:
            worst = Severity.ABORT if any(r.severity == Severity.ABORT for r in blocks) else Severity.BLOCK
            return {
                "allow": False,
                "severity": worst.value,
                "fallback": blocks[0].fallback.value,
                "failed_checks": [r.check_id for r in blocks],
            }
        return {"allow": True, "severity": "ok", "fallback": None, "failed_checks": []}


def _demo() -> int:
    spec = CheckSpec(
        id="pre.global.always_allow_demo",
        phase=CheckPhase.PRE,
        target="global",
        predicate_expr="true",
        severity=Severity.BLOCK,
        fallback=Fallback.SAFE_STOP,
        evidence=["research/year3_verification_compiler/README.md"],
        description="Demo spec; compiler not implemented",
    )
    print(json.dumps(spec.to_dict(), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(_demo())
