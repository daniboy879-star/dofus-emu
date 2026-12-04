#!/usr/bin/env python3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from db_common import ROOT, RAW, load_json, j, get, row_id, ibool, dict_rows, open_db, write_meta

OUT = ROOT / "recon" / "static" / "items.db"


def main():
    con = open_db(OUT)
    cur = con.cursor()
    meta = {"source": "recon/static/raw/class_*.json", "builder": "tools/build_items_db.py"}

    cur.execute("""
        CREATE TABLE items (
            id INTEGER PRIMARY KEY, type TEXT, nameId TEXT, typeId INTEGER, level INTEGER,
            iconId INTEGER, descriptionId TEXT, price INTEGER, realWeight INTEGER,
            exchangeable INTEGER, etheral INTEGER, cursed INTEGER, usable INTEGER, targetable INTEGER,
            itemSetIds_json TEXT, recipeIds_json TEXT, possibleEffects_json TEXT, criteria TEXT, raw_json TEXT NOT NULL
        )
    """)
    item_rows = [(
        row_id(get(v, "id"), k), get(v, "_type"), get(v, "nameId"), get(v, "typeId"), get(v, "level"),
        get(v, "iconId"), get(v, "descriptionId"), get(v, "price"), get(v, "realWeight"),
        ibool(get(v, "exchangeable")), ibool(get(v, "etheral")), ibool(get(v, "cursed")),
        ibool(get(v, "usable")), ibool(get(v, "targetable")),
        j(get(v, "itemSetIds")), j(get(v, "recipeIds")), j(get(v, "possibleEffects")), get(v, "criteria"), j(v),
    ) for k, v in dict_rows(load_json("class_Items.json"))]
    cur.executemany("INSERT OR REPLACE INTO items VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", item_rows)
    cur.execute("CREATE INDEX idx_items_typeId ON items(typeId)")
    cur.execute("CREATE INDEX idx_items_level ON items(level)")
    cur.execute("CREATE INDEX idx_items_nameId ON items(nameId)")

    cur.execute("""
        CREATE TABLE item_types (
            id INTEGER PRIMARY KEY, nameId TEXT, superTypeId INTEGER, plural INTEGER, gender INTEGER,
            rawZone TEXT, needUseConfirm INTEGER, isLootBlockedOnHero INTEGER, raw_json TEXT NOT NULL
        )
    """)
    type_rows = [(
        row_id(get(v, "id"), k), get(v, "nameId"), get(v, "superTypeId"), ibool(get(v, "plural")),
        get(v, "gender"), get(v, "rawZone"), ibool(get(v, "needUseConfirm")), ibool(get(v, "isLootBlockedOnHero")), j(v),
    ) for k, v in dict_rows(load_json("class_ItemTypes.json"))]
    cur.executemany("INSERT OR REPLACE INTO item_types VALUES (?,?,?,?,?,?,?,?,?)", type_rows)

    cur.execute("""
        CREATE TABLE item_sets (
            id INTEGER PRIMARY KEY, nameId TEXT, items_json TEXT, bonusIsSecret INTEGER, effects_json TEXT, raw_json TEXT NOT NULL
        )
    """)
    set_rows = [(
        row_id(get(v, "id"), k), get(v, "nameId"), j(get(v, "items")), ibool(get(v, "bonusIsSecret")), j(get(v, "effects")), j(v),
    ) for k, v in dict_rows(load_json("class_ItemSets.json"))]
    cur.executemany("INSERT OR REPLACE INTO item_sets VALUES (?,?,?,?,?,?)", set_rows)

    cur.execute("""
        CREATE TABLE effects (
            id INTEGER PRIMARY KEY, descriptionId TEXT, iconId INTEGER, characteristic INTEGER, category INTEGER,
            operator TEXT, showInTooltip INTEGER, useDice INTEGER, active INTEGER, bonusType INTEGER, raw_json TEXT NOT NULL
        )
    """)
    eff_rows = [(
        row_id(get(v, "id"), k), get(v, "descriptionId"), get(v, "iconId"), get(v, "characteristic"), get(v, "category"),
        get(v, "operator"), ibool(get(v, "showInTooltip")), ibool(get(v, "useDice")), ibool(get(v, "active")), get(v, "bonusType"), j(v),
    ) for k, v in dict_rows(load_json("class_Effects.json"))]
    cur.executemany("INSERT OR REPLACE INTO effects VALUES (?,?,?,?,?,?,?,?,?,?,?)", eff_rows)

    cur.execute("""
        CREATE TABLE recipes (
            resultId INTEGER PRIMARY KEY, resultLevel INTEGER, jobId INTEGER, jobName TEXT,
            ingredientIds_json TEXT, quantities_json TEXT, raw_json TEXT NOT NULL
        )
    """)
    rec_rows = [(
        row_id(get(v, "resultId"), k), get(v, "resultLevel"), get(v, "jobId"), get(v, "jobName"),
        j(get(v, "ingredientIds")), j(get(v, "quantities")), j(v),
    ) for k, v in dict_rows(load_json("class_Recipes.json"))]
    cur.executemany("INSERT OR REPLACE INTO recipes VALUES (?,?,?,?,?,?,?)", rec_rows)
    cur.execute("CREATE INDEX idx_recipes_jobId ON recipes(jobId)")

    meta.update({
        "items_count": len(item_rows), "item_types_count": len(type_rows), "item_sets_count": len(set_rows),
        "effects_count": len(eff_rows), "recipes_count": len(rec_rows),
    })
    write_meta(cur, meta)
    con.commit()
    con.close()
    print(f"wrote {OUT}")
    for k in ["items_count", "item_types_count", "item_sets_count", "effects_count", "recipes_count"]:
        print(f"{k}={meta[k]}")


if __name__ == "__main__":
    main()
