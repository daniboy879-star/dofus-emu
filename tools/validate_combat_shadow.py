#!/usr/bin/env python3
"""Phase 4c combat shadow validator: rejects null actors and >=50% pass-only turns.

Accepts legacy turns jsonl and capture fight bundles in the same file.
Header/metadata lines (_header, type in {fight_meta,header,meta,frame}) are ignored.

Checks:
- actor resolution floor: resolved_actors/turns >= 0.9
- no pass-only dominance: pass_turns/turns < 0.50
- unknown tool names fail (against agent.features.TOOLS when available)
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent


def load_allowed_tools() -> set[str] | None:
    try:
        sys.path.insert(0, str(ROOT / "dofus-network"))
        from agent.features import TOOLS  # type: ignore
        return set(TOOLS)
    except Exception:
        return None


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

    allowed_tools = load_allowed_tools()
    resolved = sum(1 for t in turns if _actor(t) is not None)
    resolution_rate = resolved / len(turns)
    if resolution_rate < 0.9:
        null_actors = [i for i, t in enumerate(turns) if _actor(t) is None]
        errors.append(f"Actor resolution {resolved}/{len(turns)}={resolution_rate:.1%} < 90% (null turns: {null_actors[:20]})")

    pass_turns = sum(1 for t in turns if _tool(t) in ("fight.pass", "pass", None))
    pass_rate = pass_turns / len(turns)
    if pass_rate >= 0.50:
        errors.append(f"Pass-only rate {pass_rate:.1%} >= 50%")

    if allowed_tools is not None:
        for i, t in enumerate(turns):
            tool = _tool(t)
            if tool is None:
                continue
            if str(tool) not in allowed_tools:
                errors.append(f"Unknown tool {tool!r} at turn {i} (not in agent.features.TOOLS)")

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
