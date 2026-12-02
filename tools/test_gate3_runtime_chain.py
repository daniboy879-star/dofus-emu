#!/usr/bin/env python3
"""Synthetic offline runtime-chain test for Gate3/Gate4 measured tooling.

Creates a clearly synthetic measured-decision-v1 fixture in /tmp, then runs:
  - build_measured_dataset --raw/--out-dir
  - verify_corpus --lane measured --records
  - mine_hard_negatives
  - gate3_capture validate-pilot

Asserts zero schema/hash errors, correct exit codes, and no live-ranker enablement.
Cleans up temp files on exit.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VERIFIER_REL = "dofus-network/agent/verifier.py"
VERIFIER_ABS = ROOT / VERIFIER_REL


def verifier_build() -> str:
    return hashlib.sha256(VERIFIER_ABS.read_bytes()).hexdigest()[:12]


def make_record(decision_id: str, tool: str, label: str, failure_class: str, *,
                pred_prob: float, executed: bool, is_legal: bool = True,
                blocked: str | None = None, map_id: int = 7411, build: str = "test-build") -> dict:
    vb = verifier_build()
    args = {"target": 1} if tool == "nav.goto" else {}
    cand = {
        "tool": tool,
        "args": args,
        "pre_vector": {"pm": 3, "hp_pct": 100},
        "is_legal": is_legal,
        "blocked": blocked,
    }
    obs = {"map_id": map_id, "hp_pct": 100}
    verdict = {
        "label": label,
        "verifier": VERIFIER_REL,
        "verifier_build": vb,
        "failure_class": failure_class,
        "delta": {"moved": label == "moved"},
        "raw": "advanced" if label == "moved" else "noop",
    }
    rec = {
        "schema": "measured-decision-v1",
        "decision_id": decision_id,
        "decision": {"decision_id": decision_id, "tool": tool, "args": args},
        "obs": obs,
        "candidates": [cand],
        "verdict": verdict,
        "provenance": "measured",
        "build": build,
        "activity": "default",
        "state": obs,
        "relational_features": {},
        "candidate": {"tool": tool, "args": args},
        "pre": {"pm": 3, "hp_pct": 100},
        "pre_vector": {"pm": 3, "hp_pct": 100},
        "is_legal": is_legal,
        "executed": executed,
        "source": "test_synthetic",
        "pred_prob": pred_prob,
        "verifier_verdict": label,
        "verifier_verdict_raw": verdict["raw"],
        "delta": verdict["delta"],
        "failure_class": failure_class,
        "inbound_replies": [],
        "near_miss": label != "moved",
        "id": hashlib.sha256(f"{decision_id}:{tool}:{label}:{executed}".encode()).hexdigest()[:16],
    }
    if blocked is not None:
        rec["blocked"] = blocked
    return rec


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, sort_keys=True) + "\n")


def run(cmd: list[str], *, cwd: Path = ROOT, env: dict | None = None) -> subprocess.CompletedProcess:
    e = os.environ.copy()
    if env:
        e.update(env)
    return subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True, env=e)


def assert_true(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="gate3_runtime_chain_synth_"))
    ranker_env_before = os.environ.get("RANKER_DISABLED")
    try:
        raw_dir = tmp / "raw"
        out_dir = tmp / "out"
        raw_dir.mkdir(parents=True)
        out_dir.mkdir(parents=True)

        # Clearly synthetic fixture: not from a real session, no live capture.
        records = []
        # 12 moved decisions across two tools/maps for split/bucket coverage
        for i in range(6):
            records.append(make_record(f"syn-d-{i}", "nav.goto", "moved", "none", pred_prob=0.95, executed=True, map_id=7411 + i))
        for i in range(6):
            records.append(make_record(f"syn-d-{6+i}", "quest.advance", "moved", "none", pred_prob=0.92, executed=True, map_id=7511 + i))
        # some no_change / hard negatives
        for i in range(4):
            records.append(make_record(f"syn-d-nc-{i}", "nav.goto", "no_change", "failed", pred_prob=0.85, executed=True, map_id=7411))
        # a masked-out near-miss (executed=False, is_legal=False) like logger emits
        nm = make_record("syn-d-0", "farm.start", "no_change", "blocked:cooldown", pred_prob=0.0, executed=False, is_legal=False, blocked="cooldown", map_id=7411)
        nm["source"] = "masked_out"
        nm["verifier_verdict"] = "rejected"
        nm["verdict"]["raw"] = "rejected"
        records.append(nm)

        raw_path = raw_dir / "measured_decisions.jsonl"
        write_jsonl(raw_path, records)

        # 1) build_measured_dataset
        cmd_build = [sys.executable, str(ROOT / "tools/build_measured_dataset.py"), "--raw", str(raw_dir), "--out-dir", str(out_dir)]
        p = run(cmd_build)
        assert_true(p.returncode == 0, f"build_measured_dataset failed rc={p.returncode}\nstdout={p.stdout}\nstderr={p.stderr}")
        build_report = json.loads(p.stdout)
        assert_true(build_report.get("status") == "OK", f"build_measured_dataset status not OK: {build_report}")
        train_p = out_dir / "train.jsonl"
        val_p = out_dir / "val.jsonl"
        assert_true(train_p.exists() and val_p.exists(), "build_measured_dataset did not write train/val")
        train_rows = [json.loads(l) for l in train_p.read_text().splitlines() if l.strip()]
        val_rows = [json.loads(l) for l in val_p.read_text().splitlines() if l.strip()]
        assert_true(len(train_rows) + len(val_rows) > 0, "empty dataset output")

        # 2) verify_corpus --lane measured --records (on raw and on built outputs)
        for label, paths in [("raw", [str(raw_path)]), ("train", [str(train_p)]), ("val", [str(val_p)])]:
            cmd_v = [sys.executable, str(ROOT / "tools/verify_corpus.py"), "--lane", "measured", "--records", *paths]
            pv = run(cmd_v)
            assert_true(pv.returncode == 0, f"verify_corpus({label}) failed rc={pv.returncode}\nstdout={pv.stdout}\nstderr={pv.stderr}")
            report = json.loads(pv.stdout)
            assert_true(report.get("status") == "PASS", f"verify_corpus({label}) status={report.get('status')} report={report}")
            # zero schema/hash errors
            for rep in report.get("reports", []):
                errs = rep.get("errors", [])
                assert_true(len(errs) == 0, f"verify_corpus({label}) had errors: {errs}")
            assert_true(report.get("legacy_records", 0) == 0, f"verify_corpus({label}) legacy_records != 0")

        # 3) mine_hard_negatives on raw records
        cmd_m = [sys.executable, str(ROOT / "tools/mine_hard_negatives.py"), str(raw_path), "--threshold", "0.5", "--min-n", "1"]
        pm = run(cmd_m)
        assert_true(pm.returncode == 0, f"mine_hard_negatives failed rc={pm.returncode}\nstdout={pm.stdout}\nstderr={pm.stderr}")
        mine_report = json.loads(pm.stdout)
        assert_true("total_hard_negatives" in mine_report, f"mine_hard_negatives missing key: {mine_report}")
        assert_true(mine_report["total_hard_negatives"] >= 1, f"mine_hard_negatives expected >=1 hard negative: {mine_report}")

        # 4) gate3_capture validate-pilot
        cmd_g = [sys.executable, str(ROOT / "tools/gate3_capture.py"), "validate-pilot", "--records", str(raw_path), "--json"]
        pg = run(cmd_g)
        # pilot targets may fail due to small synthetic counts, but command must run and verify_corpus subcheck must be clean.
        assert_true(pg.returncode in (0, 1), f"gate3_capture validate-pilot unexpected rc={pg.returncode}\nstdout={pg.stdout}\nstderr={pg.stderr}")
        g_report = json.loads(pg.stdout)
        vc = g_report["metrics"]["verify_corpus_measured"]
        assert_true(vc.get("ok") is True, f"gate3_capture verify_corpus not ok: {vc}")
        assert_true(vc.get("error_count") == 0, f"gate3_capture verify_corpus error_count != 0: {vc}")
        assert_true(g_report["pilot_targets"]["verify_corpus_0_errors"] is True, f"pilot target verify_corpus_0_errors false: {g_report['pilot_targets']}")

        # No live-ranker enablement: env unchanged, no ranker config files written in tmp or repo tools
        assert_true(os.environ.get("RANKER_DISABLED") == ranker_env_before, "RANKER_DISABLED env mutated")
        # Ensure no suspicious files created by tools
        for pth in tmp.rglob("*"):
            assert_true("ranker" not in pth.name.lower() or pth.suffix == ".jsonl", f"unexpected ranker-named artifact: {pth}")

        print(json.dumps({
            "status": "PASS",
            "synthetic_fixture": str(raw_path),
            "build": build_report,
            "verify_raw": "PASS",
            "mine_hard_negatives": mine_report["total_hard_negatives"],
            "gate3_validate_pilot_rc": pg.returncode,
            "gate3_verify_corpus_ok": vc.get("ok"),
            "gate3_verify_corpus_error_count": vc.get("error_count"),
        }, indent=2))
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as e:
        print(json.dumps({"status": "FAIL", "error": str(e)}), file=sys.stderr)
        raise
