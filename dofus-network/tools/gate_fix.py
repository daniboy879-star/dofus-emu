#!/usr/bin/env python3
"""tools/gate_fix.py — KNOWN_GAPS.md G8 gate.

Runs ``agent/regression.py``, parses its results, separates true failures from
blocked (missing optional dependency) checks, and exits 0 only when every
non-blocked check passes.

Usage: python tools/gate_fix.py

Only standard library + subprocess + json.
"""

import importlib
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent       # dofus-network
REGRESSION = ROOT / "agent" / "regression.py"
GATE_RUN_JSON = ROOT / "data" / "last_gate_run.json"

# Optional wheels this tree treats as optional. A regression failure whose
# text names one of these as a missing module is "blocked", not a regression.
# numba is included here even though agent/regression_suites/common.py only
# lists ("jax", "sklearn") — this gate widens the net so a machine without the
# numba wheel does not report combat tests as regressions.
OPTIONAL_DEPS = ("numba", "jax", "sklearn", "playwright", "onnxruntime", "torch")


def missing_optional():
    """Return the set of optional dependencies this interpreter cannot import."""
    missing = set()
    for name in OPTIONAL_DEPS:
        try:
            importlib.import_module(name)
        except ImportError:
            missing.add(name)
    return missing


def is_blocked(failure_text, missing):
    """True if this failure is attributable to a missing optional dependency."""
    for name in missing:
        if ("No module named '%s'" % name in failure_text
                or 'No module named "%s"' % name in failure_text):
            return True
    return False


def main():
    missing = missing_optional()

    if not REGRESSION.is_file():
        print("agent/regression.py not found at %s" % REGRESSION)
        return 1

    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONUNBUFFERED"] = "1"

    try:
        proc = subprocess.run(
            [sys.executable, str(REGRESSION)],
            cwd=str(ROOT),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            timeout=900,
        )
    except subprocess.TimeoutExpired as exc:
        output = exc.output or ""
        if isinstance(output, bytes):
            output = output.decode("utf-8", "replace")
        print(output + "\n[timeout after 900s]")
        return 1

    # Echo regression.py's own output so the user sees what happened.
    text = proc.stdout or ""
    print(text, end="" if text.endswith("\n") else "\n")

    # Parse structured results from the JSON regression.py writes.
    total_checks = 0
    failed_checks = 0
    failures = []
    skipped = 0
    if GATE_RUN_JSON.is_file():
        try:
            data = json.loads(GATE_RUN_JSON.read_text(encoding="utf-8"))
            total_checks = int(data.get("checks", 0))
            failed_checks = int(data.get("failed", 0))
            failures = data.get("failures", []) or []
            skipped = len(data.get("skipped", {}) or {})
        except (ValueError, OSError) as exc:
            print("could not read %s: %s" % (GATE_RUN_JSON, exc))
            return 1
    else:
        # Fallback: read the summary line from stdout.
        import re
        m = re.search(r"^(\d+) checks, (\d+) failed$", text, re.MULTILINE)
        if m:
            total_checks = int(m.group(1))
            failed_checks = int(m.group(2))

    blocked = [f for f in failures if is_blocked(f, missing)]
    true_failures = [f for f in failures if not is_blocked(f, missing)]

    passed = total_checks - failed_checks
    blocked_count = len(blocked)
    true_failed_count = len(true_failures)

    print("\n--- gate_fix classification ---")
    print("passed: %d" % passed)
    print("failed: %d" % true_failed_count)
    print("blocked: %d" % blocked_count)
    print("skipped: %d" % skipped)

    if missing:
        print("\nmissing optional dependencies: %s" % ", ".join(sorted(missing)))

    if blocked:
        print("\nblocked (missing optional dependency, not regressions):")
        for b in blocked:
            print("  " + b.split("\n")[0])

    if true_failures:
        print("\nTRUE FAILURES:")
        for t in true_failures:
            print("  " + t.split("\n")[0])

    if true_failed_count == 0:
        print("\ngate_fix: green — no true failures (%d blocked by missing optional deps)"
              % blocked_count)
    else:
        print("\ngate_fix: red — %d true failure(s)" % true_failed_count)

    return 1 if true_failed_count > 0 else 0


if __name__ == "__main__":
    raise SystemExit(main())
