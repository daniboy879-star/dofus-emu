"""Calibration report for predicted probabilities over logged decisions.

Grounded in the repo's existing calibration surfaces:
- ``agent/calibration.py`` computes ECE/MCE/Brier/log loss/AUC and reliability bins
  for foresight move probabilities.
- ``tools/cond_label_report.py`` inspects label degeneracy in generated corpora.
- ``dofus-network/tools/ope_probe.py`` reports overlap/effective sample diagnostics
  before trusting off-policy estimates.

This tool reports calibration quality by slice, compares against simple baselines,
and emits reliability bins. It is intentionally a skeleton: it makes the metrics and
required inputs explicit, while tolerating incomplete corpora.

Usage:
    python tools/calibration_report.py --data corpus/generated/val.jsonl --json
    python tools/calibration_report.py --data path/to/file.jsonl --score prob --label moved
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATA = REPO_ROOT / "corpus" / "generated" / "val.jsonl"

SCORE_CANDIDATES = (
    "score",
    "prob",
    "p",
    "pred",
    "prediction",
    "move_prob",
    "confidence",
    "pred_prob",
)
LABEL_CANDIDATES = (
    "label",
    "moved",
    "progress",
    "advance",
    "success",
    "ok",
)
MASK_CANDIDATES = (
    "mask",
    "legal_mask",
    "action_mask",
    "is_legal",
    "legal",
)


def _iter_rows(path: Path) -> Iterable[Dict[str, Any]]:
    if not path.is_file():
        return
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict):
                yield row


def _as_bool(value: Any) -> Optional[bool]:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if value in (0, 1):
            return bool(value)
    if isinstance(value, str):
        low = value.strip().lower()
        if low in {"1", "true", "yes", "y"}:
            return True
        if low in {"0", "false", "no", "n"}:
            return False
    return None


def _as_float(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return float(int(value))
    if isinstance(value, (int, float)):
        v = float(value)
        if math.isfinite(v):
            return v
    return None


def detect_score_field(rows: Sequence[Dict[str, Any]], explicit: Optional[str]) -> Optional[str]:
    if explicit:
        return explicit
    for key in SCORE_CANDIDATES:
        for row in rows[:200]:
            v = _as_float(row.get(key))
            if v is not None and 0.0 <= v <= 1.0:
                return key
    return None


def label_from_row(row: Dict[str, Any], explicit: Optional[str]) -> Optional[int]:
    if explicit:
        value = row.get(explicit)
        b = _as_bool(value)
        if b is not None:
            return int(b)
        f = _as_float(value)
        if f is not None:
            if 0.0 <= f <= 1.0:
                return int(f >= 0.5)
        return None

    for key in LABEL_CANDIDATES:
        if key in row:
            b = _as_bool(row.get(key))
            if b is not None:
                return int(b)
    verdict = row.get("verifier_verdict", row.get("verdict"))
    if isinstance(verdict, str):
        if verdict in {"world_changed", "moved", "advanced", "success"}:
            return 1
        if verdict in {"no_change", "failed", "blocked", "error"}:
            return 0
    return None


def detect_mask_field(rows: Sequence[Dict[str, Any]], explicit: Optional[str]) -> Optional[str]:
    if explicit:
        return explicit
    for key in MASK_CANDIDATES:
        for row in rows[:200]:
            if key in row:
                return key
    return None


def mask_from_row(row: Dict[str, Any], field: Optional[str]) -> Optional[float]:
    if not field:
        return None
    value = row.get(field)
    b = _as_bool(value)
    if b is not None:
        return float(int(b))
    f = _as_float(value)
    if f is not None:
        # Interpret 0/1 or probability-like mask as eligibility/prior mass.
        return max(0.0, min(1.0, f))
    return None


def slice_value(row: Dict[str, Any], key: str) -> str:
    value = row.get(key)
    if value is None and key == "label":
        label = label_from_row(row, None)
        return "unknown" if label is None else str(label)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float, str)):
        return str(value)
    if isinstance(value, dict):
        # Keep slices compact and deterministic.
        for k in ("kind", "status", "type", "name"):
            if k in value:
                return f"{k}={value[k]}"
        return "dict"
    if isinstance(value, list):
        return f"list[{len(value)}]"
    return type(value).__name__


def ece(probs: Sequence[float], labels: Sequence[int], bins: int = 10) -> Optional[float]:
    if not probs:
        return None
    total = 0.0
    n = len(probs)
    for b in range(bins):
        lo, hi = b / bins, (b + 1) / bins
        idx = [i for i, p in enumerate(probs) if (p >= lo and (p < hi if hi < 1.0 else p <= hi))]
        if not idx:
            continue
        mean_p = sum(probs[i] for i in idx) / len(idx)
        mean_y = sum(labels[i] for i in idx) / len(idx)
        total += (len(idx) / n) * abs(mean_p - mean_y)
    return total


def brier(probs: Sequence[float], labels: Sequence[int]) -> Optional[float]:
    if not probs:
        return None
    return sum((p - y) ** 2 for p, y in zip(probs, labels)) / len(probs)


def reliability_bins(probs: Sequence[float], labels: Sequence[int], bins: int = 10) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for b in range(bins):
        lo, hi = b / bins, (b + 1) / bins
        idx = [i for i, p in enumerate(probs) if (p >= lo and (p < hi if hi < 1.0 else p <= hi))]
        if not idx:
            continue
        rows.append({
            "bin_lo": round(lo, 3),
            "bin_hi": round(hi, 3),
            "n": len(idx),
            "mean_pred": round(sum(probs[i] for i in idx) / len(idx), 6),
            "frac_pos": round(sum(labels[i] for i in idx) / len(idx), 6),
            "gap": round(abs((sum(probs[i] for i in idx) / len(idx))
                             - (sum(labels[i] for i in idx) / len(idx))), 6),
        })
    return rows


def constant_baselines(labels: Sequence[int]) -> Dict[str, Any]:
    if not labels:
        return {}
    n = len(labels)
    base_rate = sum(labels) / n
    baselines = {}
    for name, p in ("base_rate", base_rate), ("always_0", 0.0), ("always_1", 1.0):
        probs = [p] * n
        baselines[name] = {
            "prob": round(p, 6),
            "brier": round(brier(probs, labels) or 0.0, 6),
            "ece": round(ece(probs, labels) or 0.0, 6),
        }
    return baselines


def mask_baseline(labels: Sequence[int], masks: Sequence[Optional[float]]) -> Optional[Dict[str, Any]]:
    paired = [(y, m) for y, m in zip(labels, masks) if m is not None]
    if not paired:
        return None
    ys = [y for y, _ in paired]
    ms = [float(m) for _, m in paired]
    # Mask baseline: use eligibility/mask signal as probability proxy, clipped to [0,1].
    # For binary is_legal masks this tests whether legality alone explains the label.
    b = brier(ms, ys)
    e = ece(ms, ys)
    return {
        "n": len(ys),
        "mean_mask": round(sum(ms) / len(ms), 6),
        "brier": round(b or 0.0, 6),
        "ece": round(e or 0.0, 6),
        "note": "Mask baseline uses the selected mask/eligibility field as a probability proxy.",
    }


def summarize_slice(probs: Sequence[float], labels: Sequence[int], bins: int) -> Dict[str, Any]:
    n = len(labels)
    pos = sum(labels)
    out: Dict[str, Any] = {
        "n": n,
        "positives": pos,
        "base_rate": round(pos / n, 6) if n else None,
    }
    if probs:
        out["mean_pred"] = round(sum(probs) / n, 6)
        out["brier"] = round(brier(probs, labels) or 0.0, 6)
        out["ece"] = round(ece(probs, labels) or 0.0, 6)
        out["reliability_bins"] = reliability_bins(probs, labels, bins=bins)
    return out


def build_report(rows: Sequence[Dict[str, Any]], score_field: Optional[str], label_field: Optional[str],
                 mask_field: Optional[str], slice_fields: Sequence[str], bins: int) -> Dict[str, Any]:
    labels: List[int] = []
    probs: List[float] = []
    masks: List[Optional[float]] = []
    kept_rows: List[Dict[str, Any]] = []
    skipped_no_label = 0
    skipped_no_score = 0

    for row in rows:
        label = label_from_row(row, label_field)
        if label is None:
            skipped_no_label += 1
            continue
        score = _as_float(row.get(score_field)) if score_field else None
        if score_field and score is None:
            skipped_no_score += 1
            continue
        if score is not None:
            score = max(0.0, min(1.0, score))
            probs.append(score)
        labels.append(label)
        masks.append(mask_from_row(row, mask_field))
        kept_rows.append(row)

    has_scores = bool(score_field) and len(probs) == len(labels) and len(labels) > 0
    report: Dict[str, Any] = {
        "rows_total": len(rows),
        "rows_used": len(labels),
        "skipped_no_label": skipped_no_label,
        "skipped_no_score": skipped_no_score,
        "score_field": score_field,
        "label_field": label_field or "auto(verdict/moved/label)",
        "mask_field": mask_field,
        "has_scores": has_scores,
    }

    if not labels:
        report["status"] = "no_labeled_rows"
        report["note"] = "No rows with a detectable label were found."
        return report

    report["overall"] = summarize_slice(probs if has_scores else [], labels, bins)
    report["constant_baselines"] = constant_baselines(labels)
    mask_base = mask_baseline(labels, masks)
    if mask_base is not None:
        report["mask_baseline"] = mask_base

    slices: Dict[str, Any] = {}
    for field in slice_fields:
        groups: Dict[str, Dict[str, List[Any]]] = {}
        for row, y, p, m in zip(kept_rows, labels, probs if has_scores else [None] * len(labels), masks):
            key = slice_value(row, field)
            g = groups.setdefault(key, {"labels": [], "probs": [], "masks": []})
            g["labels"].append(y)
            if p is not None:
                g["probs"].append(float(p))
            g["masks"].append(m)
        slice_report = {}
        for key, g in sorted(groups.items(), key=lambda kv: (-len(kv[1]["labels"]), kv[0]))[:50]:
            ys = g["labels"]
            ps = g["probs"] if has_scores else []
            entry = summarize_slice(ps, ys, bins)
            mb = mask_baseline(ys, g["masks"])
            if mb is not None:
                entry["mask_baseline"] = mb
            slice_report[key] = entry
        slices[field] = slice_report
    report["slices"] = slices

    if not has_scores:
        report["status"] = "no_scores"
        report["note"] = (
            "No score/probability field found; ECE/Brier/reliability require predicted probabilities. "
            "Label distributions and constant/mask baselines are reported."
        )
    else:
        report["status"] = "ok"
    return report


def render_text(report: Dict[str, Any]) -> str:
    lines = []
    lines.append("== Calibration report")
    lines.append(f"rows: total={report.get('rows_total')} used={report.get('rows_used')} "
                 f"skipped_no_label={report.get('skipped_no_label')} skipped_no_score={report.get('skipped_no_score')}")
    lines.append(f"score_field={report.get('score_field')} label_field={report.get('label_field')} mask_field={report.get('mask_field')}")
    note = report.get("note")
    if note:
        lines.append(f"note: {note}")
    overall = report.get("overall") or {}
    if overall:
        lines.append("overall: " + ", ".join(f"{k}={v}" for k, v in overall.items() if k != "reliability_bins"))
    cb = report.get("constant_baselines") or {}
    for name, row in cb.items():
        lines.append(f"baseline.{name}: prob={row['prob']} brier={row['brier']} ece={row['ece']}")
    mb = report.get("mask_baseline")
    if mb:
        lines.append(f"baseline.mask: n={mb['n']} mean_mask={mb['mean_mask']} brier={mb['brier']} ece={mb['ece']}")
    for field, groups in (report.get("slices") or {}).items():
        lines.append(f"[slice {field}]")
        for key, row in list(groups.items())[:10]:
            parts = [f"n={row['n']}", f"base_rate={row.get('base_rate')}"]
            if "brier" in row:
                parts += [f"brier={row['brier']}", f"ece={row['ece']}"]
            lines.append(f"  - {key}: " + " ".join(parts))
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--data", default=str(DEFAULT_DATA), help="JSONL file with predictions/labels")
    p.add_argument("--score", default=None, help="Score/probability field name (auto-detect if omitted)")
    p.add_argument("--label", default=None, help="Label field name (auto-detect if omitted)")
    p.add_argument("--mask", default=None, help="Mask/eligibility field name for mask baseline")
    p.add_argument("--slice", action="append", default=None, help="Row field to slice by (repeatable)")
    p.add_argument("--bins", type=int, default=10, help="Reliability bins (default: 10)")
    p.add_argument("--json", action="store_true", help="Emit JSON report")
    p.add_argument("--out", default=None, help="Write JSON report to file")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    path = Path(args.data)
    rows = list(_iter_rows(path))
    score_field = detect_score_field(rows, args.score)
    mask_field = detect_mask_field(rows, args.mask)
    slice_fields = args.slice or ["tool", "is_legal", "verdict", "activity"]
    report = build_report(rows, score_field, args.label, mask_field, slice_fields, max(1, args.bins))
    report["data"] = str(path)

    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False))
    else:
        print(render_text(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
