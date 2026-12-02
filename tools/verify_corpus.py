#!/usr/bin/env python3
"""Phase 2e — Corpus provenance, id collision, bucket coverage, and split verifier."""
from __future__ import annotations

from collections import Counter, defaultdict
import hashlib
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HARVEST = ROOT / "harvest" / "transitions.jsonl"
MEASURED_DIR = ROOT / "corpus" / "measured"
MEASURED_TRANSITIONS = MEASURED_DIR / "transitions.jsonl"
MEASURED_TRAIN = MEASURED_DIR / "train.jsonl"
MEASURED_VAL = MEASURED_DIR / "val.jsonl"
TRAIN = ROOT / "corpus" / "generated" / "train.jsonl"
VAL = ROOT / "corpus" / "generated" / "val.jsonl"
CAPABILITIES = ROOT / "data" / "capabilities.json"
SCHEMA = ROOT / "agent" / "schema.py"

VOLATILE_KEYS = {"ts", "timestamp", "session", "session_id", "wall_time", "t_recv", "t_dispatch"}


def canonical_record(record: dict) -> dict:
    """Exclude volatile fields; normalize floats; keep label-bearing subset."""
    def norm(v):
        if isinstance(v, float):
            return round(v, 6)
        if isinstance(v, dict):
            return {k: norm(val) for k, val in v.items() if k not in VOLATILE_KEYS}
        if isinstance(v, list):
            return [norm(x) for x in v]
        return v
    return norm(record)


def content_id(record: dict) -> str:
    canon = canonical_record(record)
    payload = json.dumps(canon, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:16]


def load_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def load_allowed_tools() -> set[str] | None:
    if CAPABILITIES.exists():
        try:
            obj = json.loads(CAPABILITIES.read_text())
            if isinstance(obj, dict) and "tools" in obj:
                tools = obj["tools"]
                if isinstance(tools, dict):
                    return set(tools.keys())
                if isinstance(tools, list):
                    return {t.get("name") or t.get("tool") for t in tools if isinstance(t, dict)}
            if isinstance(obj, list):
                return {t.get("name") or t.get("tool") for t in obj if isinstance(t, dict)}
        except Exception:
            return None
    return None


def verify_lane(records: list[dict], lane: str, allowed_tools: set[str] | None,
                allow_legacy: bool = False) -> dict:
    errors = []
    warnings = []
    legacy_records = 0
    ids = {}
    map_tool = set()
    verdict_enum = {"world_changed", "no_change", "rejected", "timeout", "moved",
                    # emitted by dofus-network/tools/build_mission_corpora.py
                    "executed_world_change", "executed_no_change"}
    pair_labels = Counter()
    provenance_counts = Counter()
    a_wins = 0
    a_total = 0

    for r in records:
        prov = r.get("provenance", lane)
        provenance_counts[prov] += 1
        if r.get("provenance") is not None and prov != lane:
            errors.append(f"lane {lane}: record {r.get('id') or r.get('decision',{}).get('decision_id')} has provenance={prov}")

        rid = r.get("id") or (r.get("decision") or {}).get("decision_id") or content_id(r)
        if rid in ids and ids[rid] != canonical_record(r):
            errors.append(f"ID collision on {rid}")
        ids[rid] = canonical_record(r)

        # measured-decision-v1 shape
        if r.get("schema") == "measured-decision-v1" or isinstance(r.get("verdict"), dict):
            verdict_obj = r.get("verdict") if isinstance(r.get("verdict"), dict) else {}
            label = verdict_obj.get("label", r.get("label"))
            if label not in {"moved", "no_change"}:
                errors.append(f"bad verdict label {label!r}: {rid}")
            vb = verdict_obj.get("verifier_build")
            if not vb:
                errors.append(f"missing verdict.verifier_build: {rid}")
            else:
                vpath = verdict_obj.get("verifier")
                if isinstance(vpath, str) and vpath:
                    vp = (ROOT / vpath)
                    if not vp.exists():
                        errors.append(f"verifier file missing at validate time: {vpath} ({rid})")
                    else:
                        actual = hashlib.sha256(vp.read_bytes()).hexdigest()[:12]
                        if str(vb) != actual:
                            errors.append(f"verdict.verifier_build mismatch for {rid}: {vb} != sha256({vpath})[:12]={actual}")
                else:
                    errors.append(f"missing verdict.verifier path: {rid}")
            if r.get("obs") is None:
                errors.append(f"obs non-null required: {rid}")
            candidates = r.get("candidates")
            if not isinstance(candidates, list):
                errors.append(f"candidates must be list: {rid}")
                candidates = []
            for ci, c in enumerate(candidates):
                if not isinstance(c, dict) or "pre_vector" not in c:
                    errors.append(f"candidate[{ci}] missing pre_vector: {rid}")
            tool = (r.get("decision") or {}).get("tool") or r.get("tool")
            map_id = ((r.get("obs") or {}).get("map_id")
                      or (r.get("state") or {}).get("map_id")
                      or r.get("map"))
            build = r.get("build") or (r.get("meta") or {}).get("build") or (r.get("meta") or {}).get("clientBuildVersion")
            if not build:
                errors.append(f"missing build: {rid}")
        else:
            legacy_records += 1
            if not allow_legacy:
                errors.append(
                    f"legacy (non measured-decision-v1) row rejected without --allow-legacy: {rid}")
            build = r.get("build")
            if not build:
                errors.append(f"missing build: {rid}")
            verdict = r.get("verifier_verdict", r.get("verdict"))
            if verdict not in verdict_enum:
                errors.append(f"bad verdict {verdict}: {rid}")
            pre = r.get("pre") or r.get("preconditions") or r.get("precondition_vector") or r.get("pre_vector")
            if pre is None:
                errors.append(f"missing precondition vector: {rid}")
            cand = r.get("candidate") or {}
            tool = cand.get("tool") or r.get("tool")
            map_id = (r.get("state") or {}).get("map_id") or r.get("map")

        if allowed_tools is not None and tool not in allowed_tools:
            errors.append(f"unregistered tool {tool}: {rid}")
        if map_id is not None and tool is not None:
            map_tool.add((map_id, tool))
        if "a_wins" in r:
            a_total += 1
            if r["a_wins"]:
                a_wins += 1
        if "label" in r:
            pair_labels[r["label"]] += 1
        vlabel = (r.get("verdict") or {}).get("label") if isinstance(r.get("verdict"), dict) else None
        if vlabel:
            pair_labels[vlabel] += 1

    a_wins_rate = (a_wins / a_total) if a_total else None
    if a_wins_rate is not None and a_wins_rate == 1.0:
        msg = f"a_wins == 100% on lane {lane} (n={a_total})"
        if lane == "measured":
            errors.append(msg + " - gate failure on measured lane")
        else:
            warnings.append(msg + " - warning on generated lane")

    if len(errors) > 50:
        errors = errors[:50] + [f"... {len(errors) - 50} more errors suppressed"]
    return {
        "lane": lane,
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
        "records": len(records),
        "distinct_map_tool_buckets": len(map_tool),
        "provenance_counts": dict(provenance_counts),
        "pair_labels": dict(pair_labels),
        "a_wins_rate": a_wins_rate,
        "legacy_records": legacy_records,
    }


