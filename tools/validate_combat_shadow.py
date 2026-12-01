#!/usr/bin/env python3
"""Phase 4c combat shadow validator: rejects null actors and >=50% pass-only turns."""
import argparse
import json
from pathlib import Path


def validate_fight(turns_path: Path) -> tuple[bool, list[str], str]:
    turns = [json.loads(line) for line in turns_path.read_text().splitlines() if line.strip()]
    errors = []
    if not turns:
        return False, ["Empty turn file"], ""

    null_actors = [i for i, t in enumerate(turns) if t.get("actor_id") is None and t.get("actor") is None]
    if null_actors:
        errors.append(f"Null actor_id on turns: {null_actors}")

    pass_turns = sum(
        1 for t in turns
        if (t.get("action", {}).get("tool") or t.get("human_action")) in ("fight.pass", "pass", None)
    )
    pass_rate = pass_turns / len(turns)
    if pass_rate >= 0.50:
        errors.append(f"Pass-only rate {pass_rate:.1%} >= 50%")

    lines = [
        "| Turn | Actor | Cell | AP/MP | HP | Tool | Delta |",
        "|---:|---:|---:|---:|---:|---|---|",
    ]
    for i, t in enumerate(turns):
        act = t.get("action", {})
        lines.append(
            f"| {i} | {t.get('actor_id', t.get('actor'))} | {t.get('cell_id')} | "
            f"{t.get('ap')}/{t.get('mp')} | {t.get('hp')} | "
            f"`{act.get('tool', t.get('human_action'))}` | `{json.dumps(t.get('delta', {}))}` |"
        )

    return not errors, errors, "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser()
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
