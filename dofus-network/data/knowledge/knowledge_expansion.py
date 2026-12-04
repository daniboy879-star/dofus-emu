#!/usr/bin/env python3
"""Merge learned facts into an expanded knowledge-base snapshot.

Reads ``data/knowledge/learned_facts.jsonl``, loads the existing KB from
``data/kb/dofus_kb.npz``, and writes ``data/kb/dofus_kb_expanded.npz``
containing every original array plus the learned facts as new arrays.

Copy-pasteable::

    python data/knowledge/knowledge_expansion.py

Standard library + numpy only.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import sys
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parent.parent.parent
KB_NPZ = REPO / "data" / "kb" / "dofus_kb.npz"
KB_NAMES = REPO / "data" / "kb" / "dofus_names.bin"
LEARNED_JSONL = REPO / "data" / "knowledge" / "learned_facts.jsonl"
EXPANDED_NPZ = REPO / "data" / "kb" / "dofus_kb_expanded.npz"

NAME_SEP = "\x1f"
LANGS = ("fr", "en", "es", "de", "pt")


def _load_names(names_path: Path) -> bytes:
    """Return the raw name blob if present, else empty bytes."""
    try:
        return names_path.read_bytes()
    except OSError:
        return b""


def _name_at(blob: bytes, off: int, length: int, lang: str = "fr") -> str:
    if length <= 0 or not blob:
        return ""
    try:
        raw = blob[off:off + length]
    except (IndexError, ValueError):
        return ""
    text = raw.decode("utf-8", "replace")
    parts = text.split(NAME_SEP)
    try:
        index = LANGS.index(lang)
    except ValueError:
        index = 0
    if index < len(parts) and parts[index]:
        return parts[index]
    for part in parts:
        if part:
            return part
    return ""


def _lookup(sorted_ids: np.ndarray, order: np.ndarray, value: int):
    position = int(np.searchsorted(sorted_ids, value))
    if position < len(sorted_ids) and int(sorted_ids[position]) == int(value):
        return int(order[position])
    return None


def _find_id_by_name(arrays, blob, table, needle, lang="fr"):
    """Return entity id whose folded name matches ``needle`` (case-insensitive)."""
    ids = arrays[table + "_id"]
    offs = arrays[table + "_name_off"]
    lens = arrays[table + "_name_len"]
    sorted_ids = arrays[table + "_sorted"]
    order = arrays[table + "_order"]
    target = needle.strip().lower()
    count = len(ids)
    for position in range(count):
        index = int(order[position])
        name = _name_at(blob, int(offs[index]), int(lens[index]), lang)
        if name.strip().lower() == target:
            return int(ids[index])
    return None


def _parse_ts(value):
    """Parse an ISO-8601 timestamp to epoch seconds, fallback to 0.0."""
    if not isinstance(value, str):
        return 0.0
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt.timestamp()
    except ValueError:
        return 0.0


def _read_learned(path: Path):
    """Parse the JSONL into a list of fact dicts, skipping blank/comment lines."""
    facts = []
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            facts.append(json.loads(line))
    return facts


def main() -> int:
    try:
        # --- load existing KB -------------------------------------------
        blob = np.load(KB_NPZ)
        arrays = {key: blob[key] for key in blob.files}
        original_count = sum(int(a.size) for a in arrays.values())

        names_blob = _load_names(KB_NAMES)

        # --- read learned facts -----------------------------------------
        learned = _read_learned(LEARNED_JSONL)
        learned_count = len(learned)

        # --- build expanded payload -------------------------------------
        payload = dict(arrays)

        # Serialize learned facts as typed arrays so the snapshot is still
        # a plain typed-array KB (no pickle, no object arrays).
        kinds = [f["kind"].encode("utf-8") for f in learned]
        keys = [f["key"].encode("utf-8") for f in learned]
        values = [json.dumps(f["value"], ensure_ascii=False).encode("utf-8")
                  for f in learned]
        sources = [f.get("source", "observed").encode("utf-8") for f in learned]
        confidences = np.asarray([float(f.get("confidence", 0.5)) for f in learned],
                                 dtype=np.float32)
        first_seen = np.asarray([_parse_ts(f.get("first_seen", 0)) for f in learned],
                                dtype=np.float64)
        last_seen = np.asarray([_parse_ts(f.get("last_seen", 0)) for f in learned],
                               dtype=np.float64)

        # Variable-length byte arrays -> store as a single uint8 blob + int32
        # offsets/lengths, mirroring the name-blob convention used by kb.py.
        def _bytes_blob(pieces):
            flat = bytearray()
            offs = []
            lens = []
            for piece in pieces:
                offs.append(len(flat))
                flat.extend(piece)
                lens.append(len(piece))
            return (np.frombuffer(bytes(flat), dtype=np.uint8),
                    np.asarray(offs, dtype=np.int32),
                    np.asarray(lens, dtype=np.int32))

        learned_kind_blob, learned_kind_off, learned_kind_len = _bytes_blob(kinds)
        learned_key_blob, learned_key_off, learned_key_len = _bytes_blob(keys)
        learned_val_blob, learned_val_off, learned_val_len = _bytes_blob(values)
        learned_src_blob, learned_src_off, learned_src_len = _bytes_blob(sources)

        payload["learned_kind_blob"] = learned_kind_blob
        payload["learned_kind_off"] = learned_kind_off
        payload["learned_kind_len"] = learned_kind_len
        payload["learned_key_blob"] = learned_key_blob
        payload["learned_key_off"] = learned_key_off
        payload["learned_key_len"] = learned_key_len
        payload["learned_val_blob"] = learned_val_blob
        payload["learned_val_off"] = learned_val_off
        payload["learned_val_len"] = learned_val_len
        payload["learned_src_blob"] = learned_src_blob
        payload["learned_src_off"] = learned_src_off
        payload["learned_src_len"] = learned_src_len
        payload["learned_confidence"] = confidences
        payload["learned_first_seen"] = first_seen
        payload["learned_last_seen"] = last_seen
        payload["learned_count"] = np.asarray([learned_count], dtype=np.int32)

        # --- resolve named entities & extend drop/recipe edges -----------
        item_id = arrays["item_id"]
        monster_id = arrays["monster_id"]
        quest_id = arrays["quest_id"]

        new_item_ids = []
        new_item_levels = []
        new_item_prices = []
        new_item_name_refs = []  # (offset, length) into a new names blob
        new_recipe_off = []
        new_recipe_len = []
        new_recipe_edges = []
        new_drop_off = []
        new_drop_len = []
        new_drop_edges = []

        name_ext = bytearray(names_blob)

        def _add_name(text: str):
            offset = len(name_ext)
            raw = text.encode("utf-8")
            name_ext.extend(raw)
            return offset, len(raw)

        for f in learned:
            kind = f["kind"]
            v = f["value"]
            if kind == "item_source":
                name = str(v.get("item_name", ""))
                level = int(v.get("level", 1))
                price = int(v.get("vendor_price", 0))
                existing = _find_id_by_name(arrays, names_blob, "item", name)
                if existing is not None:
                    continue  # already in KB; the fact is recorded above
                new_id = 40000 + len(new_item_ids)
                new_item_ids.append(new_id)
                new_item_levels.append(level)
                new_item_prices.append(price)
                off, ln = _add_name(name)
                new_item_name_refs.append((off, ln))
                # recipe
                recipe = []
                for src in v.get("sources", []):
                    if isinstance(src, str) and src.startswith("Recette:"):
                        ing = src.split(":", 1)[1].strip()
                        ing_id = _find_id_by_name(arrays, names_blob, "item", ing)
                        if ing_id is not None:
                            recipe.append(ing_id)
                new_recipe_off.append(len(new_recipe_edges))
                new_recipe_len.append(len(recipe))
                new_recipe_edges.extend(recipe)
                # drops
                drops = []
                for src in v.get("sources", []):
                    if isinstance(src, str) and src.endswith(" (drop)"):
                        mon = src.split(" (drop)")[0].strip()
                        mid = _find_id_by_name(arrays, names_blob, "monster", mon)
                        if mid is not None:
                            drops.append(mid)
                new_drop_off.append(len(new_drop_edges))
                new_drop_len.append(len(drops))
                new_drop_edges.extend(drops)
            elif kind == "monster_drop":
                name = str(v.get("monster_name", ""))
                existing = _find_id_by_name(arrays, names_blob, "monster", name)
                if existing is not None:
                    continue
                # Monster entries are added in the dedicated monster extension
                # block below, so nothing to do here beyond the dedupe check.

        # Monster extension (dedupe by name)
        seen_monster_names = set()
        new_monster_ids = []
        new_monster_levels = []
        new_monster_hps = []
        new_monster_bosses = []
        new_monster_name_refs = []
        for f in learned:
            if f["kind"] != "monster_drop":
                continue
            name = str(f["value"].get("monster_name", ""))
            if name in seen_monster_names:
                continue
            seen_monster_names.add(name)
            existing = _find_id_by_name(arrays, names_blob, "monster", name)
            if existing is not None:
                continue
            new_id = 4100 + len(new_monster_ids)
            new_monster_ids.append(new_id)
            new_monster_levels.append(10)
            new_monster_hps.append(100)
            new_monster_bosses.append(0)
            off, ln = _add_name(name)
            new_monster_name_refs.append((off, ln))

        # Quest extension (dedupe by name)
        seen_quest_names = set()
        new_quest_ids = []
        new_quest_mins = []
        new_quest_maxs = []
        new_quest_dungeons = []
        new_quest_name_refs = []
        for f in learned:
            if f["kind"] != "quest_prereq":
                continue
            name = str(f["value"].get("quest_name", ""))
            if name in seen_quest_names:
                continue
            seen_quest_names.add(name)
            existing = _find_id_by_name(arrays, names_blob, "quest", name)
            if existing is not None:
                continue
            new_id = 2600 + len(new_quest_ids)
            new_quest_ids.append(new_id)
            new_quest_mins.append(int(f["value"].get("level_min", 1)))
            new_quest_maxs.append(0)
            new_quest_dungeons.append(0)
            off, ln = _add_name(name)
            new_quest_name_refs.append((off, ln))

        # Append new entities to the corresponding tables if any were added.
        if new_item_ids:
            payload["item_id"] = np.concatenate([
                item_id, np.asarray(new_item_ids, dtype=np.int32)])
            payload["item_level"] = np.concatenate([
                arrays["item_level"], np.asarray(new_item_levels, dtype=np.int16)])
            payload["item_price"] = np.concatenate([
                arrays["item_price"], np.asarray(new_item_prices, dtype=np.int32)])
            nref = np.asarray(new_item_name_refs, dtype=np.int32)
            payload["item_name_off"] = np.concatenate([
                arrays["item_name_off"], nref[:, 0]])
            payload["item_name_len"] = np.concatenate([
                arrays["item_name_len"], nref[:, 1].astype(np.int16)])
            payload["item_recipe_off"] = np.concatenate([
                arrays["item_recipe_off"], np.asarray(new_recipe_off, dtype=np.int32)])
            payload["item_recipe_len"] = np.concatenate([
                arrays["item_recipe_len"], np.asarray(new_recipe_len, dtype=np.int16)])
            payload["item_drop_off"] = np.concatenate([
                arrays["item_drop_off"], np.asarray(new_drop_off, dtype=np.int32)])
            payload["item_drop_len"] = np.concatenate([
                arrays["item_drop_len"], np.asarray(new_drop_len, dtype=np.int16)])
            payload["recipe_edges"] = np.concatenate([
                arrays["recipe_edges"], np.asarray(new_recipe_edges, dtype=np.int32)])
            payload["drop_edges"] = np.concatenate([
                arrays["drop_edges"], np.asarray(new_drop_edges, dtype=np.int32)])
            payload["item_sorted"] = np.sort(payload["item_id"])
            payload["item_order"] = np.argsort(payload["item_id"]).astype(np.int32)

        if new_monster_ids:
            payload["monster_id"] = np.concatenate([
                monster_id, np.asarray(new_monster_ids, dtype=np.int32)])
            payload["monster_level"] = np.concatenate([
                arrays["monster_level"], np.asarray(new_monster_levels, dtype=np.int16)])
            payload["monster_hp"] = np.concatenate([
                arrays["monster_hp"], np.asarray(new_monster_hps, dtype=np.int32)])
            payload["monster_boss"] = np.concatenate([
                arrays["monster_boss"], np.asarray(new_monster_bosses, dtype=np.int8)])
            mref = np.asarray(new_monster_name_refs, dtype=np.int32)
            payload["monster_name_off"] = np.concatenate([
                arrays["monster_name_off"], mref[:, 0]])
            payload["monster_name_len"] = np.concatenate([
                arrays["monster_name_len"], mref[:, 1].astype(np.int16)])
            payload["monster_sorted"] = np.sort(payload["monster_id"])
            payload["monster_order"] = np.argsort(payload["monster_id"]).astype(np.int32)

        if new_quest_ids:
            payload["quest_id"] = np.concatenate([
                quest_id, np.asarray(new_quest_ids, dtype=np.int32)])
            payload["quest_level_min"] = np.concatenate([
                arrays["quest_level_min"], np.asarray(new_quest_mins, dtype=np.int16)])
            payload["quest_level_max"] = np.concatenate([
                arrays["quest_level_max"], np.asarray(new_quest_maxs, dtype=np.int16)])
            payload["quest_dungeon"] = np.concatenate([
                arrays["quest_dungeon"], np.asarray(new_quest_dungeons, dtype=np.int8)])
            qref = np.asarray(new_quest_name_refs, dtype=np.int32)
            payload["quest_name_off"] = np.concatenate([
                arrays["quest_name_off"], qref[:, 0]])
            payload["quest_name_len"] = np.concatenate([
                arrays["quest_name_len"], qref[:, 1].astype(np.int16)])
            payload["quest_sorted"] = np.sort(payload["quest_id"])
            payload["quest_order"] = np.argsort(payload["quest_id"]).astype(np.int32)

        # Write the expanded snapshot.
        EXPANDED_NPZ.parent.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(EXPANDED_NPZ, **payload)

        total_count = sum(int(a.size) for a in payload.values())
        print("expansion complete")
        print("original arrays:", len(arrays))
        print("original element count:", original_count)
        print("learned facts:", learned_count)
        print("new items:", len(new_item_ids))
        print("new monsters:", len(new_monster_ids))
        print("new quests:", len(new_quest_ids))
        print("total element count:", total_count)
        print("wrote:", EXPANDED_NPZ)
        return 0
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001 - any failure must exit 1
        print("expansion failed: %s" % exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
