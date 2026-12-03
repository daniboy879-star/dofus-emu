#!/usr/bin/env python3
"""Extract decoded send/recv transcripts from recorded PLAY_LOG trajectories.

Source of truth: dofus-network/trajectories/play_*.jsonl
These are *recorded production sessions* (the only message-level data that exists
in this repo). They are NOT emulator output. The emulator coverage gate failed,
so this script exists to give the six test topics a real, reviewable transcript
baseline instead of fabricating emulator runs.

Output: decoded/<topic>.jsonl  (one JSON object per line: {t, dir, name, args})
        decoded/index.md
"""
from __future__ import annotations

import glob
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "dofus-network" / "trajectories"
OUT = ROOT / "decoded"

TOPICS = {
    "exchange": lambda n: n.startswith("Exchange"),
    "hdv_bid": lambda n: n.startswith(("Bid", "ObjectAveragePrices")) or "Bid" in n,
    "achievement": lambda n: n.startswith("Achievement") or n.startswith("Quest"),
    "npc_shop": lambda n: n.startswith(("Npc", "Shop", "ExchangeBuy", "ExchangeSell"))
    or n in ("ObjectSoldMessage", "ObjectBoughtMessage"),
    "fight": lambda n: n.startswith(("GameFight", "GameActionFight", "Sequence")),
    "inventory": lambda n: n
    in (
        "ObjectAddedMessage",
        "ObjectDeletedMessage",
        "ObjectModifiedMessage",
        "KamasUpdateMessage",
        "InventoryContentMessage",
        "InventoryWeightMessage",
    ),
}

CAP = int(os.environ.get("DECODE_CAP", "5000"))


def main() -> int:
    files = sorted(glob.glob(str(SRC / "play_*.jsonl")))
    if not files:
        print("no trajectories found under", SRC, file=sys.stderr)
        return 2
    OUT.mkdir(parents=True, exist_ok=True)
    writers = {}
    counts = {t: 0 for t in TOPICS}
    names = {t: {} for t in TOPICS}
    try:
        for t in TOPICS:
            writers[t] = (OUT / f"{t}.jsonl").open("w", encoding="utf-8")
        for path in files:
            session = Path(path).name
            with open(path, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        o = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    ev = o.get("event") or {}
                    kind = ev.get("kind")
                    if kind not in ("send", "recv"):
                        continue
                    name = str(ev.get("name") or "")
                    if not name:
                        continue
                    for t, pred in TOPICS.items():
                        if not pred(name):
                            continue
                        if counts[t] >= CAP:
                            continue
                        row = {
                            "t": o.get("at"),
                            "dir": "out" if kind == "send" else "in",
                            "name": name,
                            "args": ev.get("args"),
                            "session": session,
                        }
                        writers[t].write(json.dumps(row, ensure_ascii=False) + "\n")
                        counts[t] += 1
                        names[t][name] = names[t].get(name, 0) + 1
    finally:
        for w in writers.values():
            w.close()

    idx = ["# decoded/ — message transcripts", ""]
    idx.append(
        "Source: `dofus-network/trajectories/play_*.jsonl` — **recorded production "
        "sessions** (PLAY_LOG). Not emulator output. The emulator gate failed (see "
        "`coverage.md`), so these are the only real message-level transcripts available."
    )
    idx.append("")
    idx.append("| topic | events | top messages | file |")
    idx.append("|---|---|---|---|")
    for t in TOPICS:
        top = sorted(names[t].items(), key=lambda kv: -kv[1])[:6]
        top_s = ", ".join(f"`{n}`×{c}" for n, c in top) or "—"
        idx.append(f"| {t} | {counts[t]} | {top_s} | `decoded/{t}.jsonl` |")
    idx.append("")
    idx.append("Each line: `{t, dir(out|in), name, args, session}`.")
    (OUT / "index.md").write_text("\n".join(idx) + "\n", encoding="utf-8")
    print(json.dumps(counts, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
