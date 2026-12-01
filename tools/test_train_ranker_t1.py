#!/usr/bin/env python3
"""The measured lane must refuse to train on an unpopulated t-1 feature.

`last_failure_class` is only meaningful when it comes from the previous decision.
A measured corpus where it is constant means the capture never recorded t-1 state;
training would then report a constant as a feature. This checks the guard fires on
that corpus and does not fire on a corpus with real values.

Run: python3 tools/test_train_ranker_t1.py   (pytest-compatible)
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _row(i: int, lfc: str) -> dict:
    return {
        "id": f"r{i}",
        "provenance": "measured",
        "build": "test-build",
        "decision_id": f"d{i}",
        "state": {"map_id": 1, "cell": 100 + i},
        "candidate": {"tool": "nav.goto", "args": {"map_id": 1, "cell_id": 100 + i}},
        "pre_vector": {"in_world": True, "can_move": True},
        "is_legal": True,
        "executed": True,
        "verifier_verdict": "moved" if i % 2 else "no_change",
        "failure_class": "none",
        "relational_features": {
            "last_failure_class": lfc,
            "steps_since_world_change": i,
            "legal_alternatives": 2,
        },
    }


def _corpus(tmp: Path, lfc_values: list[str]) -> Path:
    d = tmp / "corpus" / "measured"
    d.mkdir(parents=True)
    rows = [_row(i, lfc_values[i % len(lfc_values)]) for i in range(8)]
    (d / "train.jsonl").write_text("\n".join(json.dumps(r) for r in rows[:6]) + "\n", encoding="utf-8")
    (d / "val.jsonl").write_text("\n".join(json.dumps(r) for r in rows[6:]) + "\n", encoding="utf-8")
    return tmp


def _run(tmp: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(ROOT / "tools" / "train_ranker.py"), "--lane", "measured"],
        cwd=tmp, capture_output=True, text=True, timeout=300,
        env={**__import__("os").environ, "PYTHONPATH": str(ROOT / "dofus-network")},
    )


def run() -> list[str]:
    failures: list[str] = []
    with tempfile.TemporaryDirectory(prefix="train-t1-") as td:
        tmp = _corpus(Path(td) / "constant", ["none"])
        p = _run(tmp)
        blob = (p.stdout or "") + (p.stderr or "")
        if p.returncode == 0:
            failures.append("constant last_failure_class corpus was trained on")
        if "t-1 state" not in blob:
            failures.append(f"guard did not explain itself: {blob[-500:]}")

    with tempfile.TemporaryDirectory(prefix="train-t1-") as td:
        tmp = _corpus(Path(td) / "varied", ["none", "objective_validated", "objective_rejected"])
        p = _run(tmp)
        blob = (p.stdout or "") + (p.stderr or "")
        if "t-1 state" in blob:
            failures.append("guard fired on a corpus with real last_failure_class values")
    return failures


def test_train_ranker_t1() -> None:
    failures = run()
    assert failures == [], "\n".join(failures)


def main() -> int:
    failures = run()
    print(f"train_ranker_t1: {len(failures)} failure(s)")
    for f in failures:
        print(f"FAIL: {f}")
    if failures:
        return 1
    print("PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
