#!/usr/bin/env python3
"""Per-tool AUC report for candidate-ranking corpora.

Supports flattened candidate rows and nested candidate rows. Prints an AUC table,
constant Brier per tool, and enforces gates.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any


OBS_TOOLS = {"state.snapshot", "ui.close_window"}
MIN_N = 20
FLOOR = 0.60
EPS = 1e-12


def is_control_tool(tool: str) -> bool:
    return tool == "state.snapshot" or tool.startswith("ui.")


def _warn(msg: str) -> None:
    print(f"WARNING: {msg}", file=sys.stderr)


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    rows = []
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for lineno, line in enumerate(fh, 1):
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError as exc:
                _warn(f"{path}:{lineno}: invalid json: {exc}")
                continue
            if isinstance(obj, dict):
                rows.append(obj)
            else:
                _warn(f"{path}:{lineno}: expected object, got {type(obj).__name__}")
    return rows


def _is_moved(rec: dict[str, Any]) -> bool:
    v = rec.get("verifier_verdict", rec.get("verdict"))
    return v in ("world_changed", "moved")


def _tool_name(rec: dict[str, Any]) -> str:
    tool = rec.get("tool")
    if tool is None:
        cand = rec.get("candidate")
        if isinstance(cand, dict):
            tool = cand.get("tool")
    return str(tool or "unknown")


def _score(rec: dict[str, Any], missing_counter: list[int]) -> float:
    if "score" in rec:
        val = rec.get("score")
    else:
        cand = rec.get("candidate")
        if isinstance(cand, dict) and "score" in cand:
            val = cand.get("score")
        else:
            missing_counter[0] += 1
            return 0.0
    try:
        if val is None:
            missing_counter[0] += 1
            return 0.0
        return float(val)
    except (TypeError, ValueError):
        missing_counter[0] += 1
        return 0.0


def _candidate_records(row: dict[str, Any]) -> list[dict[str, Any]]:
    # Nested candidates format: row has candidates list.
    cands = row.get("candidates")
    if isinstance(cands, list) and cands:
        out = []
        for c in cands:
            if not isinstance(c, dict):
                continue
            # Inherit common row fields when candidate omits them.
            merged = dict(row)
            merged.pop("candidates", None)
            merged.update(c)
            if "candidate" not in merged:
                merged["candidate"] = c
            out.append(merged)
        if out:
            return out

    # Flattened candidate row (may include top-level or nested candidate fields).
    return [row]


def collect_records(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    missing = [0]
    recs = []
    for row in rows:
        for cand in _candidate_records(row):
            rec = {
                "tool": _tool_name(cand),
                "label": 1 if _is_moved(cand) else 0,
                "score": _score(cand, missing),
                "is_legal": cand.get("is_legal", (cand.get("candidate") or {}).get("is_legal")),
            }
            recs.append(rec)
    return recs, missing[0]


def auc_score(labels: list[int], scores: list[float]) -> float | None:
    pos = [s for y, s in zip(labels, scores) if y == 1]
    neg = [s for y, s in zip(labels, scores) if y == 0]
    n_pos, n_neg = len(pos), len(neg)
    if n_pos == 0 or n_neg == 0:
        return None
    # Mann-Whitney U statistic; average ranks for ties.
    pairs = [(s, 1) for s in pos] + [(s, 0) for s in neg]
    pairs.sort(key=lambda x: x[0])
    rank = 1
    i = 0
    rank_sum_pos = 0.0
    while i < len(pairs):
        j = i
        while j + 1 < len(pairs) and pairs[j + 1][0] == pairs[i][0]:
            j += 1
        # ranks rank..rank+(j-i) average
        avg_rank = rank + (j - i) / 2.0
        for k in range(i, j + 1):
            if pairs[k][1] == 1:
                rank_sum_pos += avg_rank
        rank += (j - i + 1)
        i = j + 1
    u_pos = rank_sum_pos - n_pos * (n_pos + 1) / 2.0
    return u_pos / (n_pos * n_neg)


def constant_brier(labels: list[int]) -> float:
    if not labels:
        return 0.0
    p = sum(labels) / len(labels)
    return p * (1.0 - p)


def fmt_auc(auc: float | None) -> str:
    if auc is None:
        return "NA"
    return f"{auc:.4f}"


def is_at_chance(auc: float | None) -> bool:
    return auc is not None and abs(auc - 0.5) <= EPS


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("path", nargs="?", default="corpus/generated/val.jsonl",
                    help="Input JSONL path (default: corpus/generated/val.jsonl)")
    ap.add_argument("--min-n", type=int, default=MIN_N, help=f"Supported-tool minimum n (default: {MIN_N})")
    ap.add_argument("--floor", type=float, default=FLOOR, help=f"AUC gate floor (default: {FLOOR})")
    args = ap.parse_args()

    path = Path(args.path)
    if not path.exists():
        print(f"ERROR: file not found: {path}", file=sys.stderr)
        return 1

    rows = load_jsonl(path)
    records, missing_scores = collect_records(rows)
    if missing_scores:
        _warn(f"{missing_scores} candidate(s) missing score; used 0.0")

    by_tool: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for rec in records:
        by_tool[rec["tool"]].append(rec)

    tool_rows = []
    for tool, recs in sorted(by_tool.items()):
        labels = [r["label"] for r in recs]
        scores = [r["score"] for r in recs]
        n = len(recs)
        n_pos = sum(labels)
        n_neg = n - n_pos
        base = n_pos / n if n else 0.0
        auc = auc_score(labels, scores)
        cb = constant_brier(labels)
        supported = n >= args.min_n
        control = is_control_tool(tool)
        excluded = control
        tool_rows.append({
            "tool": tool,
            "n": n,
            "pos": n_pos,
            "neg": n_neg,
            "base_rate": base,
            "auc": auc,
            "const_brier": cb,
            "supported": supported,
            "control": control,
            "weak_gate_excluded": control,
            "excluded_from_aggregate": excluded,
        })

    # Table
    headers = ["tool", "n", "pos", "neg", "base", "auc", "const_brier", "supported", "control", "weak_gate"]
    print("\t".join(headers))
    for r in tool_rows:
        print("\t".join([
            r["tool"],
            str(r["n"]),
            str(r["pos"]),
            str(r["neg"]),
            f"{r['base_rate']:.4f}",
            fmt_auc(r["auc"]),
            f"{r['const_brier']:.4f}",
            "yes" if r["supported"] else "no",
            "yes" if r["control"] else "no",
            "no" if r["weak_gate_excluded"] else "yes",
        ]))

    supported_rows = [r for r in tool_rows if r["supported"]]
    aggregate_rows = [r for r in supported_rows if not r["excluded_from_aggregate"]]
    gate_rows = [r for r in supported_rows if not r.get("weak_gate_excluded")]

    # Aggregate AUC over non-excluded supported tools, pooled.
    agg_labels, agg_scores = [], []
    for r in tool_rows:
        if r["excluded_from_aggregate"]:
            continue
        if not r["supported"]:
            continue
        for rec in by_tool[r["tool"]]:
            agg_labels.append(rec["label"])
            agg_scores.append(rec["score"])
    agg_auc = auc_score(agg_labels, agg_scores)
    agg_cb = constant_brier(agg_labels)
    control_tools = sorted([r["tool"] for r in tool_rows if r.get("control")])
    print()
    print(f"aggregate_excluded={','.join(control_tools) if control_tools else ','.join(sorted(OBS_TOOLS))}")
    print(f"aggregate_n={len(agg_labels)} aggregate_pos={sum(agg_labels)} aggregate_neg={len(agg_labels)-sum(agg_labels)}")
    print(f"aggregate_auc={fmt_auc(agg_auc)} aggregate_const_brier={agg_cb:.4f}")
    print(f"supported_tools={len(supported_rows)} aggregate_tools={len(aggregate_rows)} weak_gate_tools={len(gate_rows)}")

    if not gate_rows:
        print("GATE: FAIL reason=no_weak_gate_tool")
        return 1

    all_at_chance = all(is_at_chance(r["auc"]) for r in gate_rows)
    below_floor = [r["tool"] for r in gate_rows if r["auc"] is None or r["auc"] < args.floor]
    if below_floor:
        print(f"GATE: FAIL floor={args.floor:.2f} below_floor={','.join(below_floor)}")
    else:
        print(f"GATE: PASS floor={args.floor:.2f}")
    if all_at_chance:
        print("GATE: FAIL reason=every_weak_gate_tool_at_chance")
        return 2
    if below_floor:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
