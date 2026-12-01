#!/usr/bin/env python3
"""Tests for tools/finalize_session.py (capture -> bundle in one step).

- a completed capture assembles a bundle that passes check_session_bundle;
- end_reason is derived from the hook's close record, not declared;
- a capture with no close record cannot claim client_close;
- a frozen manifest cannot be contradicted by this run's flags.

Run: python3 tools/test_finalize_session.py   (pytest-compatible)
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import finalize_session  # noqa: E402
from test_export_wire import _build_wire  # noqa: E402


def _args(tmp: Path, **over) -> argparse.Namespace:
    args = argparse.Namespace(
        instance="browser",
        session_id="s1-test",
        sessions_root=tmp / "recon" / "sessions",
        build="1.0.0",
        client_build_version="1.0.0",
        manifest=None,
        pilot_map=[],
        picker_seed=None,
        decisions=None,
        maps=None,
        fights=None,
        wire_root=tmp / "wire",
    )
    for k, v in over.items():
        setattr(args, k, v)
    args.session_dir = args.sessions_root / args.session_id
    return args


def _run(tmp: Path) -> list[str]:
    failures: list[str] = []
    _build_wire(tmp / "wire", "browser", truncate_last=False)

    with contextlib.redirect_stdout(io.StringIO()):
        session_dir, errors = finalize_session.finalize(_args(tmp))
    failures.extend(f"finalize: {e}" for e in errors)
    if errors:
        return failures

    meta = json.loads((session_dir / "meta.json").read_text(encoding="utf-8"))
    if meta.get("end_reason") != "client_close":
        failures.append(f"end_reason not derived from the close record: {meta.get('end_reason')!r}")
    if meta.get("connect_mode") != "browser_replay":
        failures.append(f"connect_mode: {meta.get('connect_mode')!r}")
    if not meta.get("t0_wall") or meta.get("clock_source") != "page_wallclock":
        failures.append(f"clock stamping: {meta.get('clock_source')!r} {meta.get('t0_wall')!r}")
    if meta.get("pilot_maps") != [] or meta.get("picker_seed") is not None:
        failures.append(f"unset gate inputs got invented: {meta.get('pilot_maps')} {meta.get('picker_seed')}")
    for name in ("frames.jsonl", "decisions.jsonl", "session.local.json"):
        if not (session_dir / name).exists():
            failures.append(f"missing {name}")

    # no close record -> no honest end_reason
    tmp2 = tmp / "noclose"
    _build_wire(tmp2 / "wire", "browser", truncate_last=False)
    idx = tmp2 / "wire" / "browser" / "index.jsonl"
    rows = [json.loads(line) for line in idx.read_text(encoding="utf-8").splitlines() if line.strip()]
    kept = [r for r in rows if not (r.get("message") or {}).get("type") == "socket_close"]
    idx.write_text("\n".join(json.dumps(r) for r in kept) + "\n", encoding="utf-8")
    with contextlib.redirect_stdout(io.StringIO()) as buf:
        _, errs2 = finalize_session.finalize(_args(tmp2, session_id="s2-test"))
    if not errs2:
        failures.append("a capture with no close record still passed preflight")
    m2 = json.loads((tmp2 / "recon" / "sessions" / "s2-test" / "meta.json").read_text(encoding="utf-8"))
    if m2.get("end_reason") is not None:
        failures.append(f"end_reason was invented without a close record: {m2.get('end_reason')!r}")

    # build stamps fall back to capture/version.json, never to "unknown"
    with contextlib.redirect_stdout(io.StringIO()):
        sdv, errsv = finalize_session.finalize(
            _args(tmp, session_id="s5-test", build=None, client_build_version=None))
    failures.extend(f"s5: {e}" for e in errsv)
    if not errsv:
        mv = json.loads((sdv / "meta.json").read_text(encoding="utf-8"))
        version = json.loads((ROOT / "capture" / "version.json").read_text(encoding="utf-8"))
        if mv.get("build") != version.get("buildVersion"):
            failures.append(f"build not resolved from version.json: {mv.get('build')!r}")
        if mv.get("clientBuildVersion") != version.get("appVersion"):
            failures.append(f"clientBuildVersion not resolved: {mv.get('clientBuildVersion')!r}")
        if not mv.get("client_version_id"):
            failures.append("client_version_id not recorded")

    # frozen manifest disagreement is refused, not reconciled
    man = tmp / "manifest.json"
    man.write_text(json.dumps({"pilot_maps": [147062786], "picker_seed": 7}), encoding="utf-8")
    try:
        finalize_session.finalize(_args(tmp, session_id="s3-test", manifest=man, picker_seed=8))
    except SystemExit as e:
        if "picker_seed mismatch" not in str(e):
            failures.append(f"wrong failure for a manifest conflict: {e}")
    else:
        failures.append("a run contradicting the frozen picker_seed was accepted")

    # agreeing manifest is merged into meta
    with contextlib.redirect_stdout(io.StringIO()):
        sd4, errs4 = finalize_session.finalize(
            _args(tmp, session_id="s4-test", manifest=man, pilot_map=[147062786]))
    failures.extend(f"s4: {e}" for e in errs4)
    if not errs4:
        m4 = json.loads((sd4 / "meta.json").read_text(encoding="utf-8"))
        if m4.get("pilot_maps") != [147062786] or m4.get("picker_seed") != 7:
            failures.append(f"manifest not merged: {m4.get('pilot_maps')} {m4.get('picker_seed')}")
    return failures


def run() -> list[str]:
    with tempfile.TemporaryDirectory(prefix="finalize-session-") as td:
        return _run(Path(td))


def test_finalize_session() -> None:
    failures = run()
    assert failures == [], "\n".join(failures)


def main() -> int:
    failures = run()
    print(f"finalize_session: {len(failures)} failure(s)")
    for f in failures:
        print(f"FAIL: {f}")
    if failures:
        return 1
    print("PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
