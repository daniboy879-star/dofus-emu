#!/usr/bin/env python3
import json
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "recon" / "static" / "raw"
OUT = ROOT / "recon" / "static" / "items.db"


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
        "source": "recon/static/raw/class_*.json",
        "builder": "tools/build_items_db.py",
    }

    # Items
    cur.execute(
        """
        CREATE TABLE items (
            id INTEGER PRIMARY KEY,
            type TEXT,
            nameId TEXT,
            typeId INTEGER,
            level INTEGER,
            iconId INTEGER,
            descriptionId TEXT,
            price INTEGER,
            realWeight INTEGER,
            exchangeable INTEGER,
            etheral INTEGER,
            cursed INTEGER,
            usable INTEGER,
            targetable INTEGER,
            itemSetIds_json TEXT,
            recipeIds_json TEXT,
            possibleEffects_json TEXT,
            criteria TEXT,
            raw_json TEXT NOT NULL
        )
        """
    )
    items = load("class_Items.json")
    item_rows = []
    for k, v in items.items():
        if not isinstance(v, dict):
            continue
        item_rows.append(
            (
                get(v, "id", default=int(k) if str(k).lstrip("-").isdigit() else None),
                get(v, "_type"),
                get(v, "nameId"),
                get(v, "typeId"),
                get(v, "level"),
                get(v, "iconId"),
                get(v, "descriptionId"),
                get(v, "price"),
                get(v, "realWeight"),
                int(bool(get(v, "exchangeable"))) if get(v, "exchangeable") is not None else None,
                int(bool(get(v, "etheral"))) if get(v, "etheral") is not None else None,
                int(bool(get(v, "cursed"))) if get(v, "cursed") is not None else None,
                int(bool(get(v, "usable"))) if get(v, "usable") is not None else None,
                int(bool(get(v, "targetable"))) if get(v, "targetable") is not None else None,
                j(get(v, "itemSetIds")),
                j(get(v, "recipeIds")),
                j(get(v, "possibleEffects")),
                get(v, "criteria"),
                j(v),
            )
        )
    cur.executemany(
        "INSERT OR REPLACE INTO items VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        item_rows,
    )
    cur.execute("CREATE INDEX idx_items_typeId ON items(typeId)")
    cur.execute("CREATE INDEX idx_items_level ON items(level)")
    cur.execute("CREATE INDEX idx_items_nameId ON items(nameId)")

    # ItemTypes
    cur.execute(
        """
        CREATE TABLE item_types (
            id INTEGER PRIMARY KEY,
            nameId TEXT,
            superTypeId INTEGER,
            plural INTEGER,
            gender INTEGER,
            rawZone TEXT,
            needUseConfirm INTEGER,
            isLootBlockedOnHero INTEGER,
            raw_json TEXT NOT NULL
        )
        """
    )
    types = load("class_ItemTypes.json")
    type_rows = []
    for k, v in types.items():
        if not isinstance(v, dict):
            continue
        type_rows.append(
            (
                get(v, "id", default=int(k) if str(k).lstrip("-").isdigit() else None),
                get(v, "nameId"),
                get(v, "superTypeId"),
                int(bool(get(v, "plural"))) if get(v, "plural") is not None else None,
                get(v, "gender"),
                get(v, "rawZone"),
                int(bool(get(v, "needUseConfirm"))) if get(v, "needUseConfirm") is not None else None,
                int(bool(get(v, "isLootBlockedOnHero"))) if get(v, "isLootBlockedOnHero") is not None else None,
                j(v),
            )
        )
    cur.executemany("INSERT OR REPLACE INTO item_types VALUES (?,?,?,?,?,?,?,?,?)", type_rows)

    # ItemSets
    cur.execute(
        """
        CREATE TABLE item_sets (
            id INTEGER PRIMARY KEY,
            nameId TEXT,
            items_json TEXT,
            bonusIsSecret INTEGER,
            effects_json TEXT,
            raw_json TEXT NOT NULL
        )
        """
    )
    sets = load("class_ItemSets.json")
    set_rows = []
    for k, v in sets.items():
        if not isinstance(v, dict):
            continue
        set_rows.append(
            (
                get(v, "id", default=int(k) if str(k).lstrip("-").isdigit() else None),
                get(v, "nameId"),
                j(get(v, "items")),
                int(bool(get(v, "bonusIsSecret"))) if get(v, "bonusIsSecret") is not None else None,
                j(get(v, "effects")),
                j(v),
            )
        )
    cur.executemany("INSERT OR REPLACE INTO item_sets VALUES (?,?,?,?,?,?)", set_rows)

    # Effects
    cur.execute(
        """
        CREATE TABLE effects (
            id INTEGER PRIMARY KEY,
            descriptionId TEXT,
            iconId INTEGER,
            characteristic INTEGER,
            category INTEGER,
            operator TEXT,
            showInTooltip INTEGER,
            useDice INTEGER,
            active INTEGER,
            bonusType INTEGER,
            raw_json TEXT NOT NULL
        )
        """
    )
    effects = load("class_Effects.json")
    eff_rows = []
    for k, v in effects.items():
        if not isinstance(v, dict):
            continue
        eff_rows.append(
            (
                get(v, "id", default=int(k) if str(k).lstrip("-").isdigit() else None),
                get(v, "descriptionId"),
                get(v, "iconId"),
                get(v, "characteristic"),
                get(v, "category"),
                get(v, "operator"),
                int(bool(get(v, "showInTooltip"))) if get(v, "showInTooltip") is not None else None,
                int(bool(get(v, "useDice"))) if get(v, "useDice") is not None else None,
                int(bool(get(v, "active"))) if get(v, "active") is not None else None,
                get(v, "bonusType"),
                j(v),
            )
        )
    cur.executemany("INSERT OR REPLACE INTO effects VALUES (?,?,?,?,?,?,?,?,?,?,?)", eff_rows)

    # Recipes (present)
    cur.execute(
        """
        CREATE TABLE recipes (
            resultId INTEGER PRIMARY KEY,
            resultLevel INTEGER,
            jobId INTEGER,
            jobName TEXT,
            ingredientIds_json TEXT,
            quantities_json TEXT,
            raw_json TEXT NOT NULL
        )
        """
    )
    recipes = load("class_Recipes.json")
    rec_rows = []
    for k, v in recipes.items():
        if not isinstance(v, dict):
            continue
        rec_rows.append(
            (
                get(v, "resultId", default=int(k) if str(k).lstrip("-").isdigit() else None),
                get(v, "resultLevel"),
                get(v, "jobId"),
                get(v, "jobName"),
                j(get(v, "ingredientIds")),
                j(get(v, "quantities")),
                j(v),
            )
        )
    cur.executemany("INSERT OR REPLACE INTO recipes VALUES (?,?,?,?,?,?,?)", rec_rows)
    cur.execute("CREATE INDEX idx_recipes_jobId ON recipes(jobId)")

    meta["items_count"] = len(item_rows)
    meta["item_types_count"] = len(type_rows)
    meta["item_sets_count"] = len(set_rows)
    meta["effects_count"] = len(eff_rows)
    meta["recipes_count"] = len(rec_rows)
    cur.executemany("INSERT INTO _meta(key,value) VALUES (?,?)", [(k, str(v)) for k, v in meta.items()])

    con.commit()
    con.close()
    print(f"wrote {OUT}")
    for k in ["items_count","item_types_count","item_sets_count","effects_count","recipes_count"]:
        print(f"{k}={meta[k]}")


if __name__ == "__main__":
    main()
