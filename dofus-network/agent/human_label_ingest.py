#!/usr/bin/env python3
"""Ingest human verdicts into verdicts_human.jsonl.

Copy-pasteable:
    python human_label_ingest.py --session X --index Y --verdict Z

Writes to DEFAULT_APP_DATA / "verdicts_human.jsonl" (same path as
verifier.py DEFAULT_HUMAN, line 31).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

VERDICTS = ("advanced", "noop", "failed", "blocked")

DEFAULT_APP_DATA = Path(
    os.environ.get("DOFUS_APP_DATA_ROOT")
    or os.environ.get("LOCALAPPDATA", str(Path.home()))
) / "DofusFarm"
DEFAULT_HUMAN = DEFAULT_APP_DATA / "verdicts_human.jsonl"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def append_verdict(path: Path, session: str, index: int, verdict: str, reason: str) -> None:
    record = {
        "session": session,
        "index": index,
        "verdict": verdict,
        "reason": reason,
        "source": "human",
        "timestamp": _now_iso(),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")


def load_records(path: Path) -> list[dict]:
    if not path.exists():
        return []
    records = []
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            records.append(json.loads(line))
    return records


def stats_report(path: Path) -> str:
    records = load_records(path)
    counts: dict[str, int] = {v: 0 for v in VERDICTS}
    for r in records:
        v = r.get("verdict")
        if v in counts:
            counts[v] += 1
    total = sum(counts.values())
    lines = [f"human labels: {total}"]
    for v in VERDICTS:
        lines.append(f"  {v}: {counts[v]}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Ingest a human verdict into verdicts_human.jsonl"
    )
    parser.add_argument("--session", required=False, help="session id")
    parser.add_argument("--index", required=False, type=int, help="row index")
    parser.add_argument(
        "--verdict",
        required=False,
        choices=VERDICTS,
        help="one of " + ", ".join(VERDICTS),
    )
    parser.add_argument("--reason", default="", help="optional reason")
    parser.add_argument(
        "--stats",
        action="store_true",
        help="report human label count by verdict and exit",
    )
    parser.add_argument(
        "--path",
        default=str(DEFAULT_HUMAN),
        help="override output path (default: %(default)s)",
    )
    args = parser.parse_args(argv)

    out_path = Path(args.path)

    if args.stats:
        print(stats_report(out_path))
        return 0

    missing = []
    if not args.session:
        missing.append("--session")
    if args.index is None:
        missing.append("--index")
    if not args.verdict:
        missing.append("--verdict")
    if missing:
        parser.error("required arguments: " + ", ".join(missing))

    append_verdict(out_path, args.session, args.index, args.verdict, args.reason)
    print(
        f"appended human verdict: session={args.session} index={args.index} "
        f"verdict={args.verdict} reason={args.reason!r} -> {out_path}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
