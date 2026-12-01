#!/usr/bin/env python3
"""End-to-end: export -> bundle check -> ingest -> measured guard.

Proves the item-1/2 contracts hold together on a reconnecting session:
frames carry connection_id and boundaries, the bundle preflight passes, ingest
accepts the new frame stream, and the measured guard requires the farm outcome.

Run: python3 tools/test_capture_pipeline.py   (pytest-compatible)
"""
from __future__ import annotations

import contextlib
import io
import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import check_session_bundle as csb  # noqa: E402
import export_flows  # noqa: E402
import export_wire  # noqa: E402
import ingest_session  # noqa: E402
import verify_corpus  # noqa: E402
from test_export_flows import _build_flows  # noqa: E402


def _session(tmp: Path) -> Path:
    sid = tmp / "sess_test"
    sid.mkdir()
    if not _build_flows(sid / "flows.mitm"):
        raise RuntimeError("SKIP: mitmproxy not importable")
    result = export_flows.export(sid / "flows.mitm", sid / "frames.jsonl")
    export_flows.update_meta(sid / "meta.json", result)
    export_flows.write_local(sid / "session.local.json", result)
    meta = json.loads((sid / "meta.json").read_text(encoding="utf-8"))
    meta.update({
        "build": "1.0.0-test",
        "clientBuildVersion": "test-build",
        "end_reason": "client_close",
        "connect_mode": "wss_direct",
        "ticket_redacted": "REDACTED",
    })
    (sid / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    decisions = [
        {"decision_id": "d1", "tool": "nav.goto", "connection_id": "c1", "frame_range": [0, 1],
         "obs": {"map_id": 1}, "candidates": [{"tool": "nav.goto", "args": {}, "pre_vector": {"a": True}}],
         "verdict": {"label": "moved"}},
        {"decision_id": "d2", "tool": "quest.advance", "connection_id": "c2", "frame_range": [0, 1],
         "obs": {"map_id": 2}, "candidates": [{"tool": "quest.advance", "args": {}, "pre_vector": {"a": True}}],
         "verdict": {"label": "no_change", "failure_class": "none"}},
    ]
    (sid / "decisions.jsonl").write_text(
        "\n".join(json.dumps(d) for d in decisions) + "\n", encoding="utf-8")
    return sid


def _wire_session(tmp: Path) -> Path:
    """The other capture route: page hook -> wire/<instance> -> export_wire."""
    from test_export_wire import _build_wire

    sid = tmp / "sess_wire"
    sid.mkdir()
    wire_root = tmp / "wire"
    _build_wire(wire_root, "browser", truncate_last=False)
    result = export_wire.export("browser", sid / "frames.jsonl", wire_root=wire_root)
    export_wire.update_meta(sid / "meta.json", result)
    export_wire.write_local(sid / "session.local.json", result)
    meta = json.loads((sid / "meta.json").read_text(encoding="utf-8"))
    meta.update({
        "build": "1.0.0-test",
        "clientBuildVersion": "test-build",
        "end_reason": "client_close",
        "connect_mode": "browser_replay",
        "ticket_redacted": "REDACTED",
    })
    (sid / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    decisions = [
        {"decision_id": "w1", "tool": "nav.goto", "connection_id": "c1", "frame_range": [0, 0],
         "obs": {"map_id": 1}, "candidates": [{"tool": "nav.goto", "args": {}, "pre_vector": {"a": True}}],
         "verdict": {"label": "moved"}},
        {"decision_id": "w2", "tool": "quest.advance", "connection_id": "c2", "frame_range": [0, 1],
         "obs": {"map_id": 2}, "candidates": [{"tool": "quest.advance", "args": {}, "pre_vector": {"a": True}}],
         "verdict": {"label": "no_change", "failure_class": "none"}},
    ]
    (sid / "decisions.jsonl").write_text(
        "\n".join(json.dumps(d) for d in decisions) + "\n", encoding="utf-8")
    return sid


def _check_route(sid: Path, tmp: Path) -> list[str]:
    failures: list[str] = []
    if True:
        with contextlib.redirect_stdout(io.StringIO()):
            bundle_errors = csb.check_bundle(sid)
        failures.extend(f"bundle: {e}" for e in bundle_errors)
        if not (sid / "farm_control_check.json").exists():
            failures.append("bundle check did not record farm_control_check.json")

        measured = sid / "measured"
        try:
            manifest = ingest_session.ingest(sid, measured)
        except Exception as e:  # noqa: BLE001
            return failures + [f"ingest {sid.name}: {e}"]

        frames = ingest_session.load_jsonl(measured / "frames.jsonl")
        kinds = [f.get("kind") for f in frames]
        if "session_header" not in kinds or "connection_boundary" not in kinds:
            failures.append("ingest dropped the header/boundary records")
        if manifest.get("counts", {}).get("frames") != len(frames):
            failures.append("manifest frame count disagrees with frames.jsonl")

        with contextlib.redirect_stdout(io.StringIO()):
            rep = verify_corpus.verify_session_dir(measured)
        if not rep["ok"]:
            failures.append(f"measured guard rejected a good session: {rep['errors']}")

        # raw bundle refused as a dataset
        rep_raw = verify_corpus.verify_session_dir(sid)
        if rep_raw["ok"] or not any("raw session dir refused" in e for e in rep_raw["errors"]):
            failures.append(f"raw session dir was not refused: {rep_raw}")

        # missing farm outcome fails
        bad = tmp / f"measured_no_farm_{sid.name}"
        shutil.copytree(measured, bad)
        for f in bad.rglob("*"):
            if f.is_file():
                f.chmod(0o644)
            elif f.is_dir():
                f.chmod(0o755)
        (bad / "farm_control_check.json").unlink()
        man = json.loads((bad / "manifest.json").read_text(encoding="utf-8"))
        man.pop("farm_control", None)
        (bad / "manifest.json").write_text(json.dumps(man), encoding="utf-8")
        rep_bad = verify_corpus.verify_session_dir(bad)
        if rep_bad["ok"] or not any("farm_control_check.json missing" in e for e in rep_bad["errors"]):
            failures.append(f"missing farm outcome not caught: {rep_bad}")

        # CLI: measured passes, raw bundle is refused with a nonzero exit
        import subprocess
        cli = [sys.executable, str(ROOT / "tools" / "verify_corpus.py"), "--session-dir"]
        ok_proc = subprocess.run(cli + [str(measured)], capture_output=True, text=True)
        if ok_proc.returncode != 0:
            failures.append(f"verify_corpus rejected a measured session: {ok_proc.stdout[-600:]}")
        raw_proc = subprocess.run(cli + [str(sid)], capture_output=True, text=True)
        if raw_proc.returncode == 0:
            failures.append("verify_corpus accepted a raw capture bundle as a dataset")
    return failures


def run() -> list[str]:
    failures: list[str] = []
    with tempfile.TemporaryDirectory(prefix="capture-pipeline-") as td:
        tmp = Path(td)
        try:
            sessions = [_session(tmp), _wire_session(tmp)]
        except RuntimeError as e:
            return [str(e)]
        for sid in sessions:
            failures.extend(f"{sid.name}: {e}" for e in _check_route(sid, tmp))
    return failures


def test_capture_pipeline() -> None:
    failures = [f for f in run() if not f.startswith("SKIP")]
    assert failures == [], "\n".join(failures)


def main() -> int:
    failures = run()
    if len(failures) == 1 and failures[0].startswith("SKIP"):
        print(failures[0])
        return 0
    print(f"capture pipeline: {len(failures)} failure(s)")
    for f in failures:
        print(f"FAIL: {f}")
    if failures:
        return 1
    print("PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