def verify_session_dir(d: Path) -> dict:
    """Guards for an ingested measured session.

    Refuses a raw capture dir: a bundle is pre-label input, and validating it as a
    dataset silently accepts rows no scrub and no window check ever touched.
    Requires the farm-control outcome to exist (a run that found nothing and a run
    that never checked are not the same result), and the export evidence that makes
    the timestamps and connect_mode meaningful.
    """
    errors: list[str] = []
    warnings: list[str] = []
    manifest_path = d / "manifest.json"
    if not manifest_path.exists():
        hint = ""
        if (d / "frames.jsonl").exists():
            hint = " (this looks like a raw capture bundle; run tools/ingest_session.py first)"
        return {
            "lane": "session", "dir": str(d), "ok": False,
            "errors": [f"raw session dir refused: no manifest.json in {d}{hint}"],
            "warnings": [],
        }
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as e:
        return {"lane": "session", "dir": str(d), "ok": False,
                "errors": [f"manifest.json invalid: {e}"], "warnings": []}
    if manifest.get("schema") != "measured-session-ingest-v1":
        errors.append(f"manifest.schema {manifest.get('schema')!r} is not measured-session-ingest-v1")

    fc = manifest.get("farm_control")
    fc_file = d / "farm_control_check.json"
    if not fc and not fc_file.exists():
        errors.append("farm_control_check.json missing: the farm-control outcome was never recorded")
    else:
        try:
            doc = fc if isinstance(fc, dict) else json.loads(fc_file.read_text(encoding="utf-8"))
        except Exception as e:
            doc = None
            errors.append(f"farm_control_check.json invalid: {e}")
        if isinstance(doc, dict):
            if doc.get("checked") is not True:
                errors.append("farm_control_check.json: checked is not true")
            if "hit" not in doc:
                errors.append("farm_control_check.json: hit missing (hit/miss must be explicit)")
            else:
                warnings.append(f"farm_control hit={doc.get('hit')}")

    meta = manifest.get("meta") or {}
    if not meta.get("t0_wall"):
        errors.append("manifest.meta.t0_wall missing: frames were not exported with a clock origin")
    clock_modes = {"mitmproxy_wallclock": "wss_direct", "page_wallclock": "browser_replay"}
    cs = meta.get("clock_source")
    if cs not in clock_modes:
        errors.append(f"manifest.meta.clock_source {cs!r} is not one of {sorted(clock_modes)}")
    else:
        declared_mode = meta.get("connect_mode")
        if declared_mode is not None and clock_modes[cs] != declared_mode:
            errors.append(f"manifest.meta.clock_source {cs!r} cannot come from "
                          f"connect_mode {declared_mode!r}")
    if meta.get("connect_mode") and not (meta.get("frames_export") or {}).get("connections"):
        errors.append("connect_mode declared but manifest.meta.frames_export has no connection evidence")

    return {"lane": "session", "dir": str(d), "ok": not errors, "errors": errors, "warnings": warnings}


