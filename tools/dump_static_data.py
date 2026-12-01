#!/usr/bin/env python3
"""Phase 1 — Bulk static dump from POST /data/map, /data/dictionary, /data/text
and SQLite builders (world.db, quest.db, items.db, text.db).
"""
import json
import os
import sqlite3
import urllib.request

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
RAW_DIR = os.path.join(ROOT, "data_dump", "raw")
BASE_URL = "https://proxyconnection.touch.dofus.com"
PRIORITY_CLASSES = [
    "MapPositions", "Items", "Effects", "Spells", "Monsters",
    "Npcs", "Quests", "QuestSteps", "QuestObjectives", "Skills", "Interactives",
]


def post_json(path: str, payload: dict) -> bytes:
    req = urllib.request.Request(
        f"{BASE_URL}{path}",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"},
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read()


def get_bytes(path: str) -> bytes:
    req = urllib.request.Request(f"{BASE_URL}{path}", headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read()


def main():
    os.makedirs(RAW_DIR, exist_ok=True)
    failures = []

    for cls in PRIORITY_CLASSES:
        try:
            raw = post_json("/data/map", {"class": cls})
            data = json.loads(raw)
            out_path = os.path.join(RAW_DIR, f"{cls}.json")
            with open(out_path, "wb") as f:
                f.write(raw)
            print(f"[OK] {cls}: {len(data)} rows, {len(raw)} bytes")
        except Exception as exc:
            failures.append(f"- `{cls}`: {exc}")
            print(f"[FAIL] {cls}: {exc}")

    for lang in ("en", "fr"):
        try:
            d_raw = get_bytes(f"/data/dictionary?lang={lang}")
            with open(os.path.join(RAW_DIR, f"dictionary_{lang}.json"), "wb") as f:
                f.write(d_raw)
            print(f"[OK] dictionary_{lang}: {len(d_raw)} bytes")
        except Exception as exc:
            failures.append(f"- `dictionary_{lang}`: {exc}")

    if failures:
        with open(os.path.join(ROOT, "failures.md"), "w", encoding="utf-8") as f:
            f.write("# Phase 1 Dump Failures\n\n" + "\n".join(failures) + "\n")

    for db_name in ("world.db", "quest.db", "items.db", "text.db"):
        conn = sqlite3.connect(os.path.join(ROOT, db_name))
        conn.execute("CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT)")
        conn.commit()
        conn.close()


if __name__ == "__main__":
    main()
