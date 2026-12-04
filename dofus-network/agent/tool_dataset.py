"""Tool-use SFT dataset builder.

Turns trajectory JSONL (``agent/recorder.py``) into supervised examples for the
100M policy: a system prompt carrying the tool contract, the player goal (plus
the observation when one was captured), and the assistant completion — a single
canonical tool call::

    {"tool": "quest.list", "args": {"area": "Astrub", "limit": 10}}

Rules:

* only successful ``step`` records with a real tool and a non-empty goal become
  targets; failures and unresolved goals are counted (they are eval/GRPO
  material, not SFT targets);
* the assistant target is tool-first JSON (``{"tool": ..., "args": ...}``) so
  the student commits to an action before generating arguments; dedup ids use
  sorted JSON so the corpus is byte-stable;
* ``SYSTEM_PROMPT`` is the full contract; ``SYSTEM_PROMPT_COMPACT`` is the
  shorter contract the 100M student trains and is served with;
* deduplication is on (normalised goal, tool, canonical args);
* the train/val split is a deterministic hash of the example id, so re-running
  with the same seed never reshuffles an existing training set.

Usage (from ``dofus-network``)::

    python agent/tool_dataset.py --trajectories trajectories/collector.jsonl
    python agent/tool_dataset.py --out data/agent_sft --val-ratio 0.1
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent.schema import TOOL_SCHEMA, validate_call  # noqa: E402

logger = logging.getLogger(__name__)

DEFAULT_OUT = REPO_ROOT / "data" / "agent_sft"
DEFAULT_TRAJECTORIES = REPO_ROOT / "trajectories"


def _param_signature(name: str, params: Dict[str, Dict[str, Any]]) -> str:
    parts: List[str] = []
    for key, spec in params.items():
        label = f"{key}:{spec.get('type', 'str')}"
        enum = spec.get("enum")
        if enum:
            label += "[" + "|".join(str(item) for item in enum) + "]"
        if spec.get("required"):
            label += "*"
        elif spec.get("default") is not None:
            default = spec["default"]
            label += f"={str(default).lower() if isinstance(default, bool) else default}"
        parts.append(label)
    return ", ".join(parts)


def system_prompt() -> str:
    """The exact system prompt the student is trained and served with."""
    lines = [
        "You are the Dofus Touch farm agent. Translate the player's goal into exactly one tool call.",
        "",
        "Rules:",
        '- Reply with one JSON object and nothing else: {"tool": "<name>", "args": {...}}.',
        "- Use only the tools below, only their documented arguments, and always include required arguments (marked *).",
        "- Understand English, French, Spanish and German; answer in the player's language.",
        "- Never invent game facts: use knowledge.search before stating one.",
        "- safe.stop is always allowed when the player asks to stop.",
        "",
        "Tools:",
    ]
    for spec in TOOL_SCHEMA["tools"]:
        desc = " ".join(str(spec.get("description", "")).split())
        lines.append(f"- {spec['name']}({_param_signature(spec['name'], spec.get('params') or {})}) — {desc}")
    return "\n".join(lines)


SYSTEM_PROMPT = system_prompt()

# Compact contract for the 100M student: same tool names/arguments, shorter
# prose so sequences stay small and the model spends its capacity on the goal.
SYSTEM_PROMPT_COMPACT = (
    "You are the Dofus Touch farm agent. Convert the player's goal into exactly one tool call.\n"
    'Reply with one JSON object and nothing else: {"tool":"<name>","args":{...}}.\n'
    "Use only these tools and arguments; required args are marked *. Understand en/fr/es/de.\n"
    "Never invent game facts; use knowledge.search first. safe.stop is always allowed.\n\n"
    "Tools:\n"
    "knowledge.search(query*, kind=any, limit=5) - DofusDB lookup.\n"
    "nav.goto(x, y, zaap, npc, map_id, cell, direction, npc_id, lang=fr, from_x, from_y) "
    "- travel; map_id or direction reaches another map, cell is a spot on this one.\n"
    "nav.follow(name) - follow a character; empty = order giver.\n"
    "quest.list(area, level_min, level_max, dungeon_only=false, limit=10) - quests.\n"
    "quest.advance(quest_id*, step_id) - next actionable quest step.\n"
    "farm.start(monster, resource, zone, map_id, kill_count=100, duration_min, "
    "loot_filter, auto_sell=false) - farm loop.\n"
    "farm.stop() - stop the farm loop.\n"
    "fight.join(target) - join a fight.\n"
    "fight.pass() - pass the turn.\n"
    "inv.list(kind=all) - inventory.\n"
    "inv.sell(item, all=false, quantity, min_stock=1, price_rule=median_minus_1, "
    "price) - sell at market.\n"
    "hdv.scan(item*) - market prices.\n"
    "hdv.list(item*, quantity=1, price_rule=median_minus_1, price) - list on market.\n"
    "chat.say(text*, channel=say, target) - chat.\n"
    "state.snapshot() - state summary.\n"
    "safe.stop(reason) - emergency stop.\n"
)

SYSTEM_PROMPTS = {"full": SYSTEM_PROMPT, "compact": SYSTEM_PROMPT_COMPACT}


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _norm_goal(goal: str) -> str:
    return " ".join(str(goal).lower().split())


def _example_id(goal: str, tool: str, args: Dict[str, Any]) -> str:
    return hashlib.sha1(f"{_norm_goal(goal)}\x1f{tool}\x1f{_canonical(args)}".encode("utf-8")).hexdigest()[:16]


def _obs_first(*values: Any) -> Any:
    return next((v for v in values if v is not None), None)


def _obs_brief(value: Any, limit: int) -> str:
    text = _canonical(value)
    return text if len(text) <= limit else text[: max(limit - 1, 0)] + "…"


def _obs_text(value: Any, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit].replace('"', "'")


def _obs_objective(entry: Dict[str, Any], detail: int = 200) -> str:
    """One objective as `quest Q objective O type T status S map M params "text"`.

    Step objectives carry `id` and inherit their quest from the current objective,
    so both spellings are read here rather than at each call site.
    """
    label = []
    if entry.get("quest_id") is not None:
        label.append(f"quest {entry.get('quest_id')}")
    objective_id = _obs_first(entry.get("objective_id"), entry.get("id"))
    if objective_id is not None:
        label.append(f"objective {objective_id}")
    bits = [" ".join(label) if label else "objective"]
    if entry.get("type_id") is not None:
        bits.append(f"type {entry.get('type_id')}")
    if entry.get("status") is not None:
        bits.append(f"status {entry.get('status')}")
    if entry.get("map_id") is not None:
        bits.append(f"map {entry.get('map_id')}")
    params = entry.get("params")
    if isinstance(params, dict) and params:
        bits.append("params " + _obs_brief(params, max(detail // 2, 60)))
    if entry.get("text"):
        bits.append(f'text "{_obs_text(entry.get("text"), detail)}"')
    return " ".join(bits)


def _observation_text(observation: Any, limit: int = 1200) -> Optional[str]:
    """Render the decision-relevant parts of an observation first.

    The snapshot is a wide document: the map, the exits, the NPCs, every quest.
    JSON-dumping it and cutting at a character budget put `quests_active` and
    `inventory` ahead of the objective text and the exits — the two things a policy
    actually needs to pick an action — so they fell off the end. Here the order is
    deliberate: where the character is, what the objective asks for, what the map
    offers, and only then everything else.
    """
    if not isinstance(observation, dict) or not observation:
        return None

    d = lambda k: observation.get(k) if isinstance(observation.get(k), dict) else {}
    lst = lambda k, src=None: [e for e in ((observation if src is None else src).get(k) or []) if isinstance(e, dict)]
    lines: List[str] = []
    rendered: set = set()

    position, character, map_block = d("position"), d("character"), d("map")
    map_id = _obs_first(observation.get("map_id"), position.get("map_id"), map_block.get("map_id"))
    cell = _obs_first(observation.get("cell"), position.get("cell"), map_block.get("cell"))
    x = _obs_first(position.get("x"), map_block.get("x"))
    y = _obs_first(position.get("y"), map_block.get("y"))
    where = [f"map {map_id}" if map_id is not None else "map unknown"]
    if cell is not None:
        where.append(f"cell {cell}")
    if x is not None and y is not None:
        where.append(f"at [{x},{y}]")
    if observation.get("in_world") is not None:
        where.append(f"in_world {bool(observation.get('in_world'))}")
    lines.append("where: " + " ".join(where))
    rendered.update(("map_id", "cell", "position", "map", "in_world"))

    level = _obs_first(observation.get("level"), character.get("level"))
    hp = d("hp")
    status = []
    if level is not None:
        status.append(f"level {level}")
    if hp:
        status.append(f"hp {hp.get('life')}/{hp.get('max')}")
        if hp.get("ap") is not None:
            status.append(f"ap {hp.get('ap')}")
        if hp.get("mp") is not None:
            status.append(f"mp {hp.get('mp')}")
    for key in ("in_fight", "in_dialog"):
        if observation.get(key) is not None:
            status.append(f"{key} {bool(observation.get(key))}")
    if observation.get("kamas") is not None:
        status.append(f"kamas {observation.get('kamas')}")
    if status:
        lines.append("character: " + " ".join(status))
    rendered.update(("level", "character", "hp", "in_fight", "in_dialog", "kamas"))

    objective = observation.get("current_objective")
    if isinstance(objective, dict) and objective:
        lines.append("objective: " + _obs_objective(objective))
        rendered.add("current_objective")

    ready = lst("ready_objectives")
    if ready:
        shown = "; ".join(_obs_objective(entry, 120) for entry in ready[:2])
        if len(ready) > 2:
            shown += f"; +{len(ready) - 2} more"
        lines.append("ready to hand in: " + shown)
    rendered.add("ready_objectives")

    step_objectives = lst("step_objectives")
    if step_objectives:
        shown = "; ".join(_obs_objective(entry, 100) for entry in step_objectives[:3])
        if len(step_objectives) > 3:
            shown += f"; +{len(step_objectives) - 3} more"
        lines.append("step objectives: " + shown)
    rendered.add("step_objectives")

    exits = lst("exits", map_block)
    if exits:
        parts = []
        for entry in exits[:6]:
            label = f"{entry.get('direction')}->{entry.get('map_id')}"
            cells = entry.get("cells") or []
            if cells:
                label += " @[" + ",".join(str(c) for c in cells[:4]) + "]"
            parts.append(label)
        lines.append("exits: " + "; ".join(parts))
    elif isinstance(map_block.get("neighbours"), dict) and map_block["neighbours"]:
        lines.append("neighbours: " + _obs_brief(map_block["neighbours"], 160))

    npcs = lst("npcs", map_block)
    if npcs:
        shown = "; ".join(f"npc {entry.get('npc_id')}@cell {entry.get('cell')}" for entry in npcs[:8])
        if len(npcs) > 8:
            shown += f"; +{len(npcs) - 8} more"
        lines.append("npcs here: " + shown)

    interactives = lst("interactives", map_block)
    if interactives:
        shown = "; ".join(
            f"elem {entry.get('elem_id')}@cell {entry.get('cell')}"
            + (f" skill {entry.get('skill_uid')}" if entry.get("skill_uid") is not None else "")
            for entry in interactives[:6])
        if len(interactives) > 6:
            shown += f"; +{len(interactives) - 6} more"
        lines.append("interactives here: " + shown)

    # World shape the model must reason over but that this renderer used to omit:
    # interior vs open map, remembered door cells (a dungeon/house transition is a
    # painted cell, not a border) and visible mob groups (is a fight available?).
    # The line comes from agent.world_context so there is one source of truth and
    # nothing here decides an action -- it only describes what the client reports.
    try:
        from agent.world_context import describe_world_text
        world_line = describe_world_text(observation)
        if world_line:
            lines.append("world: " + world_line)
    except Exception as exc:
        # perception must never break rendering
        logger.debug("[tool_dataset] world_text render failed: %s", exc)

    last_nav = observation.get("last_nav")
    if isinstance(last_nav, dict) and last_nav:
        lines.append("last nav: " + _obs_brief(last_nav, 180))
        rendered.add("last_nav")

    already_failed = observation.get("already_failed")
    if isinstance(already_failed, str) and already_failed:
        lines.append(already_failed)
        rendered.add("already_failed")

    # What worked here in a previous session. Rendered separately from the dead ends
    # because the two ask for opposite behaviour: avoid one, replay the other.
    known_solution = observation.get("known_solution")
    if isinstance(known_solution, str) and known_solution:
        lines.append(known_solution)
        rendered.add("known_solution")

    try:
        from agent.quest_manager import describe as _qws_describe
        qws = _qws_describe(observation)
        if qws:
            lines.append(qws)
            rendered.add("quest_working_set")
    except Exception as exc:
        # perception must never break rendering
        logger.debug("[tool_dataset] quest_working_set render failed: %s", exc)

    inventory = observation.get("inventory")
    if isinstance(inventory, dict):
        items = lst("items", inventory)
        if items:
            shown = ", ".join(f"{entry.get('gid')}x{entry.get('qty', 1)}" for entry in items[:12])
            if len(items) > 12:
                shown += f", +{len(items) - 12} more"
            lines.append("inventory: " + shown)
        rendered.add("inventory")

    if observation.get("auto_fight") is not None:
        lines.append(f"auto_fight: {bool(observation.get('auto_fight'))}")
        rendered.add("auto_fight")

    # The quest graph is a wide document (G29): JSON-dumping it into the "other"
    # line would spend the whole 320-character budget on the catalogue and hide
    # knowledge, quests_active and the build stamp behind it. A compact census is
    # what a policy needs; the raw graph stays in the observation for the readers.
    graph = observation.get("quests_catalog")
    census = observation.get("quest_catalog_status")
    quests = objectives = 0
    if isinstance(graph, list):
        quests = len(graph)
        for quest in graph:
            if not isinstance(quest, dict):
                continue
            for step in quest.get("steps") or []:
                if isinstance(step, dict):
                    objectives += sum(1 for obj in (step.get("objectives") or []) if isinstance(obj, dict))
    elif isinstance(census, dict):
        try:
            quests, objectives = int(census.get("quests") or 0), int(census.get("objectives") or 0)
        except (TypeError, ValueError):
            quests = objectives = 0
    if quests or objectives:
        lines.append(f"quest graph: {quests} active quest(s), {objectives} objective(s)")
    rendered.add("quests_catalog")
    rendered.add("quest_catalog_status")

    rest = {k: v for k, v in observation.items() if k not in rendered}
    if rest:
        lines.append("other: " + _obs_brief(rest, 320))

    text = "\n".join(lines)
    return text if len(text) <= limit else text[:limit] + "…"
