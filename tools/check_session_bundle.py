#!/usr/bin/env python3
"""Pre-flight checks for a live capture session bundle.

Contract: recon/sessions/<session_id>/ with meta.json, frames.jsonl,
decisions.jsonl, map_complementary/<map_id>.json, fights/<fight_id>.jsonl,
session.local.json (gitignored, holds full ticket).

frames.jsonl is a stream of records:
    session_header        t0_wall, clock_source, exporter build, connections
    connection_boundary   open/close per connection (the reconnect marker)
    frame                 seq (0..n-1 per connection_id), connection_id, dir,
                          t_recv, raw, type

Checks beyond the shape: per-connection seq contiguity and boundaries,
frame_range scoped to its own connection and non-overlapping, one redaction per
connection with no full-ticket leak, end_reason corroborated by a close record,
and connect_mode corroborated by the evidence that mode produces (the flow
archive for wss_direct, the hook's connection records for browser_replay).

Exits 0 on pass, 1 on any failure. Prints each failure.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import schema_check  # noqa: E402

KIND_HEADER = "session_header"
KIND_BOUNDARY = "connection_boundary"
REDACTION_RE = re.compile(r"<(?:ticket:[^>]{0,80}|redacted:[^>]{0,40}|access_token:redacted)>")
SECRET_QUERY_KEYS = {"ticket", "token", "access_token", "access-token", "key", "password", "secret"}
ALLOWED_END = {"client_close", "server_close", "ping_timeout", "error"}
# clock_source -> the capture mode that can produce it. A mitmproxy wallclock in a
# browser_replay bundle means the timestamps came from somewhere the rig does not
# control; refuse rather than silently mis-scope every frame_range.
CLOCK_SOURCES = {"mitmproxy_wallclock": "wss_direct", "page_wallclock": "browser_replay"}


def load_allowed_tools() -> set[str] | None:
    """Load tool names from agent.features.TOOLS; None if unavailable."""
    try:
        sys.path.insert(0, str(ROOT / "dofus-network"))
        from agent.features import TOOLS  # type: ignore
        return set(TOOLS)
    except Exception:
        return None


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    rows = []
    for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError as e:
            raise AssertionError(f"{path}:{i}: invalid json: {e}") from e
    return rows


def split_records(rows: list[dict[str, Any]]) -> tuple[dict[str, Any] | None, list[dict], list[dict]]:
    header = None
    boundaries = []
    frames = []
    for r in rows:
        kind = r.get("kind")
        if kind == KIND_HEADER:
            header = r
        elif kind == KIND_BOUNDARY:
            boundaries.append(r)
        else:
            frames.append(r)
    return header, boundaries, frames


def check_connections(
    header: dict | None, rows: list[dict], warnings: list[str]
) -> tuple[list[str], dict[str, list[dict]]]:
    """Per-connection seq, boundaries, and header/frame agreement."""
    errors: list[str] = []
    positions = {id(r): i for i, r in enumerate(rows)}
    boundaries = [r for r in rows if r.get("kind") == KIND_BOUNDARY]
    frames = [r for r in rows if r.get("kind") not in (KIND_HEADER, KIND_BOUNDARY)]
    by_conn: dict[str, list[dict]] = {}
    for i, f in enumerate(frames):
        cid = f.get("connection_id")
        if cid is None:
            if header is not None:
                errors.append(f"frames[{i}]: missing connection_id in a multi-connection export")
            cid = "c1"  # legacy single-connection export
        if not isinstance(cid, str) or not cid:
            errors.append(f"frames[{i}]: bad connection_id {cid!r}")
            continue
        by_conn.setdefault(cid, []).append(f)

    if header is None:
        if len(by_conn) > 1:
            errors.append("frames.jsonl: multiple connection_ids but no session_header")
        else:
            warnings.append("WARN: frames.jsonl has no session_header (legacy export); "
                            "t0_wall/clock_source unavailable")
    else:
        if not header.get("t0_wall"):
            errors.append("session_header: missing t0_wall")
        cs = header.get("clock_source")
        if cs not in CLOCK_SOURCES:
            errors.append(f"session_header: clock_source {cs!r} is not one of "
                          f"{sorted(CLOCK_SOURCES)}")
        else:
            mode = header.get("capture_mode")
            if mode is not None and CLOCK_SOURCES[cs] != mode:
                errors.append(f"session_header: clock_source {cs!r} cannot come from "
                              f"capture_mode {mode!r}")
        declared = {c.get("connection_id") for c in header.get("connections") or []}
        if not declared:
            errors.append("session_header: no connections declared")
        missing = sorted(set(by_conn) - declared)
        if missing:
            errors.append(f"session_header: connections {missing} have frames but are not declared")

    open_boundaries: dict[str, dict] = {}
    seen_close: dict[str, dict] = {}
    for b in boundaries:
        cid = b.get("connection_id")
        if cid not in by_conn and header is not None:
            errors.append(f"connection_boundary: unknown connection_id {cid!r}")
        if b.get("event") == "open":
            if cid in open_boundaries:
                errors.append(f"connection_boundary: duplicate open for {cid!r}")
            open_boundaries[cid] = b
        elif b.get("event") == "close":
            seen_close[cid] = b
        else:
            errors.append(f"connection_boundary: bad event {b.get('event')!r}")

    for cid, rows in by_conn.items():
        seqs = [r.get("seq") for r in rows]
        expected = list(range(len(rows)))
        if seqs != expected:
            errors.append(f"{cid}: seq is not contiguous 0..{len(rows) - 1}: got {seqs[:12]}...")
        if header is not None and cid not in open_boundaries:
            errors.append(f"{cid}: no open connection_boundary record")
    if header is not None:
        for cid, b in open_boundaries.items():
            if cid not in by_conn:
                errors.append(f"{cid}: boundary declares a connection with no frames")
                continue
            if positions[id(by_conn[cid][0])] < positions[id(b)]:
                errors.append(f"{cid}: first frame precedes its open boundary")
        for cid in by_conn:
            if cid not in open_boundaries:
                errors.append(f"{cid}: no open connection_boundary record")
    return errors, by_conn


def check_decisions(
    header: dict | None, by_conn: dict[str, list[dict]], dec: list[dict], end_reason: str | None
) -> list[str]:
    errors: list[str] = []
    conn_ids = list(by_conn)
    multi = len(conn_ids) > 1
    spans: dict[str, list[tuple[int, int, int]]] = {}
    allowed_tools = load_allowed_tools()

    for i, x in enumerate(dec):
        cid = x.get("connection_id")
        if cid is None:
            if multi:
                errors.append(f"decisions[{i}]: frame_range without connection_id in a "
                              f"multi-connection session ({len(conn_ids)} connections)")
            else:
                cid = conn_ids[0] if conn_ids else "c1"
        elif cid not in by_conn:
            errors.append(f"decisions[{i}]: connection_id {cid!r} has no frames")

        tool = x.get("tool")
        if allowed_tools is not None and tool and tool not in allowed_tools:
            errors.append(f"decisions[{i}]: unknown tool {tool!r} not in agent.features.TOOLS")

        frng = x.get("frame_range")
        if frng is None:
            if tool == "quest.advance" and x.get("socket_live") is not False:
                did = x.get("decision_id", f"row{i}")
                errors.append(f"unattributed quest.advance {did}")
            continue
        if (not isinstance(frng, list) or len(frng) != 2
                or not all(isinstance(n, int) for n in frng) or frng[0] > frng[1]):
            errors.append(f"decisions[{i}]: invalid frame_range {frng!r}")
            continue
        seqs = {r.get("seq") for r in by_conn.get(cid, [])}
        absent = [s for s in range(frng[0], frng[1] + 1) if s not in seqs]
        if absent:
            errors.append(f"decisions[{i}]: frame_range {frng} refers to seq(s) {absent[:8]} "
                          f"not present in connection {cid!r}")
        spans.setdefault(cid, []).append((frng[0], frng[1], i))

    for cid, conn_spans in spans.items():
        conn_spans.sort()
        for a, b in zip(conn_spans, conn_spans[1:]):
            if a[1] >= b[0]:
                errors.append(f"{cid}: overlapping windows {a[:2]} (row {a[2]}) and "
                              f"{b[:2]} (row {b[2]})")

    if end_reason and end_reason != "client_close":
        for cid, rows in by_conn.items():
            last = max((int(r.get("seq", 0)) for r in rows), default=0)
            for i, x in enumerate(dec):
                frng = x.get("frame_range")
                xcid = x.get("connection_id", cid if not multi else None)
                if (xcid == cid and isinstance(frng, list) and len(frng) == 2
                        and int(frng[1]) >= last):
                    errors.append(f"decisions[{i}]: partial capture (end_reason={end_reason}) "
                                  f"but frame_range reaches last seq {last} of {cid}")
    return errors


def _ticket_values(local: dict) -> list[str]:
    vals = []
    for c in local.get("connections") or []:
        url = c.get("url") or ""
        if "?" in url:
            from urllib.parse import parse_qsl
            for k, v in parse_qsl(url.split("?", 1)[1], keep_blank_values=True):
                if k.lower() in SECRET_QUERY_KEYS and len(v) > 6:
                    vals.append(v)
        for v in (c.get("request_headers") or {}).values():
            if isinstance(v, str) and len(v) > 20:
                vals.append(v)
    return vals


def check_redaction(d: Path, header: dict | None, connections: list[str],
                    meta: dict, files: dict[str, str]) -> list[str]:
    """At least one redaction per connection, and no full secret in the bundle."""
    errors: list[str] = []
    expected = len(header.get("connections") or []) if header else len(connections)
    expected = max(expected, 1)
    blob = "\n".join(files.values())
    occurrences = len(REDACTION_RE.findall(blob))
    declared = meta.get("frames_export") or {}
    declared_conns = declared.get("connections") or []
    if expected > 1 and len(declared_conns) < expected:
        errors.append(f"redaction: meta.frames_export declares {len(declared_conns)} "
                      f"connection(s), header says {expected}")
    if occurrences < expected:
        errors.append(f"redaction: {occurrences} redaction marker(s) in the bundle, "
                      f"expected >= {expected} (one per connection)")
    local_path = d / "session.local.json"
    if local_path.exists():
        try:
            local = json.loads(local_path.read_text(encoding="utf-8"))
        except Exception as e:
            errors.append(f"session.local.json: invalid json: {e}")
            return errors
        for secret in _ticket_values(local):
            if secret in blob:
                errors.append("redaction: a full ticket from session.local.json appears in "
                              "the bundle (must be redacted everywhere outside local)")
                break
    ticket = meta.get("ticket_redacted")
    if isinstance(ticket, str) and len(ticket) > 20:
        errors.append("meta.json: ticket_redacted looks unredacted (too long)")
    return errors


def check_end_reason(meta: dict, boundaries: list[dict], warnings: list[str]) -> list[str]:
    """end_reason must be corroborated by the recorded close, not just declared."""
    errors: list[str] = []
    end_reason = meta.get("end_reason")
    closes = [b for b in boundaries if b.get("event") == "close"]
    if not closes:
        if end_reason in ("client_close", "server_close"):
            errors.append(f"end_reason={end_reason} but no close connection_boundary record")
        return errors
    last = closes[-1]
    by_client = last.get("closed_by_client")
    if end_reason == "client_close" and by_client is not True:
        errors.append(f"end_reason=client_close but the close record says "
                      f"closed_by_client={by_client!r}")
    if end_reason == "server_close" and by_client is not False:
        errors.append(f"end_reason=server_close but the close record says "
                      f"closed_by_client={by_client!r}")
    if end_reason in ("ping_timeout", "error"):
        warnings.append(f"WARN: end_reason={end_reason} but the session recorded a clean "
                        f"close (closed_by_client={by_client!r})")
    return errors


def check_connect_mode(d: Path, meta: dict, header: dict | None, warnings: list[str]) -> list[str]:
    """connect_mode must be backed by the evidence that mode produces."""
    errors: list[str] = []
    mode = meta.get("connect_mode") or (header or {}).get("capture_mode")
    flows = d / "flows.mitm"
    if mode == "browser_replay":
        # Evidence is the page-hook header itself: a declared connection with a
        # host/path. There is no mitm flow file on this route, and requiring one
        # rejected every real page-hook capture.
        if header is None:
            warnings.append("WARN: connect_mode=browser_replay but frames.jsonl has no header")
            return errors
        if header.get("capture_mode") not in (None, "browser_replay"):
            errors.append(f"connect_mode=browser_replay but header capture_mode is "
                          f"{header.get('capture_mode')!r}")
        conns = header.get("connections") or []
        if not conns:
            errors.append("connect_mode=browser_replay but the header declares no connections")
        elif not any(c.get("host") and c.get("path") for c in conns):
            errors.append("connect_mode=browser_replay but no connection records host/path "
                          "(the hook never saw the WebSocket URL)")
        if flows.exists():
            errors.extend(_cross_check_flows(flows, header, warnings))
        return errors
    if mode and not flows.exists():
        errors.append(f"connect_mode={mode} but flows.mitm is missing (no evidence)")
        return errors
    if not flows.exists():
        return errors
    return _cross_check_flows(flows, header, warnings)


def _cross_check_flows(flows: Path, header: dict | None,
                      warnings: list[str]) -> list[str]:
    """Cross-check header connections against an archived mitm flow file."""
    out: list[str] = []
    try:
        sys.path.insert(0, str(ROOT / "tools"))
        import export_flows  # type: ignore

        found = export_flows.ws_flows(flows)
    except SystemExit as e:
        return [f"connect_mode evidence: {e}"]
    except Exception as e:  # pragma: no cover - environment error
        warnings.append(f"WARN: could not read flows.mitm for connect_mode evidence: {e}")
        return out
    if not found:
        return ["flows.mitm contains no WebSocket flows (connect_mode unverifiable)"]
    if header is None:
        warnings.append("WARN: flows.mitm present but frames.jsonl has no header to cross-check")
        return out
    from urllib.parse import urlsplit
    flow_urls = [(urlsplit(f.request.pretty_url).hostname, urlsplit(f.request.pretty_url).path)
                 for f in found]
    declared = [(c.get("host"), c.get("path")) for c in header.get("connections") or []]
    if declared != flow_urls[:len(declared)]:
        out.append(f"connect_mode evidence: header connections {declared} do not match "
                   f"flows.mitm WebSocket endpoints {flow_urls[:len(declared)]}")
    return out


def check_bundle(d: Path) -> list[str]:
    errors: list[str] = []
    warnings: list[str] = []
    required = ["meta.json", "frames.jsonl", "decisions.jsonl"]
    for name in required:
        if not (d / name).exists():
            errors.append(f"missing required file: {name}")
    if errors:
        return errors

    try:
        m = json.loads((d / "meta.json").read_text(encoding="utf-8"))
    except Exception as e:
        return [f"meta.json: invalid json: {e}"]

    for k in ("build", "clientBuildVersion"):
        if not m.get(k):
            errors.append(f"meta.json: missing build stamp: {k}")
    errors.extend(f"meta.json schema: {e}" for e in schema_check.validate(m, "session-meta"))
    end_reason = m.get("end_reason")
    if not end_reason:
        errors.append("meta.json: no end_reason")
    elif end_reason not in ALLOWED_END:
        errors.append(f"meta.json: end_reason {end_reason!r} not in {sorted(ALLOWED_END)}")
    if m.get("connect_mode") not in (None, "browser_replay", "wss_direct"):
        errors.append(f"meta.json: connect_mode {m.get('connect_mode')!r} invalid "
                      "(expected browser_replay|wss_direct)")

    try:
        raw_rows = load_jsonl(d / "frames.jsonl")
    except AssertionError as e:
        errors.append(str(e))
        raw_rows = []
    header, boundaries, fr = split_records(raw_rows)
    # Shape is one JSON Schema (schemas/frames-v1.schema.json); the semantic
    # invariants below (contiguity, ordering, boundary corroboration) stay in code.
    if header is not None:
        errors.extend(f"session_header schema: {e}" for e in schema_check.validate(header, "frames-v1"))
    errors.extend(f"connection_boundary schema: {e}"
                  for b in boundaries for e in schema_check.validate(b, "frames-v1"))
    if not fr:
        errors.append("frames.jsonl: no frame records")
    else:
        for i, f in enumerate(fr):
            for k in ("seq", "dir", "t_recv", "raw", "type"):
                if k not in f:
                    errors.append(f"frames.jsonl[{i}]: missing {k}")
            if f.get("dir") not in ("in", "out"):
                errors.append(f"frames.jsonl[{i}]: dir {f.get('dir')!r} not in {{in,out}}")
            errors.extend(f"frames.jsonl[{i}] schema: {e}"
                          for e in schema_check.validate(f, "frames-v1"))
        if not any(str(f.get("type", "")).find("MapComplementaryInformationsDataMessage") >= 0
                   for f in fr):
            errors.append("frames.jsonl: no MapComplementaryInformationsDataMessage")

    conn_errors, by_conn = check_connections(header, raw_rows, warnings)
    errors.extend(conn_errors)

    try:
        dec = load_jsonl(d / "decisions.jsonl")
    except AssertionError as e:
        errors.append(str(e))
        dec = []

    errors.extend(check_decisions(header, by_conn, dec, end_reason))
    errors.extend(check_end_reason(m, boundaries, warnings))

    files_blob = {"meta.json": (d / "meta.json").read_text(encoding="utf-8")}
    for name in ("frames.jsonl", "decisions.jsonl"):
        try:
            files_blob[name] = (d / name).read_text(encoding="utf-8")
        except Exception:
            pass
    for sub in ("fights", "map_complementary"):
        p = d / sub
        if p.exists():
            for f in p.glob("*"):
                if f.is_file():
                    try:
                        files_blob[str(f.relative_to(d))] = f.read_text(encoding="utf-8")
                    except Exception:
                        pass
    errors.extend(check_redaction(d, header, list(by_conn), m, files_blob))
    errors.extend(check_connect_mode(d, m, header, warnings))

    # Farm control: WARN if no known candidate (map_id,cell_id) appears in complementary messages.
    candidates_path = ROOT / "recon" / "farm_control_candidates.json"
    if candidates_path.exists():
        try:
            cand_doc = json.loads(candidates_path.read_text(encoding="utf-8"))
            cand_pairs = {}
            for c in cand_doc.get("candidates", []):
                mid = c.get("map_id")
                for cid in c.get("sample_cell_ids", []):
                    cand_pairs[(str(mid), int(cid))] = c
            hit_candidate = None
            seen_pair = False
            if cand_pairs:
                for f in fr:
                    if "MapComplementaryInformationsDataMessage" not in str(f.get("type", "")):
                        continue
                    raw = f.get("raw", "")
                    try:
                        obj = json.loads(raw) if isinstance(raw, str) else raw
                    except Exception:
                        obj = None
                    if isinstance(obj, dict):
                        mid = obj.get("mapId") or obj.get("map_id") or (obj.get("data") or {}).get("mapId")
                        cells = obj.get("cells") or obj.get("interactives") or []
                        if mid is not None:
                            for cell in cells if isinstance(cells, list) else []:
                                if not isinstance(cell, dict):
                                    continue
                                cid = cell.get("cellId") or cell.get("id")
                                if cid is not None and (str(mid), int(cid)) in cand_pairs:
                                    seen_pair = True
                                    hit_candidate = {
                                        "map_id": mid, "cell_id": int(cid),
                                        "candidate": cand_pairs[(str(mid), int(cid))],
                                        "connection_id": f.get("connection_id"),
                                        "frame_seq": f.get("seq"),
                                    }
                                    break
                    if seen_pair:
                        break
            outcome = {
                "checked": True,
                "hit": seen_pair,
                "hit_candidate": hit_candidate,
                "candidates_file": str(candidates_path),
                "note": "miss is a result; record explicitly" if not seen_pair else "hit",
            }
            try:
                (d / "farm_control_check.json").write_text(
                    json.dumps(outcome, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            except Exception as e:
                warnings.append(f"WARN: could not write farm_control_check.json: {e}")
            if not seen_pair:
                warnings.append(
                    "WARN: no recon/farm_control_candidates.json (map_id,cell_id) seen in "
                    "MapComplementaryInformationsDataMessage frames "
                    "(miss is a result; recorded in farm_control_check.json)")
        except Exception as e:
            warnings.append(f"WARN: could not evaluate farm control candidates: {e}")

    map_dir = d / "map_complementary"
    if map_dir.exists():
        for p in map_dir.glob("*.json"):
            try:
                json.loads(p.read_text(encoding="utf-8"))
            except Exception as e:
                errors.append(f"{p.name}: invalid json: {e}")
    fights_dir = d / "fights"
    if fights_dir.exists():
        for p in fights_dir.glob("*.jsonl"):
            try:
                load_jsonl(p)
            except AssertionError as e:
                errors.append(str(e))

    local = d / "session.local.json"
    if local.exists():
        try:
            json.loads(local.read_text(encoding="utf-8"))
        except Exception as e:
            errors.append(f"session.local.json: invalid json: {e}")

    for w in warnings:
        print(w)
    return errors


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("session_dir", type=Path, help="recon/sessions/<session_id>")
    args = ap.parse_args()
    d = args.session_dir
    if not d.exists():
        print(f"FAIL: {d} does not exist", file=sys.stderr)
        return 1
    if not d.is_dir():
        print(f"FAIL: {d} is not a directory", file=sys.stderr)
        return 1
    rows_source = load_jsonl(d / "frames.jsonl")
    errors = check_bundle(d)
    if errors:
        for e in errors:
            print(f"FAIL: {e}")
        print(f"FAIL: {len(errors)} error(s)")
        return 1
    header, boundaries, fr = split_records(rows_source)
    dec = load_jsonl(d / "decisions.jsonl")
    fights = list((d / "fights").glob("*.jsonl")) if (d / "fights").exists() else []
    maps = list((d / "map_complementary").glob("*.json")) if (d / "map_complementary").exists() else []
    conns = sorted({f.get("connection_id", "c1") for f in fr})
    print(f"OK: {d.name} frames={len(fr)} frames_records={len(rows_source)} "
          f"connections={len(conns)} decisions={len(dec)} fights={len(fights)} maps={len(maps)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
