"""Train SweetLayerRouter with knowledge distillation toward baseline weights.

Adds an L2 penalty toward the shipped ONNX weights, so the model stays close
to what works for the 4 common tools while adapting for rare tools using
sim data (rare tools only) + synthetic rows for zero-example tools.

Gate: mean per-class recall over val-supported tools must improve AND
overall val_acc must not regress more than 0.003.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import torch
import onnx
from onnx import numpy_helper

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from ai.train_tool_policy_31 import (
    DATA_DIR, MODELS_DIR, SweetLayerRouter, ece, export_onnx,
    load_tool_names, per_class, TOOL_FEATURE_PRIORS,
)

ONNX_PATH = MODELS_DIR / "tool_policy_31.onnx"
SIDECAR_PATH = MODELS_DIR / "tool_policy_31.json"
CANDIDATE_ONNX = MODELS_DIR / "tool_policy_31.candidate.onnx"
ACC_TOLERANCE = 0.003

SYNTHETIC_TOOLS = [
    "hdv.buy", "inv.equip", "hdv.prices", "tap.interactive", "ui.tap",
    "ui.icons", "shop.buy", "ui.close_window", "ui.accept_window", "ui.press_escape",
]

SYNTHETIC_PRIORS: Dict[str, List[Tuple[int, float]]] = {
    "hdv.buy": [(32, 1.0), (34, 1.0), (31, 0.5)],
    "inv.equip": [(34, 1.0), (7, 0.25)],
    "hdv.prices": [(32, 1.0)],
    "tap.interactive": [(33, 1.0), (14, 0.5)],
    "ui.tap": [(40, 1.0), (33, 0.5)],
    "ui.icons": [(33, 0.5)],
    "shop.buy": [(31, 1.0), (40, 0.5)],
    "ui.close_window": [(33, 0.25), (40, 0.5)],
    "ui.accept_window": [(33, 0.25), (40, 0.5)],
    "ui.press_escape": [(40, 0.5)],
}


def read_jsonl_xy(path: Path) -> Tuple[np.ndarray, np.ndarray]:
    xs: List[List[float]] = []
    ys: List[int] = []
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            row = json.loads(line)
            xs.append([float(v) for v in row["x"]])
            ys.append(int(row["y"]))
    return np.asarray(xs, dtype="float32"), np.asarray(ys, dtype="int64")


def load_onnx_state_dict(path: Path) -> Dict[str, torch.Tensor]:
    m = onnx.load(str(path))
    state: Dict[str, torch.Tensor] = {}
    for init in m.graph.initializer:
        state[init.name] = torch.from_numpy(numpy_helper.to_array(init).copy())
    return state


def evaluate(model: SweetLayerRouter, x: np.ndarray, y: np.ndarray,
             tool_names: List[str]) -> Dict[str, Any]:
    model.eval()
    with torch.no_grad():
        logits = model(torch.from_numpy(x)).numpy()
    probs = np.exp(logits - logits.max(axis=1, keepdims=True))
    probs /= probs.sum(axis=1, keepdims=True)
    acc = float((logits.argmax(1) == y).mean())
    rows = per_class(probs, y, tool_names)
    supported = [r for r in rows if r["support"] > 0]
    return {
        "acc": acc, "ece": ece(probs, y), "per_class": rows,
        "mean_recall": float(np.mean([r["recall"] for r in supported])) if supported else 0.0,
        "macro_f1": float(np.mean([r["f1"] for r in supported])) if supported else 0.0,
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Distill tool_policy_31 toward baseline while adapting rare tools")
    ap.add_argument("--sim-dir", type=Path, required=True)
    ap.add_argument("--epochs", type=int, default=30)
    ap.add_argument("--batch", type=int, default=512)
    ap.add_argument("--lr", type=float, default=5e-4)
    ap.add_argument("--weight-decay", type=float, default=1e-4)
    ap.add_argument("--label-smoothing", type=float, default=0.05)
    ap.add_argument("--class-weight", choices=("none", "sqrt", "inv"), default="sqrt")
    ap.add_argument("--distill-l2", type=float, default=0.1)
    ap.add_argument("--synthetic-per-tool", type=int, default=2000)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--device", default="cpu")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    random.seed(args.seed)
    np.random.seed(args.seed)
    torch.manual_seed(args.seed)
    device = "cuda" if args.device == "auto" and torch.cuda.is_available() else args.device

    if not ONNX_PATH.exists() or not SIDECAR_PATH.exists():
        raise SystemExit(f"missing {ONNX_PATH} or {SIDECAR_PATH}")
    with SIDECAR_PATH.open(encoding="utf-8") as fh:
        sidecar = json.load(fh)
    baseline_acc = float(sidecar["val_accuracy"])

    baseline_state = load_onnx_state_dict(ONNX_PATH)

    tx, ty = read_jsonl_xy(DATA_DIR / "train.jsonl")
    vx_orig, vy_orig = read_jsonl_xy(DATA_DIR / "val.jsonl")
    tool_names = load_tool_names()
    n_tools = len(tool_names)
    width = tx.shape[1]

    # Sim data — rare tools only (<200 real examples)
    real_counts: Dict[int, int] = {}
    for yi in ty:
        real_counts[int(yi)] = real_counts.get(int(yi), 0) + 1
    rare_tools = {i for i, c in real_counts.items() if c < 200}

    sim_train = args.sim_dir / "train.jsonl"
    sim_val = args.sim_dir / "val.jsonl"
    if sim_train.exists():
        stx_all, sty_all = read_jsonl_xy(sim_train)
        stx_f, sty_f = [], []
        for x, y in zip(stx_all, sty_all):
            if int(y) in rare_tools:
                stx_f.append(x); sty_f.append(int(y))
        if stx_f:
            tx = np.concatenate([tx, np.asarray(stx_f, dtype="float32")], axis=0)
            ty = np.concatenate([ty, np.asarray(sty_f, dtype="int64")], axis=0)
            print("sim train (rare tools only): +%d rows" % len(sty_f))
    if sim_val.exists():
        svx_all, svy_all = read_jsonl_xy(sim_val)
        svx_f, svy_f = [], []
        for x, y in zip(svx_all, svy_all):
            if int(y) in rare_tools:
                svx_f.append(x); svy_f.append(int(y))
        if svx_f:
            vx = np.concatenate([vx_orig, np.asarray(svx_f, dtype="float32")], axis=0)
            vy = np.concatenate([vy_orig, np.asarray(svy_f, dtype="int64")], axis=0)
            print("sim val (rare tools only): +%d rows" % len(svy_f))
    else:
        vx, vy = vx_orig, vy_orig

    # Synthetic rows for zero-example tools
    real_tool_set = set(int(y) for y in ty) | set(int(y) for y in vy)
    synthetic_rows: List[Tuple[List[float], int]] = []
    rng = random.Random(args.seed)
    for t in SYNTHETIC_TOOLS:
        i = tool_names.index(t)
        if i in real_tool_set:
            continue
        for _ in range(args.synthetic_per_tool):
            x = [0.0] * width
            for dim, val in SYNTHETIC_PRIORS.get(t, []):
                if dim < width:
                    x[dim] = val
            for dim in range(width):
                if rng.random() < 0.05:
                    x[dim] = rng.choice([0.0, 0.25, 0.5, 1.0])
            synthetic_rows.append((x, i))
    if synthetic_rows:
        sx = np.asarray([r[0] for r in synthetic_rows], dtype="float32")
        sy = np.asarray([r[1] for r in synthetic_rows], dtype="int64")
        tx = np.concatenate([tx, sx], axis=0)
        ty = np.concatenate([ty, sy], axis=0)
        print("added %d synthetic rows for %d missing tools"
              % (len(sy), len(set(r[1] for r in synthetic_rows))))

    print("train %d  val(merged) %d  val(orig) %d  tools %d  device %s"
          % (len(ty), len(vy), len(vy_orig), n_tools, device))

    model = SweetLayerRouter(width, n_tools,
                             hidden=int(sidecar["router_hidden"]),
                             expert_hidden=int(sidecar["expert_hidden"]))
    model.load_state_dict(baseline_state)
    model.to(device)

    tX = torch.from_numpy(tx).to(device)
    tY = torch.from_numpy(ty).to(device)
    vX = torch.from_numpy(vx).to(device)
    vY = torch.from_numpy(vy).to(device)

    baseline_params: Dict[str, torch.Tensor] = {}
    for name, param in baseline_state.items():
        if name in model.state_dict():
            baseline_params[name] = param.to(device).detach()

    opt = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=args.weight_decay)
    steps_per_epoch = max(1, math.ceil(tX.shape[0] / args.batch))
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=args.epochs * steps_per_epoch)

    best = {"acc": -1.0, "recall": -1.0, "state": None, "epoch": 0}
    started = time.time()

    for epoch in range(1, args.epochs + 1):
        model.train()
        total = 0.0
        n_batches = 0
        perm = np.random.permutation(tX.shape[0])
        for i in range(steps_per_epoch):
            idx = perm[i * args.batch:(i + 1) * args.batch]
            if len(idx) == 0:
                break
            xb = tX[idx]; yb = tY[idx]
            opt.zero_grad(set_to_none=True)
            logits = model(xb)
            cw = None
            if args.class_weight != "none":
                counts = np.bincount(ty, minlength=n_tools).astype("float64")
                seen = counts > 0
                power = 0.5 if args.class_weight == "sqrt" else 1.0
                w = np.zeros_like(counts)
                w[seen] = (counts[seen].sum() / counts[seen]) ** power
                w[seen] *= len(ty) / max(1e-9, (w[seen] * counts[seen]).sum())
                cw = torch.from_numpy(w.astype("float32")).to(device)
            ce_loss = torch.nn.functional.cross_entropy(logits, yb, weight=cw,
                                                        label_smoothing=args.label_smoothing)
            distill_loss = 0.0
            if args.distill_l2 > 0:
                for name, param in model.named_parameters():
                    if name in baseline_params:
                        distill_loss = distill_loss + ((param - baseline_params[name]) ** 2).sum()
                distill_loss = args.distill_l2 * distill_loss / len(baseline_params)
            loss = ce_loss + distill_loss
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            opt.step(); sched.step()
            total += float(loss.detach()) * len(idx); n_batches += 1

        model.eval()
        val = evaluate(model, vx, vy, [None] * n_tools)
        print("  epoch %2d/%d  loss %.4f  val_acc %.4f  mean_recall %.4f%s"
              % (epoch, args.epochs, total / max(1, n_batches * args.batch),
                 val["acc"], val["mean_recall"],
                 " *" if (val["acc"] > best["acc"] or val["mean_recall"] > best["recall"]) else ""), flush=True)
        if val["acc"] > best["acc"] or val["mean_recall"] > best["recall"]:
            best = {"acc": val["acc"], "recall": val["mean_recall"], "epoch": epoch,
                    "state": {k: v.detach().clone() for k, v in model.state_dict().items()}}

    if best["state"] is not None:
        model.load_state_dict(best["state"])
    model.eval()

    # Baseline for comparison
    base_model = SweetLayerRouter(width, n_tools,
                                  hidden=int(sidecar["router_hidden"]),
                                  expert_hidden=int(sidecar["expert_hidden"]))
    base_model.load_state_dict(baseline_state); base_model.eval()
    base = evaluate(base_model, vx_orig, vy_orig, tool_names)

    new = evaluate(model, vx_orig, vy_orig, tool_names)
    print("\nbaseline (shipped ONNX): val_acc %.4f  mean_recall %.4f  macro_f1 %.4f"
          % (base["acc"], base["mean_recall"], base["macro_f1"]))
    print("distilled: val_acc %.4f  ece %.4f  mean_recall %.4f  macro_f1 %.4f  best_epoch %d  %ss"
          % (new["acc"], new["ece"], new["mean_recall"], new["macro_f1"],
             best["epoch"], round(time.time() - started, 1)))

    recall_ok = new["mean_recall"] > base["mean_recall"]
    acc_ok = new["acc"] >= baseline_acc - ACC_TOLERANCE
    print("\ngate: val_acc %.4f >= %.4f - %.4f -> %s | mean_recall %.4f > %.4f -> %s"
          % (new["acc"], baseline_acc, ACC_TOLERANCE, acc_ok,
             new["mean_recall"], base["mean_recall"], recall_ok))

    print("\nper-class deltas (val):")
    base_by_tool = {r["tool"]: r for r in base["per_class"]}
    for r in new["per_class"]:
        b = base_by_tool.get(r["tool"])
        if b is None:
            continue
        d_recall = r["recall"] - b["recall"]
        flag = "  <-- worse" if d_recall < -0.05 else ""
        print("  %-22s support %4d  recall %.3f -> %.3f (%+.3f)%s"
              % (r["tool"], r["support"], b["recall"], r["recall"], d_recall, flag))

    if args.dry_run:
        print("\ndry-run: nothing written")
        return 0 if (acc_ok and recall_ok) else 1
    if not (acc_ok and recall_ok):
        print("\nGATE FAILED: shipped model untouched")
        return 1

    export_onnx(model, width, n_tools, CANDIDATE_ONNX)
    import onnxruntime as ort
    sess = ort.InferenceSession(str(CANDIDATE_ONNX), providers=["CPUExecutionProvider"])
    out = sess.run(None, {"features": np.zeros((1, width), dtype=np.float32)})[0]
    assert out.shape == (1, n_tools), f"candidate output {out.shape} != (1, {n_tools})"

    CANDIDATE_ONNX.replace(ONNX_PATH)
    sidecar.update({
        "val_accuracy": round(new["acc"], 4),
        "train_accuracy": round(float((model(tX).argmax(1).numpy() == ty).mean()), 4),
        "ece": round(new["ece"], 4), "best_epoch": int(best["epoch"]),
        "lr": args.lr, "batch": args.batch, "epochs": args.epochs,
        "label_smoothing": args.label_smoothing, "weight_decay": args.weight_decay,
        "class_weight": args.class_weight, "distill_l2": args.distill_l2,
        "finetuned_from": "tool_policy_31.onnx (distillation + rare-tool sim + synthetic)",
        "mean_recall": round(new["mean_recall"], 4), "macro_f1": round(new["macro_f1"], 4),
        "synthetic_per_tool": args.synthetic_per_tool,
        "synthetic_tools": [t for t in SYNTHETIC_TOOLS if tool_names.index(t) not in real_tool_set],
    })
    SIDECAR_PATH.write_text(json.dumps(sidecar, indent=2), encoding="utf-8")
    print("\nwrote %s and %s" % (ONNX_PATH.name, SIDECAR_PATH.name))
    return 0


if __name__ == "__main__":
    try:
        code = main()
    except SystemExit as exc:
        code = int(exc.code or 0)
    except Exception as exc:
        print("FAILED: %s" % exc, file=sys.stderr)
        code = 1
    sys.exit(code)
