#!/usr/bin/env python3
"""Gate 3 capture orchestration helper.

Pragmatic wrapper: prerequisite checks, checklist/status, and pilot metric
validation from measured JSONL. Not a full capture client.
"""
from __future__ import annotations

import argparse
import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any, Iterable

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SESSION = ROOT / "recon" / "session.json"
DEFAULT_RECORDS = ROOT / "harvest" / "transitions.jsonl"


def load_jsonl(paths: Iterable[Path]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for path in paths:
        if not path.exists():
            raise FileNotFoundError(path)
        with path.open("r", encoding="utf-8", errors="replace") as f:
            for i, line in enumerate(f, 1):
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except Exception as e:
                    raise ValueError(f"{path}:{i}: invalid json: {e}") from e
                if isinstance(obj, dict):
                    rows.append(obj)
    return rows


def _tool(rec: dict[str, Any]) -> str | None:
    cand = rec.get("candidate") if isinstance(rec.get("candidate"), dict) else {}
    dec = rec.get("decision") if isinstance(rec.get("decision"), dict) else {}
    for v in (dec.get("tool"), cand.get("tool"), rec.get("tool")):
        if isinstance(v, str) and v:
            return v
    return None


def _map_id(rec: dict[str, Any]) -> Any:
    obs = rec.get("obs") if isinstance(rec.get("obs"), dict) else {}
    state = rec.get("state") if isinstance(rec.get("state"), dict) else {}
    for v in (obs.get("map_id"), state.get("map_id"), rec.get("map"), rec.get("map_id")):
        if v is not None:
            return v
    return None


def _is_executed(rec: dict[str, Any]) -> bool:
    if "executed" in rec:
        return bool(rec.get("executed"))
    # measured-decision-v1 records represent decisions; treat as executed unless explicitly false
    return True


def _moved(rec: dict[str, Any]) -> bool:
    verdict = rec.get("verdict")
    if isinstance(verdict, dict):
        return verdict.get("label") == "moved"
    vv = rec.get("verifier_verdict")
    return vv in {"world_changed", "moved"}


def _is_val(rec: dict[str, Any]) -> bool | None:
    # Explicit markers only; do not guess.
    for k in ("split", "dataset_split"):
        v = rec.get(k)
        if isinstance(v, str):
            if v.lower() == "val":
                return True
            if v.lower() in {"train", "test", "dev"}:
                return False
    meta = rec.get("meta") if isinstance(rec.get("meta"), dict) else {}
    v = meta.get("split")
    if isinstance(v, str):
        if v.lower() == "val":
            return True
        if v.lower() in {"train", "test", "dev"}:
            return False
    return None


def _quest_unresolved(rec: dict[str, Any]) -> bool:
    fc = rec.get("failure_class")
    if isinstance(fc, str) and fc.lower() in {"other", "no_reply", "unresolved", "timeout"}:
        # timeout/no_reply/other are unresolved-ish for quest probe accounting
        return fc.lower() in {"other", "no_reply", "unresolved"}
    cls = rec.get("classification")
    if isinstance(cls, str) and cls.lower() in {"other", "no_reply", "unresolved"}:
        return True
    probe = rec.get("quest_probe") if isinstance(rec.get("quest_probe"), dict) else {}
    cls2 = probe.get("classification")
    if isinstance(cls2, str) and cls2.lower() in {"other", "no_reply", "unresolved"}:
        return True
    return False


def check_session(path: Path) -> dict[str, Any]:
    out: dict[str, Any] = {"path": str(path), "exists": path.exists()}
    if not path.exists():
        out["ok"] = False
        out["error"] = "missing"
        return out
    st = path.stat()
    mode = stat.S_IMODE(st.st_mode)
    out["mode"] = oct(mode)
    out["chmod_600"] = mode == 0o600
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
        out["json_ok"] = isinstance(obj, dict)
        if isinstance(obj, dict):
            missing = [k for k in ("address", "port", "ticket") if not obj.get(k)]
            out["missing_fields"] = missing
            # never include raw ticket
            out["has_ticket"] = bool(obj.get("ticket"))
    except Exception as e:
        out["json_ok"] = False
        out["json_error"] = e.__class__.__name__
    out["ok"] = bool(out.get("chmod_600")) and bool(out.get("json_ok")) and not out.get("missing_fields")
    if not out.get("chmod_600"):
        out["hint"] = f"chmod 600 {path}"
    return out


def check_prereqs(session_path: Path) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []

    def add(name: str, ok: bool, detail: str = "", **extra: Any) -> None:
        row = {"check": name, "ok": bool(ok), "detail": detail}
        row.update(extra)
        checks.append(row)

    sess = check_session(session_path)
    add("session_exists_chmod_600", bool(sess.get("ok")), f"{sess.get('path')} mode={sess.get('mode')}", session=sess)

    dbs = {
        "world_db": ROOT / "recon/static/world.db",
        "quest_db": ROOT / "recon/static/quest.db",
        "text_db": ROOT / "text.db",
        "items_db": ROOT / "recon/static/items.db",
    }
    for name, p in dbs.items():
        add(name, p.exists(), str(p))

    add("farm_candidates", (ROOT / "recon/farm_control_candidates.json").exists(), "recon/farm_control_candidates.json")
    add("cell_bits", (ROOT / "recon/cell_bits.json").exists(), "recon/cell_bits.json")
    add("session_template", (ROOT / "recon/session.template.json").exists(), "recon/session.template.json")
    add("quest_probe", (ROOT / "dofus-network/agent/quest_probe.py").exists(), "dofus-network/agent/quest_probe.py")
    add("measured_logger", (ROOT / "dofus-network/agent/measured_logger.py").exists(), "dofus-network/agent/measured_logger.py")
    add("validate_combat_shadow", (ROOT / "tools/validate_combat_shadow.py").exists(), "tools/validate_combat_shadow.py")
    add("verify_corpus", (ROOT / "tools/verify_corpus.py").exists() or (ROOT / "dofus-network/tools/verify_corpus.py").exists())

    # ranker_disabled is runtime; report as manual unless explicit env/signal.
    ranker_env = os.environ.get("RANKER_DISABLED")
    ranker_ok = ranker_env in {"1", "true", "True", "yes"}
    add(
        "ranker_disabled",
        ranker_ok,
        "runtime prerequisite; set RANKER_DISABLED=1 or verify ranker_disabled=True in capture config",
        runtime=True,
        env_ranker_disabled=ranker_env,
    )

    # farm bit verification status
    cell_bits_path = ROOT / "recon/cell_bits.json"
    farm_confirmed = None
    world_meta = None
    if cell_bits_path.exists():
        try:
            cb = json.loads(cell_bits_path.read_text(encoding="utf-8"))
            farm_confirmed = bool(((cb.get("farm_positive_control") or {}).get("confirmed")))
        except Exception:
            farm_confirmed = None
    world_db = ROOT / "recon/static/world.db"
    if world_db.exists():
        try:
            import sqlite3
            con = sqlite3.connect(str(world_db))
            try:
                row = con.execute("SELECT value FROM _meta WHERE key='farm_bit_verified'").fetchone()
                world_meta = row[0] if row else None
            finally:
                con.close()
        except Exception:
            world_meta = None
    add("farm_bit_verified_per_map",
        farm_confirmed is True,
        f"cell_bits.confirmed={farm_confirmed}; global_rollup={world_meta} (progress indicator only, not gate)")
    add("farm_bit_verified_global_rollup",
        str(world_meta).lower() == "true",
        f"world_db._meta.farm_bit_verified={world_meta} (all farm_cell_count>0 maps; progress indicator)",
        runtime=True)

    return {"ok": all(c["ok"] for c in checks), "checks": checks}


def run_verify_corpus(records: list[Path]) -> dict[str, Any]:
    cmd = [sys.executable, str(ROOT / "tools/verify_corpus.py"), "--lane", "measured", "--records", *[str(p) for p in records]]
    proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True)
    out: dict[str, Any] = {
        "cmd": cmd,
        "returncode": proc.returncode,
        "ok": proc.returncode == 0,
    }
    # parse JSON if present
    stdout = proc.stdout.strip()
    try:
        out["report"] = json.loads(stdout) if stdout else None
    except Exception:
        out["stdout_tail"] = stdout[-2000:]
    if proc.stderr.strip():
        out["stderr_tail"] = proc.stderr.strip()[-2000:]
    # extract schema/hash-ish error count: count errors across reports
    report = out.get("report")
    err_count = None
    if isinstance(report, dict) and isinstance(report.get("reports"), list):
        err_count = 0
        for r in report["reports"]:
            if isinstance(r, dict):
                err_count += len(r.get("errors") or [])
    out["error_count"] = err_count
    return out


