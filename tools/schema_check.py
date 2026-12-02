#!/usr/bin/env python3
"""Validate JSON records against schemas/*.schema.json.

The shape rules live in JSON Schema once instead of being re-derived in
check_session_bundle / verify_corpus / ingest_session. This module is the single
loader + validator; semantic invariants that JSON Schema cannot express
(ordering, contiguity, cross-file agreement, secret absence) stay in code.

    python3 tools/schema_check.py frames-v1 <record.json>
    python3 tools/schema_check.py session-meta <meta.json>
"""
from __future__ import annotations

import json
import sys
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCHEMA_DIR = ROOT / "schemas"

SCHEMAS = {
    "frames-v1": "frames-v1.schema.json",
    "session-meta": "session-meta.schema.json",
    "decision": "decision.schema.json",
}


@lru_cache(maxsize=None)
def _schema(name: str) -> dict:
    try:
        key = SCHEMAS[name]
    except KeyError:
        raise KeyError(f"unknown schema {name!r}; known: {sorted(SCHEMAS)}") from None
    return json.loads((SCHEMA_DIR / key).read_text(encoding="utf-8"))


def available() -> list[str]:
    return sorted(SCHEMAS)


def validate(obj, name: str) -> list[str]:
    """Return human-readable error strings; empty means valid. Never raises on bad input."""
    try:
        import jsonschema

        schema = _schema(name)
    except Exception as e:  # noqa: BLE001 - report, don't crash the caller
        return [f"schema {name}: {e}"]
    validator = jsonschema.Draft202012Validator(schema)
    out: list[str] = []
    for err in sorted(validator.iter_errors(obj), key=lambda e: list(e.absolute_path)):
        loc = "/".join(str(p) for p in err.absolute_path) or "<root>"
        out.append(f"{loc}: {err.message}")
    return out


def validate_or_raise(obj, name: str) -> None:
    errs = validate(obj, name)
    if errs:
        raise ValueError(f"schema {name} violation(s):\n" + "\n".join(errs))


def main() -> int:
    if len(sys.argv) != 3 or sys.argv[1] in ("-h", "--help"):
        print(__doc__.strip())
        print("schemas:", ", ".join(available()))
        return 2
    name, path = sys.argv[1], sys.argv[2]
    try:
        obj = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        print(f"FAIL: cannot read {path}: {e}", file=sys.stderr)
        return 1
    errs = validate(obj, name)
    for e in errs:
        print(f"FAIL: {e}")
    if errs:
        return 1
    print(f"OK: {path} satisfies {name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
