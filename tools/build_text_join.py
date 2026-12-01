#!/usr/bin/env python3
"""Build text.db from raw dictionary dumps and emit an unresolved-ref report."""
import json, sqlite3, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "recon/static/raw"
DB = ROOT / "text.db"


def rows(obj):
    if isinstance(obj, dict):
        # /data/dictionary returns {id: "text"} or {id: ...}
        for k, v in obj.items():
            if isinstance(v, dict):
                yield int(k) if str(k).lstrip('-').isdigit() else k, v.get("name") or v.get("text") or json.dumps(v, ensure_ascii=False)
            else:
                yield int(k) if str(k).lstrip('-').isdigit() else k, str(v)
        return
    if isinstance(obj, list):
        for r in obj:
            if isinstance(r, dict):
                rid = r.get("id")
                val = r.get("name") or r.get("text") or r.get("content") or ""
                yield rid, val


def main():
    if not RAW.exists():
        print(f"No raw dir found at {RAW}; nothing to build. Put dictionary_*.json files there and rerun.")
        return
    dict_files = sorted(RAW.glob("dictionary_*.json"))
    if not dict_files:
        print(f"No dictionary_*.json files in {RAW}; nothing to build. Skipping text.db build gracefully.")
        return

    con = sqlite3.connect(DB)
    con.execute("DROP TABLE IF EXISTS text")
    con.execute("CREATE TABLE text(id INTEGER, value TEXT, lang TEXT, PRIMARY KEY(id, lang))")
    con.execute("DROP TABLE IF EXISTS ui_text")
    con.execute("CREATE TABLE ui_text(key TEXT, value TEXT, lang TEXT, PRIMARY KEY(key, lang))")
    numeric_total = 0
    ui_total = 0
    for f in dict_files:
        lang = f.stem.split("_", 1)[1] if "_" in f.stem else "unknown"
        obj = json.loads(f.read_text(errors="replace"))
        for k, v in rows(obj):
            if k is None:
                continue
            try:
                kid = int(k)
                con.execute("INSERT OR REPLACE INTO text VALUES(?,?,?)", (kid, str(v), lang))
                numeric_total += 1
            except Exception:
                con.execute("INSERT OR REPLACE INTO ui_text VALUES(?,?,?)", (str(k), str(v), lang))
                ui_total += 1
    con.execute("CREATE INDEX IF NOT EXISTS text_lang ON text(lang)")
    con.execute("CREATE INDEX IF NOT EXISTS text_id ON text(id)")
    con.execute("CREATE INDEX IF NOT EXISTS ui_text_lang ON ui_text(lang)")
    con.execute("CREATE INDEX IF NOT EXISTS ui_text_key ON ui_text(key)")
    con.commit()
    langs = [r[0] for r in con.execute("SELECT DISTINCT lang FROM text ORDER BY lang").fetchall()]
    ui_langs = [r[0] for r in con.execute("SELECT DISTINCT lang FROM ui_text ORDER BY lang").fetchall()]
    print(f"numeric_strings={numeric_total} langs={langs}, ui_strings={ui_total} ui_langs={ui_langs} -> {DB}")
    if numeric_total == 0 and ui_total == 0:
        print("WARNING: dictionary files were present but produced 0 rows; downstream quest/NPC joins will be null.", file=sys.stderr)
        sys.exit(1)
    if numeric_total == 0:
        print("NOTE: no numeric i18n ids in dictionaries (UI-keyed strings only); numeric nameId joins need /data/text id fetch pass.", file=sys.stderr)


if __name__ == "__main__":
    main()