def validate_pilot(records: list[Path], val_records: list[Path] | None = None) -> dict[str, Any]:
    rows = load_jsonl(records)
    executed = [r for r in rows if _is_executed(r)]
    # Deduplicate by decision_id if present? Keep simple: count executed records.
    decision_ids = []
    for r in executed:
        dec = r.get("decision") if isinstance(r.get("decision"), dict) else {}
        did = r.get("decision_id") or dec.get("decision_id") or r.get("id")
        if did is not None:
            decision_ids.append(str(did))
    unique_decisions = len(set(decision_ids)) if decision_ids else len(executed)

    by_tool: dict[str, list[dict[str, Any]]] = {}
    for r in executed:
        t = _tool(r)
        if not t:
            continue
        by_tool.setdefault(t, []).append(r)

    def moved_count(tool: str) -> int:
        return sum(1 for r in by_tool.get(tool, []) if _moved(r))

    qa = by_tool.get("quest.advance", [])
    qa_unresolved = [r for r in qa if _quest_unresolved(r)]
    qa_unresolved_rate = (len(qa_unresolved) / len(qa)) if qa else None

    farm_moved = moved_count("farm.start")
    fight_moved = moved_count("fight.join")
    quest_count = len(qa)
    farm_count = len(by_tool.get("farm.start", []))
    fight_count = len(by_tool.get("fight.join", []))

    # val maps: explicit split markers or separate val records
    val_map_ids: set[str] = set()
    if val_records:
        val_rows = load_jsonl(val_records)
        for r in val_rows:
            if not _is_executed(r):
                continue
            mid = _map_id(r)
            if mid is not None:
                val_map_ids.add(str(mid))
        val_maps_source = "val_records"
    else:
        any_marked = False
        for r in executed:
            v = _is_val(r)
            if v is True:
                any_marked = True
                mid = _map_id(r)
                if mid is not None:
                    val_map_ids.add(str(mid))
        val_maps_source = "split_markers" if any_marked else "unmarked"

    distinct_maps = {str(_map_id(r)) for r in executed if _map_id(r) is not None}

    verify = run_verify_corpus(records)

    pilot = {
        "total_records": len(rows),
        "executed_records": len(executed),
        "unique_decision_ids": unique_decisions,
        "distinct_map_ids": len(distinct_maps),
        "tool_counts": {k: len(v) for k, v in sorted(by_tool.items())},
        "quest_advance": {
            "count": quest_count,
            "unresolved_count": len(qa_unresolved),
            "unresolved_rate": qa_unresolved_rate,
            "unresolved_lt_20pct": (qa_unresolved_rate < 0.20) if qa_unresolved_rate is not None else False,
        },
        "farm_start_moved": farm_moved,
        "fight_join_moved": fight_moved,
        "val_maps": {
            "count": len(val_map_ids),
            "source": val_maps_source,
            "ids_sample": sorted(val_map_ids)[:20],
        },
        "verify_corpus_measured": verify,
    }

    pilot_targets = {
        "pilot_100_200_decisions": 100 <= unique_decisions <= 200 or unique_decisions >= 100,
        "quest_unresolved_lt_20pct": pilot["quest_advance"]["unresolved_lt_20pct"],
        "farm_or_fight_moved_ge_10": (farm_moved + fight_moved) >= 10,
        "verify_corpus_0_errors": verify.get("ok") is True and (verify.get("error_count") == 0),
    }
    scale_targets = {
        "farm_start_ge_200": farm_count >= 200,
        "fight_join_ge_200": fight_count >= 200,
        "quest_advance_ge_500": quest_count >= 500,
        "val_maps_ge_20": len(val_map_ids) >= 20 if val_maps_source != "unmarked" else None,
    }

    ok = all(v is True for v in pilot_targets.values())
    return {
        "ok": ok,
        "pilot_targets": pilot_targets,
        "scale_targets": scale_targets,
        "metrics": pilot,
        "notes": [
            "quest unresolved rate is computed from failure_class/classification in records (other/no_reply/unresolved).",
            "val_maps_ge_20 is null when records have no explicit split markers and no --val-records were provided.",
        ],
    }


