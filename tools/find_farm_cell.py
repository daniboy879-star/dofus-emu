#!/usr/bin/env python3
"""Scan local map JSON files for farm cells (cell.l & 32)."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any


def _load_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        return json.load(fh)


def _map_id(data: Any, path: Path) -> Any:
    if isinstance(data, dict):
        for key in ("id", "mapId", "map_id"):
            if key in data and data[key] not in (None, ""):
                return data[key]
    stem = path.stem
    if stem.lstrip("-").isdigit():
        try:
            return int(stem)
        except ValueError:
            return stem
    return stem


def _iter_cells(data: Any) -> list[Any]:
    if isinstance(data, dict):
        cells = data.get("cells")
        if isinstance(cells, list):
            return cells
        # Some formats nest under map/data.
        for key in ("map", "data"):
            inner = data.get(key)
            if isinstance(inner, dict) and isinstance(inner.get("cells"), list):
                return inner["cells"]
    if isinstance(data, list):
        return data
    return []


def _cell_l(cell: Any) -> int | None:
    if isinstance(cell, dict):
        val = cell.get("l")
    elif isinstance(cell, int):
        val = cell
    else:
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def scan_map(path: Path) -> dict[str, Any] | None:
    try:
        data = _load_json(path)
    except Exception as exc:
        print(f"WARNING: failed to read {path}: {exc}", file=sys.stderr)
        return None
    cells = _iter_cells(data)
    farm_ids = []
    farm_l = []
    for idx, cell in enumerate(cells):
        lval = _cell_l(cell)
        if lval is None:
            continue
        if lval & 32:
            farm_ids.append(idx)
            farm_l.append(lval)
    return {
        "map_id": _map_id(data, path),
        "path": str(path),
        "total_cells": len(cells),
        "farm_cell_count": len(farm_ids),
        "sample_cell_ids": farm_ids[:10],
        "sample_l_values": farm_l[:10],
    }


def _find_keys_recursive(obj: Any, needles: tuple[str, ...], prefix: str = "", depth: int = 0, out: list[str] | None = None) -> list[str]:
    if out is None:
        out = []
    if depth > 8:
        return out
    if isinstance(obj, dict):
        for k, v in obj.items():
            lk = str(k).lower()
            p = f"{prefix}.{k}" if prefix else str(k)
            if any(n in lk for n in needles):
                out.append(p)
            _find_keys_recursive(v, needles, p, depth + 1, out)
    elif isinstance(obj, list):
        for i, v in enumerate(obj[:3]):
            _find_keys_recursive(v, needles, f"{prefix}[{i}]", depth + 1, out)
    return out


def positive_control(path: Path) -> dict[str, Any]:
    """Check a map JSON for l&32 cells and gather farmable/interactive evidence."""
    data = _load_json(path)
    cells = _iter_cells(data)
    farm_cells: list[dict[str, Any]] = []
    for idx, cell in enumerate(cells):
        lval = _cell_l(cell)
        if lval is None:
            continue
        if lval & 32:
            farm_cells.append({"cell_id": idx, "l": lval})

    map_obj = data if isinstance(data, dict) else {}
    midground = map_obj.get("midgroundLayer")
    atlas = map_obj.get("atlasLayout")
    atlas_gp = atlas.get("graphicsPositions") if isinstance(atlas, dict) else None

    interactive_key_hits = _find_keys_recursive(
        map_obj, ("interactive", "element", "harvest", "stated", "farmable")
    )
    # Deduplicate while preserving order.
    seen_keys: set[str] = set()
    interactive_key_hits_dedup: list[str] = []
    for k in interactive_key_hits:
        if k not in seen_keys:
            seen_keys.add(k)
            interactive_key_hits_dedup.append(k)

    checked: list[dict[str, Any]] = []
    # Check all farm cells but cap detailed entries to keep output readable.
    detail_limit = 20
    for rec in farm_cells[:detail_limit]:
        cid = rec["cell_id"]
        cid_s = str(cid)
        cell_evidence: dict[str, Any] = {
            "cell_id": cid,
            "l": rec["l"],
            "l_has_bit32": bool(rec["l"] & 32),
            "checks": {},
        }
        # midgroundLayer
        mg_present = isinstance(midground, dict) and cid_s in midground
        mg_val = midground.get(cid_s) if isinstance(midground, dict) else None
        mg_summary: dict[str, Any] = {"present": mg_present}
        if mg_present:
            if isinstance(mg_val, list):
                mg_summary["entry_count"] = len(mg_val)
                if mg_val and isinstance(mg_val[0], dict):
                    mg_summary["first_entry_keys"] = sorted(mg_val[0].keys())
                    # include small stable subset
                    for fk in ("g", "x", "y", "hue", "cw", "ch"):
                        if fk in mg_val[0]:
                            mg_summary.setdefault("first_entry", {})[fk] = mg_val[0][fk]
            else:
                mg_summary["type"] = type(mg_val).__name__
        cell_evidence["checks"]["midgroundLayer"] = mg_summary

        # atlasLayout.graphicsPositions
        gp_present = isinstance(atlas_gp, dict) and cid_s in atlas_gp
        gp_val = atlas_gp.get(cid_s) if isinstance(atlas_gp, dict) else None
        gp_summary: dict[str, Any] = {"present": gp_present}
        if gp_present:
            gp_summary["type"] = type(gp_val).__name__
            if isinstance(gp_val, (dict, list, str)):
                try:
                    gp_summary["preview"] = json.dumps(gp_val, ensure_ascii=False)[:200]
                except Exception:
                    gp_summary["preview"] = str(gp_val)[:200]
        cell_evidence["checks"]["atlasLayout.graphicsPositions"] = gp_summary

        # top-level interactive hints presence
        cell_evidence["checks"]["interactive_hint_keys_in_map"] = interactive_key_hits_dedup[:30]
        checked.append(cell_evidence)

    # Definitive? Only if we find explicit interactive/farmable semantic fields.
    definitive = False
    definitive_reason = None
    # Heuristic: explicit interactiveElements/statedElements or farmable markers would be definitive,
    # but we must not guess. Record what was found.
    lowered_hits = [k.lower() for k in interactive_key_hits_dedup]
    if any("interactiveelements" in k or "statedelements" in k or k.endswith(".farmable") or k == "farmable" for k in lowered_hits):
        definitive = True
        definitive_reason = "explicit interactive/farmable key found in map JSON"

    record: dict[str, Any] = {
        "map_id": _map_id(data, path),
        "path": str(path),
        "total_cells": len(cells),
        "farm_cell_count": len(farm_cells),
        "sample_farm_cells": [{"cell_id": c["cell_id"], "l": c["l"]} for c in farm_cells[:10]],
        "checked_cells_detail_limit": detail_limit,
        "checked_cells": checked,
        "map_level_checks": {
            "midgroundLayer_present": isinstance(midground, dict),
            "midgroundLayer_type": type(midground).__name__ if midground is not None else None,
            "atlasLayout_present": isinstance(atlas, dict),
            "atlasLayout_type": type(atlas).__name__ if atlas is not None else None,
            "atlasLayout_keys": sorted(atlas.keys()) if isinstance(atlas, dict) else None,
            "interactive_hint_keys_found": interactive_key_hits_dedup[:50],
        },
        "verified": definitive,
        "verification_status": "verified" if definitive else "unverified",
    }
    if definitive_reason:
        record["verification_reason"] = definitive_reason
    else:
        record["verification_reason"] = (
            "No definitive farmable/interactive semantic field found in map JSON. "
            "Checked midgroundLayer/atlasLayout/interactive-hint key names; only graphics/l-bit evidence observed."
        )
    return record


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("maps_dir", nargs="?", help="Directory containing map JSON files")
    ap.add_argument("--limit", type=int, default=None,
                    help="Maximum number of matching maps to report")
    ap.add_argument("--all", action="store_true",
                    help="Include maps with zero farm cells")
    ap.add_argument("--positive-control", metavar="MAP_JSON",
                    help="Run positive-control evidence check on a single map JSON file")
    ap.add_argument("--write-recon", metavar="RECON_JSON",
                    help="With --positive-control, update this recon JSON file's farm_positive_control field")
    args = ap.parse_args()

    if args.positive_control:
        map_path = Path(args.positive_control)
        if not map_path.exists():
            print(f"ERROR: positive-control map not found: {map_path}", file=sys.stderr)
            return 2
        try:
            rec = positive_control(map_path)
        except Exception as exc:
            print(f"ERROR: positive-control failed for {map_path}: {exc}", file=sys.stderr)
            return 2
        print(json.dumps(rec, ensure_ascii=False, indent=2))
        if args.write_recon:
            recon_path = Path(args.write_recon)
            try:
                recon = _load_json(recon_path) if recon_path.exists() else {}
                if not isinstance(recon, dict):
                    recon = {}
                recon["farm_positive_control"] = rec
                recon_path.write_text(json.dumps(recon, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                print(f"WROTE_RECON {recon_path}", file=sys.stderr)
            except Exception as exc:
                print(f"ERROR: failed to write recon {recon_path}: {exc}", file=sys.stderr)
                return 2
        return 0

    if not args.maps_dir:
        ap.error("maps_dir is required unless --positive-control is used")

    maps_dir = Path(args.maps_dir)
    if not maps_dir.exists():
        print(f"ERROR: maps_dir not found: {maps_dir}", file=sys.stderr)
        return 2
    if not maps_dir.is_dir():
        print(f"ERROR: not a directory: {maps_dir}", file=sys.stderr)
        return 2

    files = sorted(maps_dir.rglob("*.json"))
    reported = 0
    scanned = 0
    matched = 0
    for path in files:
        rec = scan_map(path)
        if rec is None:
            continue
        scanned += 1
        has_farm = rec["farm_cell_count"] > 0
        if has_farm:
            matched += 1
        if not has_farm and not args.all:
            continue
        if args.limit is not None and reported >= args.limit:
            continue
        print(json.dumps(rec, ensure_ascii=False))
        reported += 1

    print(json.dumps({
        "summary": True,
        "scanned_maps": scanned,
        "matched_maps": matched,
        "reported_maps": reported,
    }, ensure_ascii=False), file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
