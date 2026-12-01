#!/usr/bin/env python3
"""Good/bad fixtures for tools/check_session_bundle.py (item 2: the five P0 validators).

Each validator gets a passing bundle and at least one bundle with exactly the
defect it exists to catch:

    seq per connection         a gap in c2
    frame_range/connection     a range that cites the other connection's seqs
    redaction count            two connections, zero markers
    end_reason corroboration   client_close with closed_by_client=false
    connect_mode evidence      connect_mode declared, no flows.mitm
    secret leak                the full ticket pasted into meta.json

Plus the acceptance shape: a reconnect (two connections) with the correct
occurrence count passes.

Run: python3 tools/test_check_session_bundle.py   (pytest-compatible)
"""
from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import check_session_bundle as csb  # noqa: E402
import export_flows  # noqa: E402
from test_export_flows import HOST, TICKET, _build_flows  # noqa: E402

FRAMES_HEADER = {
    "build": "1.0.0-test",
    "clientBuildVersion": "test-build",
    "end_reason": "client_close",
    "connect_mode": "wss_direct",
    "ticket_redacted": "REDACTED",
}


def _frames(*, two_connections: bool = True) -> list[dict]:
    rows = [{
        "kind": "session_header",
        "schema": "frames-v1",
        "t0_epoch": 1700000000.0,
        "t0_wall": "2023-11-14T22:13:20Z",
        "clock_source": "mitmproxy_wallclock",
        "exporter": "tools/export_flows.py",
        "exporter_build": "test",
        "connections": [
            {"connection_id": "c1", "host": HOST, "path": "/primus",
             "query_keys": ["language", "ticket"], "url_redacted": f"wss://{HOST}/primus?ticket=<ticket:SECRET:32>",
             "frame_count": 3,
             "opened_t_recv": 0.0, "closed_t_recv": 0.3},
        ] + ([
            {"connection_id": "c2", "host": HOST, "path": "/primus",
             "query_keys": ["ticket"], "url_redacted": f"wss://{HOST}/primus?ticket=<ticket:SECRET:33>",
             "frame_count": 2, "opened_t_recv": 100.0, "closed_t_recv": 100.2},
        ] if two_connections else []),
    }]
    rows += [
        {"kind": "connection_boundary", "connection_id": "c1", "event": "open", "t_recv": 0.0,
         "host": HOST, "path": "/primus", "query_keys": ["language", "ticket"]},
        {"seq": 0, "connection_id": "c1", "dir": "in", "t_recv": 0.0,
         "raw": json.dumps({"_messageType": "MapComplementaryInformationsDataMessage", "mapId": 1}),
         "type": "MapComplementaryInformationsDataMessage"},
        {"seq": 1, "connection_id": "c1", "dir": "out", "t_recv": 0.1,
         "raw": json.dumps({"call": "sendMessage", "data": {"type": "QuestAdvanceRequest"}}),
         "type": "QuestAdvanceRequest"},
        {"seq": 2, "connection_id": "c1", "dir": "in", "t_recv": 0.2, "raw": "{}", "type": "_raw"},
        {"kind": "connection_boundary", "connection_id": "c1", "event": "close", "t_recv": 0.3,
         "close_code": 1000, "closed_by_client": True},
    ]
    if two_connections:
        rows += [
            {"kind": "connection_boundary", "connection_id": "c2", "event": "open", "t_recv": 100.0,
             "host": HOST, "path": "/primus", "query_keys": ["ticket"]},
            {"seq": 0, "connection_id": "c2", "dir": "in", "t_recv": 100.0,
             "raw": json.dumps({"_messageType": "CharactersListMessage"}), "type": "CharactersListMessage"},
            {"seq": 1, "connection_id": "c2", "dir": "out", "t_recv": 100.1,
             "raw": json.dumps({"call": "sendMessage", "data": {"type": "AuthGetCharacterListRequest"}}),
             "type": "AuthGetCharacterListRequest"},
            {"kind": "connection_boundary", "connection_id": "c2", "event": "close", "t_recv": 100.2,
             "close_code": 1000, "closed_by_client": True},
        ]
    return rows


