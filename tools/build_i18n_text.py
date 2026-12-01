#!/usr/bin/env python3
"""Fill text.db numeric i18n strings from /data/text endpoint.

Scans recon/static/raw/class_*.json for referenced numeric IDs (fields ending
with Id/Ids or common text-id fields), fetches them from the Dofus Touch data
endpoint in batches, and stores them in text.db table `text(id, value, lang)`.

Owned by this task: this file only. Does not touch other files except text.db
and recon/static/coverage.md (updated separately by caller/reporting step).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from typing import Any, Iterable

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
RAW_DIR = os.path.join(ROOT, "recon", "static", "raw")
TEXT_DB = os.path.join(ROOT, "text.db")
CONFIG_PATH = os.path.join(ROOT, "recon", "config.login.json")

# Text-like ID keys. We focus on fields that reference i18n text entries,
# not generic object IDs. This keeps API requests targeted.
TEXT_KEY_RE = re.compile(
    r"(nameId|descriptionId|dialogId|messageId|titleId|textId|captionId|sayId|tooltipId|descId|shortNameId|longNameId)$",
    re.IGNORECASE,
)
# Keys that contain text IDs in nested structures (e.g. [[type, textId], ...]).
TEXT_CONTAINER_KEYS = {"dialogMessages", "dialogReplies"}

DEFAULT_LANGS = ["en", "fr", "es", "pt"]
DEFAULT_BATCH = 100
DEFAULT_DELAY = 0.15


def load_config() -> dict:
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def is_text_id_key(key: str) -> bool:
    if key in TEXT_CONTAINER_KEYS:
        return True
    return bool(TEXT_KEY_RE.search(key))


def collect_text_ids_from_value(key: str, value: Any, out: set[int]) -> None:
    """Collect text IDs from a value that is under a text-id key."""
    if isinstance(value, bool):
        return
    if isinstance(value, int):
        if value > 0:
            out.add(value)
        return
    if isinstance(value, str):
        # Some dumps resolve IDs to strings; nothing to fetch.
        return
    if isinstance(value, list):
        # dialogMessages/dialogReplies: [[type, textId], ...]
        if key in TEXT_CONTAINER_KEYS:
            for item in value:
                if isinstance(item, list) and len(item) >= 2 and isinstance(item[1], int) and item[1] > 0:
                    out.add(item[1])
                elif isinstance(item, int) and item > 0:
                    out.add(item)
                elif isinstance(item, dict):
                    # defensive: look for known text fields
                    for kk in ("messageId", "textId", "dialogId", "id"):
                        vv = item.get(kk)
                        if isinstance(vv, int) and vv > 0:
                            out.add(vv)
            return
        for item in value:
            collect_text_ids_from_value(key, item, out)
        return
    if isinstance(value, dict):
        for v in value.values():
            collect_text_ids_from_value(key, v, out)
        return


def collect_ids_from_object(obj: Any, out: set[int]) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            if is_text_id_key(k):
                collect_text_ids_from_value(k, v, out)
            else:
                collect_ids_from_object(v, out)
    elif isinstance(obj, list):
        for item in obj:
            collect_ids_from_object(item, out)


def scan_referenced_ids(raw_dir: str) -> tuple[set[int], dict[str, int]]:
    ids: set[int] = set()
    per_class: dict[str, int] = {}
    for fn in sorted(os.listdir(raw_dir)):
        if not fn.startswith("class_") or not fn.endswith(".json"):
            continue
        path = os.path.join(raw_dir, fn)
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        before = len(ids)
        if isinstance(data, dict):
            for obj in data.values():
                collect_ids_from_object(obj, ids)
        elif isinstance(data, list):
            for obj in data:
                collect_ids_from_object(obj, ids)
        per_class[fn] = len(ids) - before
    return ids, per_class


def post_json(url: str, payload: dict, timeout: float = 30.0) -> Any:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "Mozilla/5.0",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read()
        ct = resp.headers.get("Content-Type", "")
    if not body:
        return None
    # Endpoint may return JSON string or object
    try:
        return json.loads(body.decode("utf-8"))
    except Exception:
        return body.decode("utf-8", "replace")


def fetch_batch(base_url: str, ids: list[int], lang: str, timeout: float = 30.0) -> dict[int, str]:
    url = base_url.rstrip("/") + "/data/text"
    payload = {"ids": ids, "lang": lang}
    try:
        res = post_json(url, payload, timeout=timeout)
    except urllib.error.HTTPError as e:
        # fallback: try individually? no, too slow; report
        print(f"  HTTP {e.code} for batch lang={lang} size={len(ids)}", file=sys.stderr)
        return {}
    except Exception as e:
        print(f"  ERR for batch lang={lang} size={len(ids)}: {e}", file=sys.stderr)
        return {}
    out: dict[int, str] = {}
    if isinstance(res, dict):
        for k, v in res.items():
            try:
                kid = int(k)
            except Exception:
                continue
            if isinstance(v, str):
                out[kid] = v
            elif v is None:
                continue
            else:
                # unexpected shape; stringify
                out[kid] = json.dumps(v, ensure_ascii=False)
    elif isinstance(res, list):
        # unknown shape; try to interpret
        for item in res:
            if isinstance(item, dict):
                # maybe {id:..., text:...} or {id:..., value:...}
                iid = item.get("id")
                val = item.get("text") or item.get("value") or item.get("label")
                if isinstance(iid, int) and isinstance(val, str):
                    out[iid] = val
    elif isinstance(res, str):
        # single-id response? shouldn't happen for ids batch
        if len(ids) == 1:
            out[ids[0]] = res
    return out


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS text(id INTEGER, value TEXT, lang TEXT, PRIMARY KEY(id, lang))"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS text_lang ON text(lang)")
    conn.execute("CREATE INDEX IF NOT EXISTS text_id ON text(id)")
    conn.commit()


def insert_text(conn: sqlite3.Connection, rows: Iterable[tuple[int, str, str]]) -> int:
    cur = conn.cursor()
    cur.executemany(
        "INSERT OR REPLACE INTO text(id, value, lang) VALUES (?, ?, ?)",
        list(rows),
    )
    conn.commit()
    return cur.rowcount if cur.rowcount is not None else 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--langs", default=",".join(DEFAULT_LANGS))
    ap.add_argument("--batch", type=int, default=DEFAULT_BATCH)
    ap.add_argument("--delay", type=float, default=DEFAULT_DELAY)
    ap.add_argument("--limit", type=int, default=0, help="Limit IDs for testing (0=all)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--report", action="store_true", help="Print summary JSON")
    args = ap.parse_args()

    langs = [l.strip() for l in args.langs.split(",") if l.strip()]
    cfg = load_config()
    base_url = cfg.get("dataUrl") or cfg.get("dataURL")
    if not base_url:
        print("dataUrl not found in config", file=sys.stderr)
        return 2

    ids, per_class = scan_referenced_ids(RAW_DIR)
    id_list = sorted(ids)
    if args.limit and args.limit > 0:
        id_list = id_list[: args.limit]

    summary = {
        "base_url": base_url,
        "langs": langs,
        "referenced_ids": len(ids),
        "scanned_ids": len(id_list),
        "batch": args.batch,
        "delay": args.delay,
        "per_class_new_ids": {k: v for k, v in sorted(per_class.items(), key=lambda kv: -kv[1])[:30]},
        "fetched": {},
        "inserted": {},
        "errors": [],
    }

    print(f"Referenced IDs: {len(ids)} (scanning {len(id_list)})")
    print(f"Base URL: {base_url}")
    print(f"Langs: {langs}")

    if args.dry_run:
        if args.report:
            print(json.dumps(summary, ensure_ascii=False))
        return 0

    conn = sqlite3.connect(TEXT_DB)
    ensure_schema(conn)

    for lang in langs:
        fetched = 0
        inserted = 0
        missing = 0
        for i in range(0, len(id_list), args.batch):
            batch = id_list[i:i + args.batch]
            res = fetch_batch(base_url, batch, lang)
            fetched += len(res)
            missing += len(batch) - len(res)
            if res:
                rows = [(tid, val, lang) for tid, val in res.items()]
                insert_text(conn, rows)
                inserted += len(rows)
            if (i // args.batch) % 20 == 0:
                print(f"  [{lang}] {min(i+len(batch),len(id_list))}/{len(id_list)} fetched={fetched}", flush=True)
            if args.delay > 0:
                time.sleep(args.delay)
        summary["fetched"][lang] = fetched
        summary["inserted"][lang] = inserted
        summary["missing_in_response"] = summary.get("missing_in_response", {})
        summary["missing_in_response"][lang] = missing
        print(f"Lang {lang}: fetched={fetched} inserted={inserted} missing={missing}")

    # verify
    cur = conn.cursor()
    cur.execute("SELECT lang, COUNT(*) FROM text GROUP BY lang ORDER BY lang")
    summary["db_counts"] = dict(cur.fetchall())
    cur.execute("SELECT COUNT(DISTINCT id) FROM text")
    summary["db_distinct_ids"] = cur.fetchone()[0]
    conn.close()

    if args.report:
        print("SUMMARY_JSON=" + json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
