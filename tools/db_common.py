#!/usr/bin/env python3
"""Shared helpers for recon/static SQLite builders."""

import json
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "recon" / "static" / "raw"


def load_json(name):
    with (RAW / name).open("r", encoding="utf-8") as f:
        return json.load(f)


def j(v):
    return json.dumps(v, ensure_ascii=False, separators=(",", ":")) if v is not None else None


def get(d, *keys, default=None):
    for k in keys:
        if isinstance(d, dict) and k in d:
            return d[k]
    return default


def row_id(value, key):
    if value is not None:
        return value
    return int(key) if str(key).lstrip("-").isdigit() else None


def ibool(value):
    return int(bool(value)) if value is not None else None


def dict_rows(data):
    for k, v in data.items():
        if isinstance(v, dict):
            yield k, v


def open_db(out_path):
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if out_path.exists():
        out_path.unlink()
    con = sqlite3.connect(str(out_path))
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    return con


def write_meta(cur, meta):
    cur.execute("CREATE TABLE _meta(key TEXT PRIMARY KEY, value TEXT)")
    cur.executemany(
        "INSERT INTO _meta(key,value) VALUES (?,?)",
        [(k, str(v)) for k, v in meta.items()],
    )
