#!/usr/bin/env python3
"""Stamp a live-verified farm positive control into recon/cell_bits.json and world.db.

Idempotent: re-running with the same evidence updates the same fields.
Refuses to stamp when l does not have farm bit 32 set.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CELL_BITS = ROOT / "recon" / "cell_bits.json"
DEFAULT_WORLD_DB = ROOT / "recon" / "static" / "world.db"


def _load_json(path: Path) -> dict[str, Any]:
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise SystemExit(f"FAIL: missing file: {path}")
    except Exception as e:
        raise SystemExit(f"FAIL: invalid json {path}: {e}")
    if not isinstance(obj, dict):
        raise SystemExit(f"FAIL: expected JSON object: {path}")
    return obj


def _parse_skill_ids(raw: str) -> list[int]:
    ids: list[int] = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            ids.append(int(part, 10))
        except ValueError as e:
            raise SystemExit(f"FAIL: invalid skill id {part!r}: {e}") from e
    if not ids:
        raise SystemExit("FAIL: --skill-ids must contain at least one integer")
    return ids


def _stamp_world_db(db_path: Path, *, map_id: int, dry_run: bool) -> dict[str, Any]:
    if not db_path.exists():
        return {"path": str(db_path), "updated": False, "error": "missing"}
    con = sqlite3.connect(str(db_path))
    try:
        cur = con.cursor()
        cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='_meta'")
        if cur.fetchone() is None:
            cur.execute("CREATE TABLE _meta(key TEXT PRIMARY KEY, value TEXT)")
        # per-map column migration
        cur.execute("PRAGMA table_info(maps)")
        cols = {r[1] for r in cur.fetchall()}
        if "farm_bit_verified" not in cols:
            cur.execute("ALTER TABLE maps ADD COLUMN farm_bit_verified INTEGER NOT NULL DEFAULT 0")
        cur.execute("SELECT value FROM _meta WHERE key='farm_bit_verified'")
        row = cur.fetchone()
        before = row[0] if row else None
        if not dry_run:
            cur.execute("UPDATE maps SET farm_bit_verified=1 WHERE map_id=?", (int(map_id),))
            # global rollup: true only if all farm-candidate maps (farm_cell_count>0) verified
            cur.execute("SELECT COUNT(*), SUM(CASE WHEN farm_bit_verified=1 THEN 1 ELSE 0 END) FROM maps WHERE farm_cell_count>0")
            total, verified = cur.fetchone()
            total = int(total or 0)
            verified = int(verified or 0)
            rollup = "true" if total > 0 and verified == total else "false"
            cur.execute(
                "INSERT INTO _meta(key,value) VALUES('farm_bit_verified',?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (rollup,),
            )
            con.commit()
        cur.execute("SELECT value FROM _meta WHERE key='farm_bit_verified'")
        after_row = cur.fetchone()
        after = after_row[0] if after_row else None
        cur.execute("SELECT farm_bit_verified FROM maps WHERE map_id=?", (int(map_id),))
        mrow = cur.fetchone()
        return {
            "path": str(db_path),
            "updated": not dry_run,
            "dry_run": dry_run,
            "before": before,
            "after": after,
            "map_id": int(map_id),
            "map_farm_bit_verified": bool(mrow[0]) if mrow else None,
        }
    finally:
        con.close()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--map-id", type=int, required=True)
    ap.add_argument("--cell-id", type=int, required=True)
    ap.add_argument("--l", dest="l_value", type=int, required=True, help="cell.l integer")
    ap.add_argument("--element-id", type=int, required=True)
    ap.add_argument("--skill-ids", required=True, help="comma-separated skill ids")
    ap.add_argument("--session-id", default=None)
    ap.add_argument("--build", default=None)
    ap.add_argument("--source", default="MapComplementaryInformationsDataMessage")
    ap.add_argument("--evidence", default="interactive element with enabled harvest/collect skill observed")
    ap.add_argument("--cell-bits", type=Path, default=DEFAULT_CELL_BITS)
    ap.add_argument("--world-db", type=Path, default=DEFAULT_WORLD_DB)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--allow-missing-farm-bit", action="store_true",
                    help="dangerous override; do not use for Gate 3 positive control")
    args = ap.parse_args()

    skill_ids = _parse_skill_ids(args.skill_ids)
    if not (args.l_value & 32):
        msg = f"FAIL: l={args.l_value} does not have farm bit 32 set"
        if args.allow_missing_farm_bit:
            print(f"WARN: {msg} (--allow-missing-farm-bit)", file=sys.stderr)
        else:
            print(msg, file=sys.stderr)
            return 2

    cell_bits_path = args.cell_bits
    doc = _load_json(cell_bits_path)
    fpc = doc.get("farm_positive_control")
    if not isinstance(fpc, dict):
        fpc = {}
        doc["farm_positive_control"] = fpc

    before = json.loads(json.dumps(fpc))
    fpc["confirmed"] = True
    fpc["source"] = args.source
    if args.build is not None:
        fpc["build"] = args.build
    if args.session_id is not None:
        fpc["session_id"] = args.session_id
    fpc["map_id"] = args.map_id
    fpc["cell_id"] = args.cell_id
    fpc["l"] = args.l_value
    fpc["elementId"] = args.element_id
    fpc["skillIds"] = skill_ids
    fpc["evidence"] = args.evidence
    # keep status coherent
    fpc["status"] = "verified_runtime"

    if not args.dry_run:
        cell_bits_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = cell_bits_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        tmp.replace(cell_bits_path)

    db_result = _stamp_world_db(args.world_db, map_id=args.map_id, dry_run=args.dry_run)
    if db_result.get("error") == "missing":
        print(f"FAIL: world db missing: {args.world_db}", file=sys.stderr)
        # cell_bits may already be written; report clearly
        result = {
            "ok": False,
            "dry_run": args.dry_run,
            "cell_bits": str(cell_bits_path),
            "farm_positive_control_before": before,
            "farm_positive_control_after": fpc,
            "world_db": db_result,
        }
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 1

    result = {
        "ok": True,
        "dry_run": args.dry_run,
        "cell_bits": str(cell_bits_path),
        "farm_positive_control_before": before,
        "farm_positive_control_after": fpc,
        "world_db": db_result,
    }
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
