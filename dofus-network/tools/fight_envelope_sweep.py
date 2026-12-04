"""Replay the bootstrap fight envelope over a labelled corpus at other settings.

The live guard refuses a fight on the first rule that fails, so the win rate of
the fights it refuses cannot be read off one rule at a time: relaxing the level
gap hands rows to the raw-score, HP-loss and turn limits behind it. This tool
re-implements the rule order from ``combat.fight_estimate._bootstrap_refusal``,
proves it reproduces the decisions already recorded in a ``labels_*.jsonl``, and
then sweeps the constants so the cost of each setting is measured rather than
argued about.

The corpus comes from ``tools/kaggle_fight_calibration.py``. Rows carry the
estimator's eight features, ``raw_score`` and the observed outcome, which is
everything the envelope reads except the player's current HP fraction. Sim
boards start at full HP, so that term is 1.0 here; a live corpus with damaged
players would need the real value and the validation step would say so.

    python tools/fight_envelope_sweep.py \
        --labels kaggle/fight_calibration/out/labels_val.jsonl --gap 0,1,2,3
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from combat.fight_estimate import (  # noqa: E402
    BOOTSTRAP_MAX_EXPECTED_TURNS,
    BOOTSTRAP_MAX_HP_LOSS_FRACTION,
    BOOTSTRAP_MAX_LEVEL_GAP,
    BOOTSTRAP_MAX_MEMBERS,
    BOOTSTRAP_MIN_HP_RATIO,
    BOOTSTRAP_MIN_RAW_SCORE,
)


def load_rows(paths: Sequence[Path]) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for path in paths:
        with Path(path).open(encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if line:
                    rows.append(json.loads(line))
    return rows


def refusal(row: Dict[str, Any], *, max_members: int, max_gap: int,
            min_hp: float, min_raw: float, max_hp_loss: float,
            max_turns: float, hp_ratio: float = 1.0) -> Optional[str]:
    """The first rule that refuses this row, or None when it is authorised."""
    features = row["features"]
    if features["has_boss"]:
        return "boss"
    if features["group_size"] > max_members:
        return "members"
    # level_gap is player level minus the strongest member, so it is negative
    # when the group outlevels the player.
    if -features["level_gap"] > max_gap:
        return "level_gap"
    if hp_ratio < min_hp:
        return "hp"
    if row["raw_score"] < min_raw:
        return "raw_score"
    if features["hp_loss_fraction"] > max_hp_loss:
        return "hp_loss"
    if features["turns_to_kill"] > max_turns:
        return "turns"
    return None


def evaluate(rows: Iterable[Dict[str, Any]], **kwargs: Any) -> Tuple[int, int, int]:
    allowed = wins = 0
    for row in rows:
        if refusal(row, **kwargs) is not None:
            continue
        allowed += 1
        wins += 1 if row["won"] else 0
    return allowed, wins, allowed - wins


def validate(rows: Sequence[Dict[str, Any]]) -> int:
    """Mismatches between this model and the decisions already recorded."""
    bad = 0
    for row in rows:
        modelled = refusal(
            row, max_members=BOOTSTRAP_MAX_MEMBERS,
            max_gap=BOOTSTRAP_MAX_LEVEL_GAP, min_hp=BOOTSTRAP_MIN_HP_RATIO,
            min_raw=BOOTSTRAP_MIN_RAW_SCORE,
            max_hp_loss=BOOTSTRAP_MAX_HP_LOSS_FRACTION,
            max_turns=BOOTSTRAP_MAX_EXPECTED_TURNS)
        if (modelled is None) != bool(row["bootstrap_allowed"]):
            bad += 1
    return bad


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--labels", nargs="+", type=Path, required=True,
                        help="labels_*.jsonl from tools/kaggle_fight_calibration.py")
    parser.add_argument("--gap", default="0,1,2,3,4",
                        help="comma-separated DOFUS_BOOTSTRAP_LEVEL_GAP values")
    parser.add_argument("--members", type=int, default=BOOTSTRAP_MAX_MEMBERS)
    parser.add_argument("--min-raw", type=float, default=BOOTSTRAP_MIN_RAW_SCORE)
    parser.add_argument("--min-hp", type=float, default=BOOTSTRAP_MIN_HP_RATIO)
    parser.add_argument("--max-hp-loss", type=float,
                        default=BOOTSTRAP_MAX_HP_LOSS_FRACTION)
    parser.add_argument("--max-turns", type=float,
                        default=BOOTSTRAP_MAX_EXPECTED_TURNS)
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    rows = load_rows(args.labels)
    if not rows:
        raise SystemExit("no rows")
    wins = sum(1 for row in rows if row["won"])
    print(f"[data] {len(rows)} rows, {wins} wins ({100 * wins / len(rows):.1f}%), "
          f"current envelope allows "
          f"{sum(1 for row in rows if row['bootstrap_allowed'])}")

    bad = validate(rows)
    if bad:
        print(f"[warn] model disagrees with {bad}/{len(rows)} recorded decisions; "
              f"the corpus was not built at the current constants or carries "
              f"non-full-HP rows. Sweep numbers below are not trustworthy.",
              file=sys.stderr)
        return 2
    print("[ok] model reproduces every recorded decision at the current constants")

    base, base_wins, _ = evaluate(
        rows, max_members=args.members, max_gap=BOOTSTRAP_MAX_LEVEL_GAP,
        min_hp=args.min_hp, min_raw=args.min_raw,
        max_hp_loss=args.max_hp_loss, max_turns=args.max_turns)
    print(f"\n{'gap':>4} {'allowed':>8} {'wins':>7} {'loss':>6} "
          f"{'win%':>6} {'loss%':>6} {'fights':>8}")
    for raw in args.gap.split(","):
        gap = int(raw)
        allowed, won, lost = evaluate(
            rows, max_members=args.members, max_gap=gap,
            min_hp=args.min_hp, min_raw=args.min_raw,
            max_hp_loss=args.max_hp_loss, max_turns=args.max_turns)
        if allowed == 0:
            print(f"{gap:4d} {0:8d} {'-':>7} {'-':>6} {'-':>6} {'-':>6} {'-':>8}")
            continue
        print(f"{gap:4d} {allowed:8d} {won:7d} {lost:6d} "
              f"{100 * won / allowed:5.1f}% {100 * lost / allowed:5.1f}% "
              f"{allowed / max(1, base):7.2f}x")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
