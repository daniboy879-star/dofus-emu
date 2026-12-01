#!/usr/bin/env python3
"""Assemble recon/sessions/<session_id>/ from a finished browser-replay capture.

The rig records wire/<instance>/ and nothing else; the bundle contract wants a
directory with meta.json, frames.jsonl, decisions.jsonl, map_complementary/ and
fights/. This is the one step that turns a capture into a bundle, so the parts a
human must supply (build stamps, pilot maps, the decision log) are explicit
inputs rather than guessed defaults.

end_reason is derived from the recorded close, never declared: a bundle that
says client_close while the close record says otherwise fails preflight, and this
tool refuses to write that state in the first place.

Usage:
    python3 tools/finalize_session.py \\
        --instance default \\
        --session-id s1-2026-12-01 \\
        --build 1.0.0 --client-build-version 1.0.0 \\
        --manifest recon/session.template.json \\
        --decisions corpus/measured/transitions.jsonl \\
        --maps client/www/.../maps --fights capture/state/fights

Exit 0 only if the assembled bundle passes tools/check_session_bundle.py.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import check_session_bundle  # noqa: E402
import export_wire  # noqa: E402


def resolve_build(args: argparse.Namespace) -> tuple[str, str, dict[str, Any]]:
    """Build stamps: the flags win, else the version.json run.py wrote at capture start.

    Stamping a bundle with a build that did not produce the frames is worse than
    refusing, so there is no "unknown" fallback here.
    """
    version: dict[str, Any] = {}
    vpath = ROOT / "capture" / "version.json"
    try:
        version = json.loads(vpath.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        version = {}
    build = args.build or version.get("buildVersion")
    client_build = args.client_build_version or version.get("appVersion")
    if not build or not client_build:
        raise SystemExit("FAIL: --build and --client-build-version are required "
                         f"(capture/version.json is missing or incomplete: {vpath})")
    return build, client_build, version


def load_rows(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def infer_end_reason(rows: list[dict[str, Any]]) -> tuple[str | None, str]:
    """end_reason from the close records the exporter wrote.

    A reconnect keeps the last (terminal) close. `closed_by_client` is the hook's
    own classification: close() while OPEN is the client, anything else is the
    server or the transport. No close record means no honest value.
    """
    closes = [r for r in rows if r.get("kind") == "connection_boundary" and r.get("event") == "close"]
    if not closes:
        return None, "no close record in the export (capture ended without a clean socket close)"
    last = closes[-1]
    by_client = last.get("closed_by_client")
    if by_client is True:
        return "client_close", "last close was initiated by the client"
    if by_client is False:
        return "server_close", "last close was not initiated by the client"
    return None, "close record does not say who closed the socket (client_close hook not installed?)"


def copy_if_dir(src: Path | None, dst: Path) -> int:
    if src is None or not src.exists():
        return 0
    dst.mkdir(parents=True, exist_ok=True)
    n = 0
    for p in sorted(src.rglob("*")):
        if not p.is_file():
            continue
        target = dst / p.relative_to(src)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, target)
        n += 1
    return n


def finalize(args: argparse.Namespace) -> tuple[Path, list[str]]:
    build, client_build, version = resolve_build(args)
    session_dir = args.session_dir
    session_dir.mkdir(parents=True, exist_ok=True)

    result = export_wire.export(args.instance, session_dir / "frames.jsonl",
                               wire_root=args.wire_root)
    export_wire.update_meta(session_dir / "meta.json", result)
    export_wire.write_local(session_dir / "session.local.json", result)

    rows = load_rows(session_dir / "frames.jsonl")
    end_reason, why = infer_end_reason(rows)

    meta = json.loads((session_dir / "meta.json").read_text(encoding="utf-8"))
    meta.update({
        "session_id": args.session_id,
        "instance": args.instance,
        "build": build,
        "clientBuildVersion": client_build,
        "client_version_id": version.get("version_id"),
        "client_bundle_sha256": version.get("bundle_sha256"),
        "connect_mode": "browser_replay",
        "end_reason": end_reason,
        "end_reason_basis": why,
    })
    if args.picker_seed is not None:
        meta["picker_seed"] = args.picker_seed
    if args.pilot_map:
        meta["pilot_maps"] = sorted({int(m) for m in args.pilot_map})

    if args.manifest and args.manifest.exists():
        frozen = json.loads(args.manifest.read_text(encoding="utf-8"))
        # The frozen manifest wins for the two fields the gate reads, unless this
        # invocation supplied them explicitly (then they are checked for equality).
        for key in ("pilot_maps", "picker_seed"):
            if key in meta and frozen.get(key) not in (None, [], "") and meta[key] != frozen[key]:
                raise SystemExit(
                    f"FAIL: {key} mismatch: frozen manifest says {frozen[key]!r}, "
                    f"this run says {meta[key]!r}. A capture cannot change its own gate inputs.")
            if meta.get(key) in (None, [], "") and frozen.get(key) not in (None, [], ""):
                meta[key] = frozen[key]
    meta.setdefault("pilot_maps", [])
    meta.setdefault("picker_seed", None)

    (session_dir / "meta.json").write_text(
        json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    decisions_out = session_dir / "decisions.jsonl"
    if args.decisions:
        if not args.decisions.exists():
            raise SystemExit(f"FAIL: decisions file missing: {args.decisions}")
        shutil.copy2(args.decisions, decisions_out)
    elif not decisions_out.exists():
        decisions_out.write_text("", encoding="utf-8")

    maps = copy_if_dir(args.maps, session_dir / "map_complementary")
    fights = copy_if_dir(args.fights, session_dir / "fights")

    errors = check_session_bundle.check_bundle(session_dir)
    if errors:
        return session_dir, errors
    summary = {
        "session_dir": str(session_dir),
        "frames": result["frames"],
        "connections": len(result["connections"]),
        "connection_boundaries": result["boundaries"],
        "skipped_unreadable": result["skipped_unreadable"],
        "end_reason": end_reason,
        "end_reason_basis": why,
        "pilot_maps": meta.get("pilot_maps"),
        "picker_seed": meta.get("picker_seed"),
        "maps": maps,
        "fights": fights,
    }
    print(json.dumps(summary, indent=2))
    if not meta.get("pilot_maps"):
        print("WARN: pilot_maps is empty; the Gate 3 per-map farm check cannot run", file=sys.stderr)
    if meta.get("picker_seed") is None:
        print("WARN: picker_seed is null; quest-advance selection is not reproducible", file=sys.stderr)
    return session_dir, []


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--instance", required=True, help="wire/<instance> to export")
    ap.add_argument("--session-id", required=True)
    ap.add_argument("--sessions-root", type=Path, default=ROOT / "recon" / "sessions")
    ap.add_argument("--build", default=None,
                    help="client buildVersion (default: capture/version.json)")
    ap.add_argument("--client-build-version", default=None,
                    help="client appVersion (default: capture/version.json)")
    ap.add_argument("--manifest", type=Path, default=None,
                    help="frozen session manifest (pilot_maps/picker_seed) to merge and enforce")
    ap.add_argument("--pilot-map", action="append", type=int, default=[],
                    help="pilot map id (repeatable); must agree with the frozen manifest")
    ap.add_argument("--picker-seed", type=int, default=None)
    ap.add_argument("--decisions", type=Path, default=None, help="decision log to install verbatim")
    ap.add_argument("--maps", type=Path, default=None, help="dir of MapComplementaryInformationsDataMessage JSON")
    ap.add_argument("--fights", type=Path, default=None, help="dir of fight logs")
    ap.add_argument("--wire-root", type=Path, default=None, help="override wire/ root (tests)")
    args = ap.parse_args()
    args.session_dir = args.sessions_root / args.session_id

    session_dir, errors = finalize(args)
    if errors:
        for e in errors:
            print(f"FAIL: {e}", file=sys.stderr)
        print(f"FAIL: bundle at {session_dir} did not pass preflight; captured data is kept", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
