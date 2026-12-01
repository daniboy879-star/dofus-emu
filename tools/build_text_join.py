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
    total = 0
    for f in dict_files:
        lang = f.stem.split("_", 1)[1] if "_" in f.stem else "unknown"
        obj = json.loads(f.read_text(errors="replace"))
        for k, v in rows(obj):
            if k is None:
                continue
            try:
                kid = int(k)
            except Exception:
                continue
            con.execute("INSERT OR REPLACE INTO text VALUES(?,?,?)", (kid, str(v), lang))
            total += 1
    con.execute("CREATE INDEX IF NOT EXISTS text_lang ON text(lang)")
    con.execute("CREATE INDEX IF NOT EXISTS text_id ON text(id)")
    con.commit()
    langs = [r[0] for r in con.execute("SELECT DISTINCT lang FROM text ORDER BY lang").fetchall()]
    print(f"{total} strings, langs={langs} -> {DB}")
    if total == 0:
        print("WARNING: dictionary files were present but produced 0 text rows; downstream quest/NPC joins will be null.", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