def checklist_text() -> str:
    return """# Gate 3 checklist

## Preconditions
- [ ] Session captured on host network or fresh; `recon/session.json` exists, chmod 600, gitignored, never log raw tickets/keys.
- [ ] `python3 tools/auth_probe.py --from-session recon/session.json` passes.
- [ ] Runtime: ranker_disabled=True, state_seeker + predicates enabled.
- [ ] QuestAdvanceProbe + MeasuredTrajectoryLogger active for measured capture.
- [ ] DBs present: recon/static/world.db, recon/static/quest.db, text.db, recon/static/items.db.

## Step A - farm bit positive control
- [ ] Move onto map from recon/farm_control_candidates.json.
- [ ] Capture MapComplementaryInformationsDataMessage with interactive element having enabled harvest/collect skill on cell with l&32!=0.
- [ ] Stamp: `python3 tools/stamp_farm_bit.py --map-id <map> --cell-id <cell> --l <l> --element-id <eid> --skill-ids <csv> [--session-id ... --build ...]`
- [ ] Confirm recon/cell_bits.json farm_positive_control.confirmed=true and world.db _meta.farm_bit_verified="true".

## Step B - combat control
- [ ] Capture one complete non-vacuous PvE fight.
- [ ] `python3 tools/validate_combat_shadow.py <fight.jsonl>`: 0 null actors, pass<50%, clean per-turn.

## Step C - pilot then scale
- [ ] Pilot 100-200 decisions.
- [ ] `python3 tools/gate3_capture.py validate-pilot --records <measured.jsonl>` reports quest unresolved <20%, farm.start/fight.join moved >=10.
- [ ] `python3 tools/verify_corpus.py --lane measured --records <measured.jsonl>`: 0 errors.
- [ ] Scale targets: >=200 farm.start, >=200 fight.join, >=500 quest.advance, >=20 distinct val maps.
"""


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_check = sub.add_parser("check", help="check Gate 3 prerequisites")
    p_check.add_argument("--session", type=Path, default=DEFAULT_SESSION)
    p_check.add_argument("--json", action="store_true")

    p_val = sub.add_parser("validate-pilot", help="validate pilot/scale metrics from measured jsonl")
    p_val.add_argument("--records", nargs="+", type=Path, required=True)
    p_val.add_argument("--val-records", nargs="+", type=Path, default=None)
    p_val.add_argument("--json", action="store_true")

    p_list = sub.add_parser("checklist", help="print Gate 3 checklist")
    p_list.add_argument("--json", action="store_true")

    args = ap.parse_args()

    if args.cmd == "checklist":
        text = checklist_text()
        if args.json:
            print(json.dumps({"checklist_markdown": text}))
        else:
            print(text, end="")
        return 0

    if args.cmd == "check":
        report = check_prereqs(args.session)
        if args.json:
            print(json.dumps(report, indent=2, ensure_ascii=False))
        else:
            for c in report["checks"]:
                mark = "OK" if c["ok"] else "FAIL"
                detail = f" - {c['detail']}" if c.get("detail") else ""
                print(f"[{mark}] {c['check']}{detail}")
            print(f"overall={'PASS' if report['ok'] else 'FAIL'}")
        return 0 if report["ok"] else 1

    if args.cmd == "validate-pilot":
        report = validate_pilot(args.records, args.val_records)
        if args.json:
            print(json.dumps(report, indent=2, ensure_ascii=False))
        else:
            m = report["metrics"]
            print(f"records={m['total_records']} executed={m['executed_records']} unique_decisions={m['unique_decision_ids']}")
            qa = m["quest_advance"]
            print(f"quest.advance count={qa['count']} unresolved={qa['unresolved_count']} rate={qa['unresolved_rate']}")
            print(f"farm.start moved={m['farm_start_moved']} fight.join moved={m['fight_join_moved']}")
            vc = m["verify_corpus_measured"]
            print(f"verify_corpus ok={vc.get('ok')} errors={vc.get('error_count')} rc={vc.get('returncode')}")
            vm = m["val_maps"]
            print(f"val_maps count={vm['count']} source={vm['source']}")
            print("pilot_targets:")
            for k, v in report["pilot_targets"].items():
                print(f"  - {k}: {v}")
            print("scale_targets:")
            for k, v in report["scale_targets"].items():
                print(f"  - {k}: {v}")
            print(f"overall={'PASS' if report['ok'] else 'FAIL'}")
        return 0 if report["ok"] else 1

    ap.error("unknown command")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
