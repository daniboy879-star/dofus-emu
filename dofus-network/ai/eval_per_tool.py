"""Evaluate tool_policy_31.onnx per-tool recall.

Reports per-tool precision/recall/F1 on the original val.jsonl plus any extra
val JSONL. The gate is per-tool recall (especially rare tools), not overall
accuracy — a model can score 0.91 while being useless for 10 tools.

Usage:
  python ai/eval_per_tool.py [--model models/tool_policy_31.onnx] [--extra-val path]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

try:
    import onnxruntime as ort
except ImportError as exc:  # pragma: no cover
    raise SystemExit("onnxruntime required: pip install onnxruntime") from exc

from ai.train_tool_policy_31 import (  # noqa: E402
    DATA_DIR,
    MODELS_DIR,
    load_tool_names,
)
from ai.finetune_tool_policy_31 import read_jsonl_xy  # noqa: E402


def per_class(probs: np.ndarray, labels: np.ndarray, tools: List[str],
              minimum: int = 1) -> List[Dict[str, Any]]:
    pred = probs.argmax(axis=1)
    out = []
    for i, name in enumerate(tools):
        support = int((labels == i).sum())
        hit = int(((pred == i) & (labels == i)).sum())
        fired = int((pred == i).sum())
        if support < minimum and fired == 0:
            continue
        recall = hit / support if support else 0.0
        precision = hit / fired if fired else 0.0
        f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0
        out.append({"tool": name, "support": support, "predicted": fired,
                    "recall": round(recall, 3), "precision": round(precision, 3),
                    "f1": round(f1, 3)})
    return out


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--model", type=Path, default=MODELS_DIR / "tool_policy_31.onnx",
                    help="ONNX model to evaluate")
    ap.add_argument("--extra-val", type=Path, default=None,
                    help="extra val JSONL to also report on")
    ap.add_argument("--sidecar", type=Path, default=MODELS_DIR / "tool_policy_31.json",
                    help="model sidecar JSON for tool order")
    args = ap.parse_args(argv)

    model_path = args.model
    sess = ort.InferenceSession(str(model_path), providers=["CPUExecutionProvider"])

    with args.sidecar.open(encoding="utf-8") as fh:
        sidecar = json.load(fh)
    tools = sidecar["tools"]
    n_tools = len(tools)
    width = sidecar["features"]

    tx, ty = read_jsonl_xy(DATA_DIR / "train.jsonl")
    vx, vy = read_jsonl_xy(DATA_DIR / "val.jsonl")

    def eval_split(x: np.ndarray, y: np.ndarray, label: str) -> None:
        dummy = x.astype(np.float32)
        logits = sess.run(None, {"features": dummy})[0]
        probs = np.exp(logits - logits.max(axis=1, keepdims=True))
        probs /= probs.sum(axis=1, keepdims=True)
        acc = float((logits.argmax(1) == y).mean())
        rows = per_class(probs, y, tools)
        supported = [r for r in rows if r["support"] > 0]
        mean_recall = float(np.mean([r["recall"] for r in supported])) if supported else 0.0
        macro_f1 = float(np.mean([r["f1"] for r in supported])) if supported else 0.0
        zero_recall = [r["tool"] for r in supported if r["recall"] == 0.0]
        print(f"\n=== {label} ({len(y)} rows, {n_tools} tools) ===")
        print(f"overall acc: {acc:.4f}  mean_recall: {mean_recall:.4f}  macro_f1: {macro_f1:.4f}")
        print(f"zero-recall tools ({len(zero_recall)}): {', '.join(zero_recall) if zero_recall else 'none'}")
        print()
        print(f"{'tool':22s} {'support':>8s} {'predicted':>10s} {'recall':>8s} {'precision':>10s} {'f1':>8s}")
        for r in rows:
            if r["support"] == 0 and r["predicted"] == 0:
                continue
            flag = "  <-- ZERO RECALL" if r["recall"] == 0.0 and r["support"] > 0 else ""
            print(f"{r['tool']:22s} {r['support']:8d} {r['predicted']:10d} "
                  f"{r['recall']:8.3f} {r['precision']:10.3f} {r['f1']:8.3f}{flag}")

    eval_split(vx, vy, "original val.jsonl")
    if args.extra_val and args.extra_val.exists():
        ex, ey = read_jsonl_xy(args.extra_val)
        eval_split(ex, ey, f"extra val: {args.extra_val.name}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
