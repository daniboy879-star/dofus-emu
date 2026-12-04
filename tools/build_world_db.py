#!/usr/bin/env python3
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from db_common import ROOT, RAW, j, get, row_id, ibool, dict_rows, open_db, write_meta

MAPS = ROOT / "dofus-network" / "data" / "maps"
OUT = ROOT / "recon" / "static" / "world.db"


def load(name):
    p = RAW / name
    if not p.exists():
        return {}
    with p.open("r", encoding="utf-8") as f:
        return json.load(f)


def detect_build():
    manifest = ROOT / "recon" / "static" / "manifest.jsonl"
    if not manifest.exists():
        return "unknown"
    try:
        with manifest.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                obj = json.loads(line)
                for k in ["build", "buildVersion", "version", "gameVersion", "clientBuild"]:
                    if obj.get(k):
                        return str(obj[k])
                return j(obj)[:200]
    except Exception:
        pass
    return "unknown"


def main():
    con = open_db(OUT)
    cur = con.cursor()
    meta = {
        "farm_bit_verified": "false",
        "build": detect_build(),
        "source": "recon/static/raw + dofus-network/data/maps",
        "builder": "tools/build_world_db.py",
    }

    cur.execute("""
        CREATE TABLE areas (
            id INTEGER PRIMARY KEY, nameId TEXT, superAreaId INTEGER,
            containHouses INTEGER, containPaddocks INTEGER, raw_json TEXT NOT NULL
        )
    """)
    area_rows = [(
        row_id(get(v, "id"), k), get(v, "nameId"), get(v, "superAreaId"),
        ibool(get(v, "containHouses")), ibool(get(v, "containPaddocks")), j(v),
    ) for k, v in dict_rows(load("class_Areas.json"))]
    cur.executemany("INSERT OR REPLACE INTO areas VALUES (?,?,?,?,?,?)", area_rows)

    cur.execute("""
        CREATE TABLE sub_areas (id INTEGER PRIMARY KEY, nameId TEXT, areaId INTEGER, raw_json TEXT NOT NULL)
    """)
    sub_rows = [(row_id(get(v, "id"), k), get(v, "nameId"), get(v, "areaId"), j(v))
                for k, v in dict_rows(load("class_SubAreas.json"))]
    cur.executemany("INSERT OR REPLACE INTO sub_areas VALUES (?,?,?,?)", sub_rows)
    cur.execute("CREATE INDEX idx_sub_areas_areaId ON sub_areas(areaId)")

    cur.execute("""
        CREATE TABLE map_positions (
            id INTEGER PRIMARY KEY, posX INTEGER, posY INTEGER, subAreaId INTEGER, worldMap INTEGER,
            outdoor INTEGER, capabilities INTEGER, hasPriorityOnWorldmap INTEGER, raw_json TEXT NOT NULL
        )
    """)
    mpos_rows = [(
        row_id(get(v, "id"), k), get(v, "posX"), get(v, "posY"), get(v, "subAreaId"), get(v, "worldMap"),
        ibool(get(v, "outdoor")), get(v, "capabilities"), ibool(get(v, "hasPriorityOnWorldmap")), j(v),
    ) for k, v in dict_rows(load("class_MapPositions.json"))]
    cur.executemany("INSERT OR REPLACE INTO map_positions VALUES (?,?,?,?,?,?,?,?,?)", mpos_rows)
    cur.execute("CREATE INDEX idx_map_positions_subAreaId ON map_positions(subAreaId)")
    cur.execute("CREATE INDEX idx_map_positions_pos ON map_positions(posX,posY)")

    cur.execute("""
        CREATE TABLE npcs (
            id INTEGER PRIMARY KEY, nameId TEXT, gender INTEGER, look TEXT,
            actions_json TEXT, dialogMessages_json TEXT, dialogReplies_json TEXT, raw_json TEXT NOT NULL
        )
    """)
    npc_rows = [(
        row_id(get(v, "id"), k), get(v, "nameId"), get(v, "gender"), get(v, "look"),
        j(get(v, "actions")), j(get(v, "dialogMessages")), j(get(v, "dialogReplies")), j(v),
    ) for k, v in dict_rows(load("class_Npcs.json"))]
    cur.executemany("INSERT OR REPLACE INTO npcs VALUES (?,?,?,?,?,?,?,?)", npc_rows)

    cur.execute("""
        CREATE TABLE maps (
            map_id INTEGER PRIMARY KEY, source_file TEXT, cells_count INTEGER, farm_cell_count INTEGER,
            has_midgroundLayer INTEGER, topNeighbourId INTEGER, bottomNeighbourId INTEGER,
            leftNeighbourId INTEGER, rightNeighbourId INTEGER, shadowBonusOnEntities INTEGER,
            farm_bit_verified INTEGER NOT NULL DEFAULT 0
        )
    """)
    map_rows = []
    for p in sorted(MAPS.glob("*.json")) if MAPS.exists() else []:
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(d, dict):
            continue
        cells = d.get("cells") or []
        if not isinstance(cells, list):
            cells = []
        farm = sum(1 for c in cells if isinstance(c, dict) and isinstance(c.get("l"), int) and (c["l"] & 32))
        map_id = d.get("id")
        if map_id is None:
            try:
                map_id = int(p.stem)
            except Exception:
                map_id = None
        map_rows.append((
            map_id, str(p.relative_to(ROOT)) if p.is_relative_to(ROOT) else str(p), len(cells), farm,
            1 if d.get("midgroundLayer") is not None else 0,
            get(d, "topNeighbourId"), get(d, "bottomNeighbourId"), get(d, "leftNeighbourId"), get(d, "rightNeighbourId"),
            get(d, "shadowBonusOnEntities"),
        ))
    cur.executemany("INSERT OR REPLACE INTO maps VALUES (?,?,?,?,?,?,?,?,?,?,?)", [r + (0,) for r in map_rows])
    cur.execute("CREATE INDEX idx_maps_farm ON maps(farm_cell_count)")
    cur.execute("CREATE INDEX idx_maps_has_mid ON maps(has_midgroundLayer)")

    meta.update({
        "areas_count": len(area_rows), "sub_areas_count": len(sub_rows), "map_positions_count": len(mpos_rows),
        "npcs_count": len(npc_rows), "maps_count": len(map_rows),
        "maps_farm_gt0": sum(1 for r in map_rows if (r[3] or 0) > 0),
        "maps_has_midgroundLayer": sum(1 for r in map_rows if r[4]),
    })
    write_meta(cur, meta)
    con.commit()
    con.close()
    print(f"wrote {OUT}")
    for k in ["areas_count", "sub_areas_count", "map_positions_count", "npcs_count", "maps_count", "maps_farm_gt0", "maps_has_midgroundLayer", "farm_bit_verified", "build"]:
        print(f"{k}={meta[k]}")


if __name__ == "__main__":
    main()
