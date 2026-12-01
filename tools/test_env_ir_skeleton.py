#!/usr/bin/env python3
"""Smoke tests for research.year1_semantic_lifter skeletons.

Ensures skeleton modules exist, are py_compile-clean, and expose the minimal
EnvIR / SemanticLifter interfaces expected by downstream experiments.
"""
from __future__ import annotations

import py_compile
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import test_base  # noqa: E402

CATEGORY = test_base.CATEGORY_DATA
SUITE = "env-ir-skeleton"


def main() -> int:
    reporter = test_base.SuiteReporter(SUITE, Path(__file__), CATEGORY)

    skeleton_files = [
        ROOT / "research" / "__init__.py",
        ROOT / "research" / "year1_semantic_lifter" / "__init__.py",
        ROOT / "research" / "year1_semantic_lifter" / "env_ir.py",
        ROOT / "research" / "year1_semantic_lifter" / "lifter.py",
    ]

    for path in skeleton_files:
        reporter.check(f"exists:{path.relative_to(ROOT)}", path.exists(), str(path))
        if not path.exists():
            continue
        try:
            py_compile.compile(str(path), doraise=True)
            reporter.ok(f"py_compile:{path.relative_to(ROOT)}")
        except py_compile.PyCompileError as exc:
            reporter.fail(f"py_compile:{path.relative_to(ROOT)}", str(exc))

    try:
        from research.year1_semantic_lifter import (  # noqa: WPS433
            Action,
            Entity,
            EnvIR,
            LiftResult,
            Observation,
            SemanticLifter,
        )

        reporter.ok("import:research.year1_semantic_lifter")
    except Exception as exc:  # pragma: no cover - smoke test reports failure
        reporter.fail("import:research.year1_semantic_lifter", str(exc))
        return test_base.exit_with(reporter.result)

    # EnvIR skeleton assertions
    ir = EnvIR()
    reporter.check("env_ir:schema_version", ir.schema_version == "0.1-skeleton", ir.schema_version)
    reporter.check("env_ir:validate", ir.validate() is True)
    reporter.check("env_ir:default_observations", ir.observations == [])
    reporter.check("env_ir:default_actions", ir.actions == [])
    reporter.check("env_ir:default_entities", ir.entities == [])

    entity = Entity(id="e1", kind="npc", attributes={"name": "bob"})
    obs = Observation(entities=[entity], metadata={"map_id": 1})
    action = Action(name="talk", args={"target": "e1"})
    ir2 = EnvIR(observations=[obs], actions=[action], entities=[entity])
    reporter.check("env_ir:populated_validate", ir2.validate() is True)
    reporter.check("env_ir:entity_id", ir2.entities[0].id == "e1")
    reporter.check("env_ir:action_name", ir2.actions[0].name == "talk")

    # Lifter skeleton assertions
    lifter = SemanticLifter()
    reporter.check("lifter:name", lifter.name == "semantic_lifter_skeleton")
    reporter.check("lifter:supports_dict", lifter.supports({"k": "v"}) is True)
    reporter.check("lifter:supports_none", lifter.supports(None) is True)
    reporter.check("lifter:supports_str_false", lifter.supports("nope") is False)

    res = lifter.lift({"metadata": {"source": "test"}})
    reporter.check("lifter:lift_ok", res.ok is True)
    reporter.check("lifter:lift_type", isinstance(res.ir, EnvIR))
    reporter.check("lifter:lift_obs_count", len(res.ir.observations) == 1)
    reporter.check(
        "lifter:lift_metadata",
        res.ir.observations[0].metadata.get("source") == "test",
    )

    bad = lifter.lift("bad")
    reporter.check("lifter:bad_ok_false", bad.ok is False)
    reporter.check("lifter:bad_has_errors", len(bad.errors) >= 1)

    empty = lifter.lift(None)
    reporter.check("lifter:none_ok", empty.ok is True)
    reporter.check("lifter:none_diagnostic", empty.diagnostics.get("empty") is True)

    return test_base.exit_with(reporter.result)


if __name__ == "__main__":
    raise SystemExit(main())
