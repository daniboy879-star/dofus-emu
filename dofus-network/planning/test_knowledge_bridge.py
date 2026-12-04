"""Validate KnowledgeStoreBridge connects learned facts to the planner KB.

Creates a throwaway KnowledgeStore JSONL, builds a bridge over the real
data/kb KnowledgeBase, applies overlays, and checks that learned facts are
reachable through the bridge and override KB baselines.

Exit 0 = green, exit 1 = red.
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from agent.knowledge_store import KnowledgeStore  # noqa: E402
from planning.kb import KnowledgeBase  # noqa: E402
from planning.knowledge_bridge import KnowledgeStoreBridge  # noqa: E402

OVERLAY_KINDS = {
    "npc_map",
    "monster_drop",
    "item_source",
    "price",
    "quest_prereq",
    "route",
}

FAILURES: list[str] = []


def check(condition: bool, message: str) -> None:
    if condition:
        print(f"  ok: {message}")
    else:
        print(f"  FAIL: {message}")
        FAILURES.append(message)


def main() -> int:
    print("== knowledge_bridge test ==")

    # -- 1. temporary KnowledgeStore JSONL with test facts -----------------
    tmp_dir = Path(tempfile.mkdtemp(prefix="kb_bridge_test_"))
    store_path = tmp_dir / "knowledge.jsonl"

    # A real KB item id, used to prove an overlay overrides a KB baseline.
    kb_first = KnowledgeBase(
        path=_REPO_ROOT / "data" / "kb" / "dofus_kb.npz",
        names_path=_REPO_ROOT / "data" / "kb" / "dofus_names.bin",
    )
    real_item_id = int(kb_first.item_id[0])
    real_kb_price = kb_first.item_level_price(real_item_id)
    del kb_first

    facts = [
        {"kind": "price", "key": "item:1746", "value": 42000, "source": "observed", "confidence": 0.9},
        {"kind": "item_source", "key": "item:1746", "value": "farm:Bouftou", "source": "observed"},
        {
            "kind": "npc_map",
            "key": "npc:447",
            "value": {"map": 12345, "x": 100, "y": 200},
            "source": "observed",
        },
        {"kind": "quest_prereq", "key": "quest:7", "value": ["quest:3", "quest:5"], "source": "derived"},
        {"kind": "route", "key": "astrub->bonta", "value": [1, 2, 3], "source": "observed"},
        {"kind": "monster_drop", "key": f"item:{real_item_id}", "value": [447, 999], "source": "observed"},
        # Overlay on a real KB item: must win over the KB price baseline.
        {"kind": "price", "key": f"item:{real_item_id}", "value": 123456, "source": "observed"},
        # A kind the bridge must NOT promote to an overlay.
        {"kind": "chat_log", "key": "x", "value": "ignore me", "source": "observed"},
        # A tombstone: must not resurrect as an overlay.
        {"kind": "price", "key": "item:1746", "value": None, "source": "human", "confidence": 0.0},
    ]
    with store_path.open("w", encoding="utf-8") as fh:
        for fact in facts:
            fh.write(json.dumps(fact) + "\n")

    print(f"  wrote {len(facts)} facts to {store_path}")

    # -- 2. KnowledgeBase from data/kb/ ------------------------------------
    kb = KnowledgeBase(
        path=_REPO_ROOT / "data" / "kb" / "dofus_kb.npz",
        names_path=_REPO_ROOT / "data" / "kb" / "dofus_names.bin",
    )
    print(f"  KB loaded: {len(kb.item_id)} items, {len(kb.monster_id)} monsters")

    # -- 3. Build bridge, apply overlays -----------------------------------
    bridge = KnowledgeStoreBridge(kb=kb, store_path=store_path)
    print(f"  bridge overlays: {bridge.stats()}")

    # -- 4. Facts accessible through get_fact_overlay ----------------------
    check(
        bridge.get_fact_overlay("price", "item:1746") is None,
        "tombstoned price for item:1746 is gone (None)",
    )
    check(
        bridge.get_fact_overlay("item_source", "item:1746") == "farm:Bouftou",
        "item_source overlay returned",
    )
    check(
        bridge.get_fact_overlay("npc_map", "npc:447")
        == {"map": 12345, "x": 100, "y": 200},
        "npc_map overlay returned",
    )
    check(
        bridge.get_fact_overlay("quest_prereq", "quest:7") == ["quest:3", "quest:5"],
        "quest_prereq overlay returned",
    )
    check(
        bridge.get_fact_overlay("route", "astrub->bonta") == [1, 2, 3],
        "route overlay returned",
    )
    check(
        bridge.get_fact_overlay("monster_drop", f"item:{real_item_id}") == [447, 999],
        "monster_drop overlay returned",
    )
    check(
        bridge.get_fact_overlay("chat_log", "x") is None,
        "non-overlay kind is not promoted",
    )
    check(
        bridge.get_fact_overlay("price", "item:nope") is None,
        "missing key returns None",
    )

    # -- 5. Overlays blend with KB queries (overlay wins over baseline) ----
    overlaid_price = bridge.item_price(real_item_id)
    check(overlaid_price == 123456, f"price overlay wins over KB (got {overlaid_price})")

    other_id = int(kb.item_id[1])
    other_overlay = bridge.get_fact_overlay("price", f"item:{other_id}")
    check(other_overlay is None, "other real item has no price overlay")
    kb_price = kb.item_level_price(other_id)
    check(
        bridge.item_price(other_id) == (kb_price[1] if kb_price else None),
        "item_price falls back to KB baseline when no overlay",
    )

    check(
        bridge.item_source(real_item_id) is None,
        "item_source falls back to None for an item without overlay",
    )
    check(
        bridge.npc_position(447) == {"map": 12345, "x": 100, "y": 200},
        "npc_position overlay returned",
    )
    check(
        bridge.quest_prerequisites(7) == ["quest:3", "quest:5"],
        "quest_prerequisites overlay returned",
    )
    check(bridge.route("astrub->bonta") == [1, 2, 3], "route overlay returned")
    check(
        447 in bridge.monster_drops(real_item_id) and 999 in bridge.monster_drops(real_item_id),
        "monster_drops merges KB drops with overlay",
    )
    check(all(k in OVERLAY_KINDS for k in bridge.stats()["kinds"]), "only overlay kinds tracked")

    # -- 6. refresh() picks up newly appended facts ------------------------
    with store_path.open("a", encoding="utf-8") as fh:
        fh.write(
            json.dumps(
                {
                    "kind": "price",
                    "key": "item:777",
                    "value": 555,
                    "source": "observed",
                    "confidence": 0.8,
                }
            )
            + "\n"
        )
    bridge.refresh()
    check(
        bridge.get_fact_overlay("price", "item:777") == 555,
        "refresh() sees newly appended fact",
    )
    check(
        bridge.item_price(777) == 555,
        "refresh() overlay reachable via blended accessor",
    )

    # -- cleanup -----------------------------------------------------------
    shutil.rmtree(tmp_dir, ignore_errors=True)

    # -- verdict -----------------------------------------------------------
    print()
    if FAILURES:
        print(f"RESULT: FAIL ({len(FAILURES)} check(s) failed)")
        for failure in FAILURES:
            print(f"  - {failure}")
        return 1
    print("RESULT: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