def _decisions(two_connections: bool = True) -> list[dict]:
    rows = [{"decision_id": "d1", "tool": "nav.goto", "connection_id": "c1", "frame_range": [0, 1]}]
    if two_connections:
        rows.append({"decision_id": "d2", "tool": "quest.advance", "connection_id": "c2",
                     "frame_range": [0, 1]})
    return rows


def make_bundle(d: Path, *, rows: list[dict] | None = None, decisions: list[dict] | None = None,
                meta_patch: dict | None = None, flows: bool = True,
                two_connections: bool = True) -> Path:
    d.mkdir(parents=True, exist_ok=True)
    if flows:
        if not _build_flows(d / "flows.mitm"):
            raise RuntimeError("SKIP: mitmproxy not importable")
    frames = rows if rows is not None else _frames(two_connections=two_connections)
    (d / "frames.jsonl").write_text(
        "\n".join(json.dumps(r) for r in frames) + "\n", encoding="utf-8")
    dec = decisions if decisions is not None else _decisions(two_connections=two_connections)
    (d / "decisions.jsonl").write_text(
        "\n".join(json.dumps(r) for r in dec) + "\n", encoding="utf-8")
    header = next((r for r in frames if r.get("kind") == "session_header"), None)
    conns = (header or {}).get("connections") or [
        {"connection_id": cid} for cid in sorted({r.get("connection_id") for r in frames
                                                 if "kind" not in r})]
    meta = dict(FRAMES_HEADER)
    meta["frames_export"] = {
        "exporter": "tools/export_flows.py",
        "exporter_build": "test",
        "frames": sum(1 for r in frames if "kind" not in r),
        "connections": [{k: c[k] for k in ("connection_id", "host", "path", "query_keys",
                                           "url_redacted", "frame_count") if k in c}
                        for c in conns],
    }
    meta.update(meta_patch or {})
    (d / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    (d / "session.local.json").write_text(json.dumps({
        "t0_wall": "2023-11-14T22:13:20Z",
        "connections": [
            {"connection_id": c["connection_id"], "url": f"wss://{HOST}/primus?ticket={TICKET}"}
            for c in conns
        ],
    }, indent=2), encoding="utf-8")
    return d


def errors_for(d: Path) -> list[str]:
    with contextlib.redirect_stdout(io.StringIO()):
        return csb.check_bundle(d)


def _case(name: str, fn) -> list[str]:
    with tempfile.TemporaryDirectory(prefix=f"bundle-{name}-") as td:
        return fn(Path(td))


def run() -> list[str]:
    failures: list[str] = []

    def expect_no_errors(errors: list[str]) -> list[str]:
        return [f"{e}" for e in errors]

    # 1. good reconnect bundle passes
    def good(td: Path):
        errs = errors_for(make_bundle(td))
        return [f"good bundle: {e}" for e in errs]

    # 2. seq gap in c2
    def seq_gap(td: Path):
        rows = _frames()
        for r in rows:
            if r.get("connection_id") == "c2" and r.get("seq") == 1:
                r["seq"] = 2
        errs = errors_for(make_bundle(td, rows=rows))
        if not any("seq is not contiguous" in e for e in errs):
            return [f"seq gap not caught: {errs}"]
        return []

    # 3. frame_range cites the other connection's seqs
    def wrong_connection_range(td: Path):
        dec = _decisions()
        dec[0]["frame_range"] = [0, 5]  # c1 only has 0..2
        errs = errors_for(make_bundle(td, decisions=dec))
        if not any("not present in connection" in e for e in errs):
            return [f"cross-connection frame_range not caught: {errs}"]
        return []

    # 4. multi-connection decision without a connection_id
    def unscoped_decision(td: Path):
        dec = _decisions()
        dec[1].pop("connection_id")
        errs = errors_for(make_bundle(td, decisions=dec))
        if not any("without connection_id" in e for e in errs):
            return [f"unscoped frame_range not caught: {errs}"]
        return []

    # 5. overlapping windows within one connection
    def overlapping(td: Path):
        dec = _decisions()
        dec.append({"decision_id": "d3", "tool": "nav.goto", "connection_id": "c1",
                    "frame_range": [1, 2]})
        errs = errors_for(make_bundle(td, decisions=dec))
        if not any("overlapping windows" in e for e in errs):
            return [f"overlap not caught: {errs}"]
        return []

    # 6. two connections, no redaction markers
    def no_redaction(td: Path):
        rows = _frames()
        for c in rows[0]["connections"]:
            c.pop("url_redacted", None)
        errs = errors_for(make_bundle(td, rows=rows))
        if not any("redaction marker" in e for e in errs):
            return [f"missing redaction not caught: {errs}"]
        return []

    # 7. full ticket pasted into meta.json
    def secret_leak(td: Path):
        errs = errors_for(make_bundle(td, meta_patch={"ticket": TICKET}))
        if not any("full ticket" in e for e in errs):
            return [f"secret leak not caught: {errs}"]
        return []

    # 8. end_reason=client_close but the close record says the server closed
    def wrong_end_reason(td: Path):
        rows = _frames()
        for r in rows:
            if r.get("kind") == "connection_boundary" and r.get("event") == "close":
                r["closed_by_client"] = False
        errs = errors_for(make_bundle(td, rows=rows))
        if not any("end_reason=client_close" in e for e in errs):
            return [f"end_reason corroboration not caught: {errs}"]
        return []

    # 9. client_close with no close record at all
    def missing_close(td: Path):
        rows = [r for r in _frames() if not (r.get("kind") == "connection_boundary"
                                             and r.get("event") == "close")]
        errs = errors_for(make_bundle(td, rows=rows))
        if not any("no close connection_boundary" in e for e in errs):
            return [f"missing close record not caught: {errs}"]
        return []

    # 10. connect_mode declared with no flow archive
    def no_flows(td: Path):
        errs = errors_for(make_bundle(td, flows=False))
        if not any("flows.mitm is missing" in e for e in errs):
            return [f"connect_mode evidence not caught: {errs}"]
        return []

    cases = [("good", good), ("seq_gap", seq_gap), ("wrong_connection_range", wrong_connection_range),
             ("unscoped_decision", unscoped_decision), ("overlap", overlapping),
             ("no_redaction", no_redaction), ("secret_leak", secret_leak),
             ("wrong_end_reason", wrong_end_reason), ("missing_close", missing_close),
             ("no_flows", no_flows)]
    for name, fn in cases:
        try:
            failures.extend(_case(name, fn))
        except RuntimeError as e:
            if "SKIP" in str(e):
                return [str(e)]
            raise

    # CLI exit codes: the acceptance is "exits nonzero on each bad one".
    with tempfile.TemporaryDirectory(prefix="bundle-cli-") as td:
        good_dir = make_bundle(Path(td) / "good")
        proc = subprocess.run([sys.executable, str(ROOT / "tools" / "check_session_bundle.py"),
                               str(good_dir)], capture_output=True, text=True)
        if proc.returncode != 0:
            failures.append(f"CLI rejected the good bundle: {proc.stdout} {proc.stderr}")

        bad_rows = _frames()
        for r in bad_rows:
            if r.get("connection_id") == "c2" and r.get("seq") == 1:
                r["seq"] = 3
        bad_dir = make_bundle(Path(td) / "bad", rows=bad_rows)
        proc = subprocess.run([sys.executable, str(ROOT / "tools" / "check_session_bundle.py"),
                               str(bad_dir)], capture_output=True, text=True)
        if proc.returncode == 0:
            failures.append("CLI exited 0 on a bundle with a per-connection seq gap")
    return failures


def test_check_session_bundle() -> None:
    failures = [f for f in run() if not f.startswith("SKIP")]
    assert failures == [], "\n".join(failures)


def main() -> int:
    failures = run()
    if len(failures) == 1 and failures[0].startswith("SKIP"):
        print(failures[0])
        return 0
    print(f"check_session_bundle: {len(failures)} failure(s)")
    for f in failures:
        print(f"FAIL: {f}")
    if failures:
        return 1
    print("PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
