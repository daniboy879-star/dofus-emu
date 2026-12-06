#!/usr/bin/env python3
"""Build the compact static alias index the live agent reads when the store is absent.

Why this exists
---------------
`data/knowledge/dofus_knowledge.sqlite` is a 44 MB build artifact. On an install
that has not run `python -m knowledge.build`, `agent.knowledge_context` used to
return no `knowledge` block at all, so the planner saw nothing for every
objective. The client, however, ships its own static tables (`recon/static/*.db`)
and the repo already caches the DofusDB catalogue (`data/cache/*.json`). This
tool folds both into one small JSON index with a fixed shape:

    quests       quest_id   -> names, level band, ordered steps
    objectives   objective  -> quest, step index, type, text (fr/en), map, params
    entities     kind:id    -> {"fr": ..., "en": ...} for `{kind,id}` placeholders

Sources, in precedence order for any single field:

1. `data/cache/quests_full.json`  - catalogue text in five languages (1,976 quests)
2. `recon/static/quest.db`        - the client's own tables, newer and wider
                                    (3,552 quests, 16,353 objective ids)
3. `data/cache/{monsters,items,npcs,achievements}_full.json` - entity names
4. `text.db` (repo root)          - nameId indirection for rows only in quest.db

A quest present in both sources keeps the catalogue's text and the client's
structure: the catalogue is the only source with prose, the client is the only
source that knows the quest still exists. Neither is allowed to invent the other.

Usage
-----
    python tools/build_static_alias_index.py            # write the index
    python tools/build_static_alias_index.py --check    # measure, do not write
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

NET = Path(__file__).resolve().parents[1]
REPO = NET.parent
CACHE = NET / "data" / "cache"
DEFAULT_OUT = NET / "data" / "knowledge" / "static_alias_index.json"
KB_COVERAGE = NET / "data" / "kb_coverage.json"

LANGS = ("fr", "en")
SCHEMA = 1
BUDGET_BYTES = 5 * 1024 * 1024

_PLACEHOLDER = re.compile(r"\{([a-zA-Z_]+)\s*,\s*(\d+)\}")

# Column order of a packed objective row. `knowledge/alias_index.py` decodes it
# back into the same dict `CanonicalStore.objective()` returns; changing this
# list is a schema change and must bump SCHEMA.
OBJECTIVE_COLUMNS = (
    "quest_id", "step_index", "objective_index", "type_id", "map_id",
    "coords", "params", "text_fr", "text_en",
)


# --------------------------------------------------------------------------- io

def _load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _connect(path: Path) -> sqlite3.Connection:
    # `immutable=1` keeps a read-only build from leaving -wal/-shm side files in
    # `recon/static/`, which is tracked.
    return sqlite3.connect("file:%s?mode=ro&immutable=1" % path, uri=True)


def _names(value: Any) -> Dict[str, str]:
    """Keep only the languages the index promises, dropping empties."""
    if not isinstance(value, dict):
        return {}
    return {lang: str(value[lang]) for lang in LANGS
            if isinstance(value.get(lang), str) and value[lang].strip()}


def _source_record(path: Path) -> Dict[str, Any]:
    try:
        stat = path.stat()
    except OSError:
        return {"path": str(path), "present": False}
    return {
        "path": str(path.relative_to(REPO)) if path.is_relative_to(REPO) else str(path),
        "present": True,
        "bytes": stat.st_size,
        "mtime": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(stat.st_mtime)),
    }


# ------------------------------------------------------------------- catalogue

def _from_catalogue(payload: Any,
                    quests: Dict[str, Any],
                    objectives: Dict[str, Any]) -> int:
    """Catalogue rows: the only source of prose. Returns objectives added."""
    if not isinstance(payload, list):
        return 0
    added = 0
    for quest in payload:
        if not isinstance(quest, dict):
            continue
        try:
            qid = int(quest.get("id"))
        except (TypeError, ValueError):
            continue
        steps_out: List[Dict[str, Any]] = []
        for step_index, step in enumerate(quest.get("steps") or []):
            if not isinstance(step, dict):
                continue
            try:
                sid = int(step.get("id"))
            except (TypeError, ValueError):
                continue
            objective_ids: List[int] = []
            for objective_index, obj in enumerate(step.get("objectives") or []):
                if not isinstance(obj, dict):
                    continue
                try:
                    oid = int(obj.get("id"))
                except (TypeError, ValueError):
                    continue
                if str(oid) in objectives:
                    # Already placed by an earlier quest: objective ids are unique
                    # in both sources, so this is a duplicate, not a second owner.
                    objective_ids.append(oid)
                    continue
                params = obj.get("params")
                if isinstance(params, dict):
                    params = [params[key] for key in sorted(params)]
                objectives[str(oid)] = {
                    "quest_id": qid,
                    "step_index": step_index,
                    "objective_index": objective_index,
                    "type_id": obj.get("type_id"),
                    "text": _names(obj.get("text")),
                    "map_id": obj.get("map_id"),
                    "coords": obj.get("coords"),
                    "params": params if isinstance(params, list) else None,
                }
                objective_ids.append(oid)
                added += 1
            steps_out.append({
                "step_index": step_index,
                "step_id": sid,
                "name": _names(step.get("name")),
                "description": _names(step.get("description")),
                "optimal_level": step.get("optimal_level"),
                "objective_ids": objective_ids,
            })
        quests[str(qid)] = {
            "name": _names(quest.get("name")),
            "level_min": quest.get("level_min"),
            "level_max": quest.get("level_max"),
            "category_id": quest.get("category_id"),
            "is_dungeon": bool(quest.get("is_dungeon")),
            "is_event": bool(quest.get("is_event")),
            "is_party": bool(quest.get("is_party")),
            "start": quest.get("start_position"),
            "steps": steps_out,
        }
    return added


def _ref_names(value: Any, text: Dict[int, Dict[str, str]]) -> Dict[str, str]:
    """Resolve a `nameId` column that is sometimes an id and sometimes prose.

    The client's `quests` table stores either a text id or, for rows whose name
    was patched client-side, the name itself ("Divine Protection" was the first
    one hit). Both are literal client data; neither is inferred.
    """
    if isinstance(value, str) and value.strip() and not value.strip().isdigit():
        return {"fr": value, "en": value}
    try:
        text_id = int(value or 0)
    except (TypeError, ValueError):
        return {}
    return dict(text.get(text_id, {}))


def _text_table(conn: sqlite3.Connection) -> Dict[int, Dict[str, str]]:
    out: Dict[int, Dict[str, str]] = {}
    for text_id, value, lang in conn.execute(
            "SELECT id, value, lang FROM text WHERE lang IN (?, ?)", LANGS):
        row = out.setdefault(int(text_id), {})
        if isinstance(value, str) and value.strip():
            row[str(lang)] = value
    return out


def _from_client_db(path: Path,
                    quests: Dict[str, Any],
                    objectives: Dict[str, Any],
                    text: Dict[int, Dict[str, str]]) -> Tuple[int, int]:
    """Client rows: newer and wider, but no prose. Returns (quests, objectives) added."""
    if not path.is_file():
        return 0, 0
    q_added = o_added = 0
    with _connect(path) as conn:
        step_owner: Dict[int, Tuple[int, Any]] = {}
        for sid, qid, name_id in conn.execute(
                "SELECT id, questId, nameId FROM quest_steps"):
            try:
                step_owner[int(sid)] = (int(qid), name_id)
            except (TypeError, ValueError):
                continue
        for quest_id, name_id, category_id, step_ids_json in conn.execute(
                "SELECT id, nameId, categoryId, stepIds_json FROM quests"):
            qid = int(quest_id)
            if str(qid) in quests:
                continue
            try:
                ordered = json.loads(step_ids_json or "[]")
            except ValueError:
                ordered = []
            steps_out: List[Dict[str, Any]] = []
            for step_index, sid in enumerate(ordered):
                try:
                    sid = int(sid)
                except (TypeError, ValueError):
                    continue
                owner = step_owner.get(sid)
                steps_out.append({
                    "step_index": step_index,
                    "step_id": sid,
                    "name": _ref_names(owner[1], text) if owner else {},
                    "description": {},
                    "optimal_level": None,
                    "objective_ids": [],
                })
            quests[str(qid)] = {
                "name": _ref_names(name_id, text),
                "level_min": None,
                "level_max": None,
                "category_id": category_id,
                "is_dungeon": False,
                "is_event": False,
                "is_party": False,
                "start": None,
                "steps": steps_out,
            }
            q_added += 1

        by_step = {step["step_id"]: step for quest in quests.values()
                   for step in quest["steps"]}
        for oid, sid, type_id, npc_id, map_id, params_json in conn.execute(
                "SELECT objective_id, step_id, type_id, npc_id, map_id, "
                "parameters_json FROM quest_objectives"):
            oid = int(oid)
            if str(oid) in objectives:
                continue
            owner = step_owner.get(int(sid)) if sid is not None else None
            quest_id, _ = owner if owner else (None, 0)
            try:
                params = json.loads(params_json or "[]")
            except ValueError:
                params = []
            if not isinstance(params, list):
                params = []
            if npc_id and not params:
                params = [int(npc_id)]
            step = by_step.get(int(sid)) if sid is not None else None
            objectives[str(oid)] = {
                "quest_id": quest_id,
                "step_index": step["step_index"] if step else None,
                "objective_index": len(step["objective_ids"]) if step else None,
                "type_id": type_id,
                "text": {},
                "map_id": map_id,
                "coords": None,
                "params": params or None,
            }
            if step is not None:
                step["objective_ids"].append(oid)
            o_added += 1
    return q_added, o_added


# --------------------------------------------------------------------- entities

def _entity_names(payload: Any) -> Dict[int, Dict[str, str]]:
    out: Dict[int, Dict[str, str]] = {}
    if not isinstance(payload, list):
        return out
    for row in payload:
        if not isinstance(row, dict):
            continue
        try:
            entity_id = int(row.get("id"))
        except (TypeError, ValueError):
            continue
        if "name" in row:
            names = _names(row.get("name"))
        else:  # monsters carry flat name_fr/name_en columns
            names = {lang: row["name_" + lang] for lang in LANGS
                     if isinstance(row.get("name_" + lang), str)}
        if names:
            out[entity_id] = names
    return out


def _map_labels(path: Path) -> Dict[int, Dict[str, str]]:
    out: Dict[int, Dict[str, str]] = {}
    if not path.is_file():
        return out
    with _connect(path) as conn:
        for map_id, x, y in conn.execute("SELECT id, posX, posY FROM map_positions"):
            if x is None or y is None:
                continue
            out[int(map_id)] = {"fr": "carte (%d, %d)" % (x, y),
                                "en": "map (%d, %d)" % (x, y)}
    return out


def _named_entities(path: Path, table: str) -> Dict[int, Dict[str, str]]:
    """`(kind_id, name_id)` tables resolved through the text table later."""
    out: Dict[int, int] = {}
    if not path.is_file():
        return {}
    with _connect(path) as conn:
        for entity_id, name_id in conn.execute(
                "SELECT id, nameId FROM %s" % table):
            try:
                out[int(entity_id)] = int(name_id or 0)
            except (TypeError, ValueError):
                continue
    return out


def _resolve_entities(needed: Set[Tuple[str, int]],
                      quests: Dict[str, Any],
                      text: Dict[int, Dict[str, str]]) -> Dict[str, Dict[str, str]]:
    out: Dict[str, Dict[str, str]] = {}

    def put(kind: str, table: Dict[int, Dict[str, str]]) -> None:
        for entity_id, names in table.items():
            if (kind, entity_id) in needed and names:
                out["%s:%d" % (kind, entity_id)] = names

    put("monster", _entity_names(_load_json(CACHE / "monsters_full.json")))
    put("item", _entity_names(_load_json(CACHE / "items_full.json")))
    put("npc", _entity_names(_load_json(CACHE / "npcs_full.json")))
    put("achievement", _entity_names(_load_json(CACHE / "achievements_full.json")))
    put("map", _map_labels(REPO / "recon" / "static" / "world.db"))

    # Quest names are already in the index; reuse them instead of a second load.
    for quest_id, quest in quests.items():
        try:
            key = int(quest_id)
        except (TypeError, ValueError):
            continue
        if ("quest", key) in needed and quest.get("name"):
            out["quest:%d" % key] = quest["name"]

    for kind, table in (("subarea", "sub_areas"), ("area", "areas")):
        ids = _named_entities(REPO / "recon" / "static" / "world.db", table)
        for entity_id, name_id in ids.items():
            if (kind, entity_id) in needed and text.get(name_id):
                out["%s:%d" % (kind, entity_id)] = dict(text[name_id])
    return out


# ------------------------------------------------------------------------ build

def build() -> Dict[str, Any]:
    quests: Dict[str, Any] = {}
    objectives: Dict[str, Any] = {}

    catalogue = _load_json(CACHE / "quests_full.json")
    _from_catalogue(catalogue, quests, objectives)

    text: Dict[int, Dict[str, str]] = {}
    text_db = REPO / "text.db"
    if text_db.is_file():
        with _connect(text_db) as conn:
            text = _text_table(conn)

    q_added, o_added = _from_client_db(REPO / "recon" / "static" / "quest.db",
                                       quests, objectives, text)

    needed: Set[Tuple[str, int]] = set()
    for row in objectives.values():
        for value in (row.get("text") or {}).values():
            for match in _PLACEHOLDER.finditer(value):
                needed.add((match.group(1).lower(), int(match.group(2))))
    entities = _resolve_entities(needed, quests, text)
    by_kind: Dict[str, int] = {}
    resolved_kind: Dict[str, int] = {}
    for kind, _ in needed:
        by_kind[kind] = by_kind.get(kind, 0) + 1
    for key in entities:
        kind = key.split(":", 1)[0]
        resolved_kind[kind] = resolved_kind.get(kind, 0) + 1

    # Objective rows are the bulk of the file and every one of them repeats the
    # same eight keys. Packing them as columns costs a documented header and
    # saves ~1.1 MB of key names; `StaticAliasIndex` decodes them back into the
    # store's dict shape on load, so nothing downstream sees the difference.
    packed = {
        oid: [row.get("quest_id"), row.get("step_index"), row.get("objective_index"),
              row.get("type_id"), row.get("map_id"), row.get("coords"),
              row.get("params"), (row.get("text") or {}).get("fr"),
              (row.get("text") or {}).get("en")]
        for oid, row in objectives.items()
    }

    payload: Dict[str, Any] = {
        "schema": SCHEMA,
        "built_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "sources": {
            "catalogue": _source_record(CACHE / "quests_full.json"),
            "client_quests": _source_record(REPO / "recon" / "static" / "quest.db"),
            "client_world": _source_record(REPO / "recon" / "static" / "world.db"),
            "text": _source_record(text_db),
            "monsters": _source_record(CACHE / "monsters_full.json"),
            "items": _source_record(CACHE / "items_full.json"),
            "npcs": _source_record(CACHE / "npcs_full.json"),
            "achievements": _source_record(CACHE / "achievements_full.json"),
        },
        "counts": {
            "quests": len(quests),
            "quests_from_client_only": q_added,
            "objectives": len(objectives),
            "objectives_from_client_only": o_added,
            "objectives_with_text": sum(1 for row in objectives.values()
                                        if row.get("text")),
            "placeholders": len(needed),
            "placeholders_by_kind": by_kind,
            "entities": len(entities),
            "entities_by_kind": resolved_kind,
        },
        "objective_columns": list(OBJECTIVE_COLUMNS),
        "quests": quests,
        "objectives": packed,
        "entities": entities,
    }
    payload["counts"]["manifest_bytes"] = len(
        json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8"))
    return payload


def _coverage(payload: Dict[str, Any]) -> Dict[str, Any]:
    """What the index does and does not name from `kb_coverage.json`.

    Reported as two numbers on purpose. `now_named` is what this index fixed;
    `absent_from_text` is what no local source can fix, because the pointer is a
    text id that `text.db` never captured. Collapsing them would let a missing
    i18n dump look like a bug in the resolver.
    """
    coverage = _load_json(KB_COVERAGE)
    if not isinstance(coverage, dict):
        return {"available": False}
    entities = payload.get("entities") or {}
    known_text: Set[int] = set()
    text_db = REPO / "text.db"
    if text_db.is_file():
        with _connect(text_db) as conn:
            known_text = {int(row[0]) for row in
                          conn.execute("SELECT DISTINCT id FROM text")}
    total = named = absent = 0
    kinds: Dict[str, int] = {}
    for row in coverage.get("rows") or []:
        resolved = row.get("pointers_resolved") or {}
        for pointer in row.get("pointers") or []:
            if resolved.get(str(pointer)):
                continue
            total += 1
            try:
                pointer_id = int(pointer)
            except (TypeError, ValueError):
                continue
            hit = None
            for key in entities:
                if key.endswith(":%d" % pointer_id):
                    hit = key
                    break
            if hit:
                named += 1
                kind = hit.split(":", 1)[0]
                kinds[kind] = kinds.get(kind, 0) + 1
            elif pointer_id not in known_text:
                absent += 1
    return {"available": True, "unresolved_pointers": total,
            "now_named": named, "absent_from_local_text": absent,
            "by_kind": kinds}


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--check", action="store_true",
                        help="measure and report, but do not write")
    parser.add_argument("--budget-mb", type=float, default=BUDGET_BYTES / 1024 / 1024)
    args = parser.parse_args(argv)

    payload = build()
    body = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")
    size_mb = len(body) / 1024 / 1024
    counts = payload["counts"]
    print("quests      %6d  (client-only %d)" % (counts["quests"],
                                                counts["quests_from_client_only"]))
    print("objectives  %6d  (client-only %d, with text %d)"
          % (counts["objectives"], counts["objectives_from_client_only"],
             counts["objectives_with_text"]))
    print("entities    %6d  (placeholders %d)" % (counts["entities"],
                                                 counts["placeholders"]))
    for kind, total in sorted(counts["placeholders_by_kind"].items()):
        done = counts["entities_by_kind"].get(kind, 0)
        print("  %-11s %5d / %5d  (%.0f%%)"
              % (kind, done, total, 100.0 * done / total if total else 0.0))
    print("size        %6.2f MB  (budget %.2f MB)" % (size_mb, args.budget_mb))
    cov = _coverage(payload)
    if cov.get("available"):
        print("kb_coverage unresolved pointers %d -> named %d, absent from local "
              "text %d %s" % (cov["unresolved_pointers"], cov["now_named"],
                              cov["absent_from_local_text"], cov["by_kind"]))

    if size_mb > args.budget_mb:
        print("OVER BUDGET: %.2f MB > %.2f MB" % (size_mb, args.budget_mb),
              file=sys.stderr)
        return 1
    if args.check:
        print("check only; nothing written")
        return 0
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_bytes(body)
    print("wrote %s" % args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
