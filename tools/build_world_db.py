#!/usr/bin/env python3
import json
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "recon" / "static" / "raw"
MAPS = ROOT / "dofus-network" / "data" / "maps"
OUT = ROOT / "recon" / "static" / "world.db"


def load(name):
    p = RAW / name
    with p.open("r", encoding="utf-8") as f:
        return json.load(f)


def j(v):
    return json.dumps(v, ensure_ascii=False, separators=(",", ":")) if v is not None else None


def get(d, *keys, default=None):
    for k in keys:
        if isinstance(d, dict) and k in d:
            return d[k]
    return default


def detect_build():
    # Try manifest.jsonl first record
    manifest = ROOT / "recon" / "static" / "manifest.jsonl"
    if manifest.exists():
        try:
            with manifest.open("r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    obj = json.loads(line)
                    for k in ["build", "buildVersion", "version", "gameVersion", "clientBuild"]:
                        if k in obj and obj[k]:
                            return str(obj[k])
                    # fallback: compact repr
                    return j(obj)[:200]
        except Exception:
            pass
    return "unknown"


def main():
    OUT.parent.mkdir(parents=True, exist_ok=True)
    if OUT.exists():
        OUT.unlink()
    con = sqlite3.connect(str(OUT))
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    cur = con.cursor()

    cur.execute("CREATE TABLE _meta(key TEXT PRIMARY KEY, value TEXT)")
    meta = {
        "farm_bit_verified": "false",  # global rollup: min() over farm-candidate maps; per-map in maps.farm_bit_verified
        "build": detect_build(),
        "source": "recon/static/raw + dofus-network/data/maps",
        "builder": "tools/build_world_db.py",
    }

    # Areas
    cur.execute(
        """
        CREATE TABLE areas (
            id INTEGER PRIMARY KEY,
            nameId TEXT,
            superAreaId INTEGER,
            containHouses INTEGER,
            containPaddocks INTEGER,
            raw_json TEXT NOT NULL
        )
        """
    )
    areas = load("class_Areas.json") if (RAW / "class_Areas.json").exists() else {}
    area_rows = []
    for k, v in areas.items():
        if not isinstance(v, dict):
            continue
        area_rows.append(
            (
                get(v, "id", default=int(k) if str(k).lstrip("-").isdigit() else None),
                get(v, "nameId"),
                get(v, "superAreaId"),
                int(bool(get(v, "containHouses"))) if get(v, "containHouses") is not None else None,
                int(bool(get(v, "containPaddocks"))) if get(v, "containPaddocks") is not None else None,
                j(v),
            )
        )
    cur.executemany("INSERT OR REPLACE INTO areas VALUES (?,?,?,?,?,?)", area_rows)

    # SubAreas
    cur.execute(
        """
        CREATE TABLE sub_areas (
            id INTEGER PRIMARY KEY,
            nameId TEXT,
            areaId INTEGER,
            raw_json TEXT NOT NULL
        )
        """
    )
    subareas = load("class_SubAreas.json") if (RAW / "class_SubAreas.json").exists() else {}
    sub_rows = []
    for k, v in subareas.items():
        if not isinstance(v, dict):
            continue
        sub_rows.append(
            (
                get(v, "id", default=int(k) if str(k).lstrip("-").isdigit() else None),
                get(v, "nameId"),
                get(v, "areaId"),
                j(v),
            )
        )
    cur.executemany("INSERT OR REPLACE INTO sub_areas VALUES (?,?,?,?)", sub_rows)
    cur.execute("CREATE INDEX idx_sub_areas_areaId ON sub_areas(areaId)")

    # MapPositions
    cur.execute(
        """
        CREATE TABLE map_positions (
            id INTEGER PRIMARY KEY,
            posX INTEGER,
            posY INTEGER,
            subAreaId INTEGER,
            worldMap INTEGER,
            outdoor INTEGER,
            capabilities INTEGER,
            hasPriorityOnWorldmap INTEGER,
            raw_json TEXT NOT NULL
        )
        """
    )
    mpos = load("class_MapPositions.json") if (RAW / "class_MapPositions.json").exists() else {}
    mpos_rows = []
    for k, v in mpos.items():
        if not isinstance(v, dict):
            continue
        mpos_rows.append(
            (
                get(v, "id", default=int(k) if str(k).lstrip("-").isdigit() else None),
                get(v, "posX"),
                get(v, "posY"),
                get(v, "subAreaId"),
                get(v, "worldMap"),
                int(bool(get(v, "outdoor"))) if get(v, "outdoor") is not None else None,
                get(v, "capabilities"),
                int(bool(get(v, "hasPriorityOnWorldmap"))) if get(v, "hasPriorityOnWorldmap") is not None else None,
                j(v),
            )
        )
    cur.executemany("INSERT OR REPLACE INTO map_positions VALUES (?,?,?,?,?,?,?,?,?)", mpos_rows)
    cur.execute("CREATE INDEX idx_map_positions_subAreaId ON map_positions(subAreaId)")
    cur.execute("CREATE INDEX idx_map_positions_pos ON map_positions(posX,posY)")

    # NPCs (available)
    cur.execute(
        """
        CREATE TABLE npcs (
            id INTEGER PRIMARY KEY,
            nameId TEXT,
            gender INTEGER,
            look TEXT,
            actions_json TEXT,
            dialogMessages_json TEXT,
            dialogReplies_json TEXT,
            raw_json TEXT NOT NULL
        )
        """
    )
    npcs = load("class_Npcs.json") if (RAW / "class_Npcs.json").exists() else {}
    npc_rows = []
    for k, v in npcs.items():
        if not isinstance(v, dict):
            continue
        npc_rows.append(
            (
                get(v, "id", default=int(k) if str(k).lstrip("-").isdigit() else None),
                get(v, "nameId"),
                get(v, "gender"),
                get(v, "look"),
                j(get(v, "actions")),
                j(get(v, "dialogMessages")),
                j(get(v, "dialogReplies")),
                j(v),
            )
        )
    cur.executemany("INSERT OR REPLACE INTO npcs VALUES (?,?,?,?,?,?,?,?)", npc_rows)

    # Local maps
    cur.execute(
        """
        CREATE TABLE maps (
            map_id INTEGER PRIMARY KEY,
            source_file TEXT,
            cells_count INTEGER,
            farm_cell_count INTEGER,
            has_midgroundLayer INTEGER,
            topNeighbourId INTEGER,
            bottomNeighbourId INTEGER,
            leftNeighbourId INTEGER,
            rightNeighbourId INTEGER,
            shadowBonusOnEntities INTEGER,
            farm_bit_verified INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    map_rows = []
    map_files = sorted(MAPS.glob("*.json")) if MAPS.exists() else []
    for p in map_files:
        try:
            with p.open("r", encoding="utf-8") as f:
                d = json.load(f)
        except Exception:
            # defensive: skip unreadable
            continue
        if not isinstance(d, dict):
            continue
        cells = d.get("cells") or []
        if not isinstance(cells, list):
            cells = []
        farm = 0
        for c in cells:
            if not isinstance(c, dict):
                continue
            l = c.get("l")
            if isinstance(l, int) and (l & 32):
                farm += 1
        has_mid = 1 if ("midgroundLayer" in d and d.get("midgroundLayer") is not None) else 0
        map_id = d.get("id")
        if map_id is None:
            # fallback from filename
            try:
                map_id = int(p.stem)
            except Exception:
                map_id = None
        map_rows.append(
            (
                map_id,
                str(p.relative_to(ROOT)) if p.is_relative_to(ROOT) else str(p),
                len(cells),
                farm,
                has_mid,
                get(d, "topNeighbourId"),
                get(d, "bottomNeighbourId"),
                get(d, "leftNeighbourId"),
                get(d, "rightNeighbourId"),
                get(d, "shadowBonusOnEntities"),
            )
        )
    cur.executemany(
        "INSERT OR REPLACE INTO maps VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        [r + (0,) for r in map_rows],
    )
    cur.execute("CREATE INDEX idx_maps_farm ON maps(farm_cell_count)")
    cur.execute("CREATE INDEX idx_maps_has_mid ON maps(has_midgroundLayer)")

    meta["areas_count"] = len(area_rows)
    meta["sub_areas_count"] = len(sub_rows)
    meta["map_positions_count"] = len(mpos_rows)
    meta["npcs_count"] = len(npc_rows)
    meta["maps_count"] = len(map_rows)
    meta["maps_farm_gt0"] = sum(1 for r in map_rows if (r[3] or 0) > 0)
    meta["maps_has_midgroundLayer"] = sum(1 for r in map_rows if r[4])
    cur.executemany("INSERT INTO _meta(key,value) VALUES (?,?)", [(k, str(v)) for k, v in meta.items()])

    con.commit()
    con.close()
    print(f"wrote {OUT}")
    for k in ["areas_count","sub_areas_count","map_positions_count","npcs_count","maps_count","maps_farm_gt0","maps_has_midgroundLayer","farm_bit_verified","build"]:
        print(f"{k}={meta[k]}")


if __name__ == "__main__":
    main()
