#!/usr/bin/env python3
"""Command replay: group a goal's executed plan and outcome.

Reads autopilot.jsonl trajectory logs, groups executed steps by goal,
and rebuilds a per-goal replay with before/after observation deltas.
Self-contained: no project imports.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def _read(log: Path) -> list[dict[str, Any]]:
    """Read all JSONL rows from a trajectory log file."""
    rows: list[dict[str, Any]] = []
    if not log.is_file():
        return rows
    with open(log, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                # Skip malformed lines but keep reading.
                continue
    return rows


def group_steps(log: Path, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group executed step rows by goal.

    Rows with a ``goal`` field belong to that goal's group. Consecutive rows
    with the same goal form one group; a goal change starts a new group.
    Returns one dict per group with ``goal`` and ``steps``.
    """
    groups: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None

    for row in rows:
        goal = row.get("goal")
        if goal is None:
            # Rows without a goal can't be grouped; skip them.
            continue
        if current is None or current["goal"] != goal:
            current = {"goal": goal, "steps": []}
            groups.append(current)
        if "tool" in row:
            current["steps"].append(row)

    return groups


def build_replay(groups: list[dict[str, Any]],
                 model: Any) -> list[dict[str, Any]]:
    """Build per-goal replay rows using a model for intent/slot prediction.

    Each returned row has ``goal`` and ``outcome`` with
    ``objectives_before``, ``objectives_after``, ``objectives_delta``,
    ``xp_before``, ``xp_after``, ``xp_delta`` computed from observation
    data found across the group's steps.
    """
    replay: list[dict[str, Any]] = []
    for group in groups:
        goal = group["goal"]
        steps = group["steps"]
        if not steps:
            continue

        # Find observation data across all steps in the group.
        # Use obs_before from the FIRST step that carries each key, obs_after
        # from the LAST step that carries each key (later steps may omit keys
        # the earlier steps had, e.g. a movement step after a quest step).
        objectives_before = None
        objectives_after = None
        xp_before = None
        xp_after = None
        for step in steps:
            ob = step.get("obs_before", {}) or {}
            if objectives_before is None and "objectives_completed" in ob:
                objectives_before = int(ob["objectives_completed"])
            if xp_before is None and "xp" in ob:
                xp_before = int(ob["xp"])
        for step in reversed(steps):
            oa = step.get("obs_after", {}) or {}
            if objectives_after is None and "objectives_completed" in oa:
                objectives_after = int(oa["objectives_completed"])
            if xp_after is None and "xp" in oa:
                xp_after = int(oa["xp"])

        # Fall back to 0 when no step carried the key.
        objectives_before = objectives_before or 0
        objectives_after = objectives_after or 0
        xp_before = xp_before or 0
        xp_after = xp_after or 0

        # Ask the model for intent/slots (used for logging, not for the
        # outcome math; the outcome comes from the observed deltas).
        try:
            text = " ".join(str(s.get("tool", "")) for s in steps)
            _ = model.predict(text)
        except Exception:
            pass

        replay.append({
            "goal": goal,
            "outcome": {
                "objectives_before": objectives_before,
                "objectives_after": objectives_after,
                "objectives_delta": objectives_after - objectives_before,
                "xp_before": xp_before,
                "xp_after": xp_after,
                "xp_delta": xp_after - xp_before,
            },
            "steps": steps,
        })
    return replay


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(
        description="Replay a command log, grouping steps by goal.")
    parser.add_argument("log", help="Path to autopilot.jsonl trajectory log")
    args = parser.parse_args(argv)

    log = Path(args.log)
    rows = _read(log)
    groups = group_steps(log, rows)

    class _DummyModel:
        def predict(self, text: str) -> dict[str, Any]:
            return {"intent": "unknown", "confidence": 0.0, "slots": {}}

    replay = build_replay(groups, _DummyModel())
    for row in replay:
        o = row["outcome"]
        print(f'{row["goal"]}: objectives {o["objectives_before"]}→{o["objectives_after"]} '
              f'(xp {o["xp_before"]}→{o["xp_after"]})')
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