def verify_split(train: list[dict], val: list[dict]) -> dict:
    errors = []
    train_ids = {r.get("id") or content_id(r) for r in train}
    val_ids = {r.get("id") or content_id(r) for r in val}
    inter = train_ids & val_ids
    if inter:
        errors.append(f"train/val id collision: {len(inter)} ids")
    # no (map,tool) bucket straddling split
    def buckets(recs):
        b = defaultdict(set)
        for r in recs:
            map_id = (r.get("state") or {}).get("map_id") or r.get("map")
            tool = (r.get("candidate") or {}).get("tool") or r.get("tool")
            rid = r.get("id") or content_id(r)
            if map_id is not None and tool is not None:
                b[(map_id, tool)].add(rid)
        return b
    tb, vb = buckets(train), buckets(val)
    straddle = set(tb.keys()) & set(vb.keys())
    if straddle:
        errors.append(f"(map,tool) buckets straddle train/val: {len(straddle)}")
    total = len(train) + len(val)
    val_pct = 100.0 * len(val) / total if total else 0.0
    if total and not (18.0 <= val_pct <= 22.0):
        errors.append(f"val split {val_pct:.1f}% outside 20% +/- 2%")
    return {"ok": not errors, "errors": errors, "val_pct": round(val_pct, 2), "straddling_buckets": len(straddle)}


def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--allow-legacy", action="store_true", help="explicitly allow legacy non-measured-decision-v1 rows (migration only)")
    ap.add_argument("--session-dir", type=Path, default=None,
                    help="ingested measured session dir to guard-check (refuses a raw capture bundle)")
    ap.add_argument("--lane", choices=("measured", "generated", "all"), default="all")
    ap.add_argument("--records", nargs="+", type=Path, default=None,
                    help="explicit JSONL record file(s) to verify for --lane")
    ap.add_argument("--harvest", type=Path, default=HARVEST)
    ap.add_argument("--train", type=Path, default=TRAIN)
    ap.add_argument("--val", type=Path, default=VAL)
    args = ap.parse_args()
    allowed_tools = load_allowed_tools()
    train = load_jsonl(args.train)
    val = load_jsonl(args.val)
    harvest = load_jsonl(args.harvest)

    reports = []
    if args.session_dir is not None:
        # Session guards only: a targeted check must not be drowned by the corpus
        # lanes' unrelated state (e.g. a generated harvest staging file).
        reports.append(verify_session_dir(args.session_dir))
    elif args.records:
        records = []
        for path in args.records:
            records.extend(load_jsonl(path))
        lane = args.lane
        if lane == "all":
            lane = "measured" if any(r.get("provenance") == "measured" or r.get("schema") == "measured-decision-v1" for r in records) else "generated"
        reports.append(verify_lane(records, lane, allowed_tools, allow_legacy=args.allow_legacy))
    else:
        if args.lane in ("measured", "all"):
            measured = []
            measured_sources = []
            for p in (MEASURED_TRANSITIONS, MEASURED_TRAIN, MEASURED_VAL):
                rows = load_jsonl(p)
                if rows:
                    measured.extend(rows)
                    measured_sources.append(str(p))
            if measured:
                reports.append(verify_lane(measured, "measured", allowed_tools, allow_legacy=args.allow_legacy))
                reports[-1]["sources"] = measured_sources
            elif args.lane == "measured":
                print(json.dumps({
                    "status": "NO_DATA",
                    "errors": ["no measured corpus found; pass --records corpus/measured/transitions.jsonl or build corpus/measured/"],
                    "expected": [str(MEASURED_TRANSITIONS), str(MEASURED_TRAIN), str(MEASURED_VAL)],
                }, indent=2))
                sys.exit(1)
        if args.lane in ("generated", "all") and (train or val):
            gen = train + val
            reports.append(verify_lane(gen, "generated", allowed_tools, allow_legacy=args.allow_legacy))
            reports.append(verify_split(train, val))
        elif args.lane == "generated" and not train and not val and harvest:
            # Explicit generated fallback to harvest only when generated split absent.
            reports.append(verify_lane(harvest, "generated", allowed_tools, allow_legacy=args.allow_legacy))
        if not reports:
            print(json.dumps({"status": "NO_DATA", "errors": ["no corpus files found"]}, indent=2))
            sys.exit(1)

    legacy_total = sum(r.get("legacy_records", 0) for r in reports)
    if legacy_total:
        print(f"WARN: legacy_records={legacy_total} (explicit --allow-legacy)", file=sys.stderr)
    ok = all(r.get("ok") for r in reports)
    out = {"status": "PASS" if ok else "FAIL", "legacy_records": legacy_total, "reports": reports}
    print(json.dumps(out, indent=2, ensure_ascii=False))
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
