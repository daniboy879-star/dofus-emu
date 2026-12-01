#!/usr/bin/env python3
"""Phase 4c combat shadow validator: rejects null actors and >=50% pass-only turns.

Accepts two shapes in the same file:
- legacy turns jsonl: {actor_id/actor, action.tool|human_action, cell_id, ap, mp, hp, delta}
- capture fight bundle: fights/<fight_id>.jsonl with turn records; header/metadata
  lines (_header, type=="fight_meta"/"header") are ignored. Turn records may carry
  tool at top-level or nested under action.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


def _load_turns(turns_path: Path) -> list[dict[str, Any]]:
    turns: list[dict[str, Any]] = []
    for line in turns_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        obj = json.loads(line)
        if obj.get("_header"):
            continue
        if obj.get("type") in {"fight_meta", "header", "meta", "frame"}:
            continue
        turns.append(obj)
    return turns


def _actor(t: dict[str, Any]) -> Any:
    a = t.get("actor_id", t.get("actor"))
    if a is None and isinstance(t.get("action"), dict):
        a = t["action"].get("actor_id")
    return a


def _tool(t: dict[str, Any]) -> Any:
    act = t.get("action") if isinstance(t.get("action"), dict) else {}
    return act.get("tool", t.get("tool", t.get("human_action")))


def validate_fight(turns_path: Path) -> tuple[bool, list[str], str]:
    turns = _load_turns(turns_path)
    errors: list[str] = []
    if not turns:
        return False, [f"Empty turn file: {turns_path}"], ""

    null_actors = [i for i, t in enumerate(turns) if _actor(t) is None]
    if null_actors:
        errors.append(f"Null actor_id on turns: {null_actors}")

    pass_turns = sum(1 for t in turns if _tool(t) in ("fight.pass", "pass", None))
    pass_rate = pass_turns / len(turns)
    if pass_rate >= 0.50:
        errors.append(f"Pass-only rate {pass_rate:.1%} >= 50%")

    lines = [
        "| Turn | Actor | Cell | AP/MP | HP | Tool | Delta |",
        "|---:|---:|---:|---:|---:|---|---|",
    ]
    for i, t in enumerate(turns):
        lines.append(
            f"| {i} | {_actor(t)} | {t.get('cell_id')} | "
            f"{t.get('ap')}/{t.get('mp')} | {t.get('hp')} | "
            f"`{_tool(t)}` | `{json.dumps(t.get('delta', {}), ensure_ascii=False)}` |"
        )

    return not errors, errors, "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("turns_jsonl", type=Path)
    args = parser.parse_args()
    ok, errors, table = validate_fight(args.turns_jsonl)
    if not ok:
        for e in errors:
            print(f"FAIL: {e}")
        raise SystemExit(1)
    print(table)


if __name__ == "__main__":
    main()
