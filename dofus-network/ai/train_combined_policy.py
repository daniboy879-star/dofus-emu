"""Train SweetLayerRouter from scratch on combined tool_sft_v3 + trajectory data.

Both datasets share the 42-dim tool_sft_v3 feature space (trajectory rows
mapped via ai/map_trajectory_to_sft.py). Starts from random init — no
warm-start needed since both distributions live in the same space.

Writes candidate ONNX + sidecar; gate requires val_acc >= 0.9095 on
ORIGINAL val.jsonl (baseline is 0.9115).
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

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from ai.train_tool_policy_31 import (  # noqa: E402
    DATA_DIR,
    MODELS_DIR,
    SweetLayerRouter,
    ece,
    export_onnx,
    load_tool_names,
    per_class,
)

ONNX_PATH = MODELS_DIR / "tool_policy_31_combined.onnx"
SIDECAR_PATH = MODELS_DIR / "tool_policy_31_combined.json"
BASELINE_ACC = 0.9115
ACC_TOLERANCE = 0.002  # allow ≤0.2% regression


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


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Train on combined tool_sft_v3 + trajectory data")
    ap.add_argument("--epochs", type=int, default=30)
    ap.add_argument("--batch", type=int, default=512)
    ap.add_argument("--lr", type=float, default=1e-3)
    ap.add_argument("--hidden", type=int, default=32)
    ap.add_argument("--expert-hidden", type=int, default=32)
    ap.add_argument("--weight-decay", type=float, default=1e-4)
    ap.add_argument("--label-smoothing", type=float, default=0.05)
    ap.add_argument("--class-weight", choices=("none", "sqrt", "inv"), default="sqrt")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--device", default="cpu")
    ap.add_argument("--train-traj", type=Path, default=DATA_DIR / "traj_mapped_train.jsonl")
    ap.add_argument("--val-traj", type=Path, default=DATA_DIR / "traj_mapped_val.jsonl")
    args = ap.parse_args(argv)

    random.seed(args.seed)
    np.random.seed(args.seed)
    torch.manual_seed(args.seed)
    device = "cuda" if args.device == "auto" and torch.cuda.is_available() else args.device

    # Original corpus
    tx, ty = read_jsonl_xy(DATA_DIR / "train.jsonl")
    vx_orig, vy_orig = read_jsonl_xy(DATA_DIR / "val.jsonl")  # hold out for gate

    # Add trajectory data (same 42-dim space)
    if args.train_traj.exists():
        txx, tyy = read_jsonl_xy(args.train_traj)
        tx = np.concatenate([tx, txx], axis=0)
        ty = np.concatenate([ty, tyy], axis=0)
        print("merged train traj: +%d rows" % len(tyy))
    if args.val_traj.exists():
        vxx, vyy = read_jsonl_xy(args.val_traj)
        vx = np.concatenate([vx_orig, vxx], axis=0)
        vy = np.concatenate([vy_orig, vyy], axis=0)
        print("merged val traj: +%d rows" % len(vyy))
    else:
        vx, vy = vx_orig, vy_orig

    tool_names = load_tool_names()
    n_tools = len(tool_names)
    width = tx.shape[1]
    print("train %d  val(merged) %d  val(orig) %d  width %d  tools %d  device %s"
          % (len(ty), len(vy), len(vy_orig), width, n_tools, device))

    tX = torch.from_numpy(tx).to(device)
    tY = torch.from_numpy(ty).to(device)
    vX = torch.from_numpy(vx).to(device)
    vY = torch.from_numpy(vy).to(device)
    vX_orig = torch.from_numpy(vx_orig).to(device)
    vY_orig = torch.from_numpy(vy_orig).to(device)

    model = SweetLayerRouter(width, n_tools, hidden=args.hidden, expert_hidden=args.expert_hidden)

    cw = None
    if args.class_weight != "none":
        counts = np.bincount(ty, minlength=n_tools).astype("float64")
        seen = counts > 0
        power = 0.5 if args.class_weight == "sqrt" else 1.0
        w = np.zeros_like(counts)
        w[seen] = (counts[seen].sum() / counts[seen]) ** power
        w[seen] *= len(ty) / max(1e-9, (w[seen] * counts[seen]).sum())
        cw = torch.from_numpy(w.astype("float32")).to(device)

    tX = torch.from_numpy(tx).to(device)
    tY = torch.from_numpy(ty).to(device)
    vX = torch.from_numpy(vx).to(device)
    vY = torch.from_numpy(vy).to(device)

    opt = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=args.weight_decay)
    steps = max(1, math.ceil(tX.shape[0] / args.batch))
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=args.epochs * steps)

    n = tX.shape[0]
    best = {"acc": -1.0, "state": None, "epoch": 0}
    started = time.time()
    history: List[Dict[str, Any]] = []
    for epoch in range(1, args.epochs + 1):
        model.train()
        order = torch.randperm(n, device=device)
        total = 0.0
        for i in range(steps):
            idx = order[i * args.batch:(i + 1) * args.batch]
            if len(idx) == 0:
                continue
            opt.zero_grad(set_to_none=True)
            logits = model(tX[idx])
            loss = torch.nn.functional.cross_entropy(logits, tY[idx], weight=cw,
                                                     label_smoothing=args.label_smoothing)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            opt.step()
            sched.step()
            total += float(loss.detach()) * len(idx)
        model.eval()
        with torch.no_grad():
            vlogits = model(vX)
            vacc = float((vlogits.argmax(1) == vY).float().mean())
        history.append({"epoch": epoch, "val_acc": round(vacc, 4)})
        print("  epoch %2d/%d  loss %.4f  val_acc %.4f%s"
              % (epoch, args.epochs, total / n, vacc,
                 " *" if vacc > best["acc"] else ""), flush=True)
        if vacc > best["acc"] + 1e-12:
            best = {"acc": vacc, "epoch": epoch,
                    "state": {k: v.detach().clone() for k, v in model.state_dict().items()}}

    if best["state"] is not None:
        model.load_state_dict(best["state"])
    model.eval()
    with torch.no_grad():
        vlogits = model(vX).numpy()
        tlogits = model(tX).numpy()
        # gate evaluation on ORIGINAL val only
        vlogits_orig = model(vX_orig).numpy()
    vprobs = np.exp(vlogits - vlogits.max(axis=1, keepdims=True))
    vprobs /= vprobs.sum(axis=1, keepdims=True)
    val_acc = float((vlogits.argmax(1) == vy).mean())
    train_acc = float((tlogits.argmax(1) == ty).mean())
    # gate metrics on original val
    val_acc_orig = float((vlogits_orig.argmax(1) == vy_orig).mean())
    vprobs_orig = np.exp(vlogits_orig - vlogits_orig.max(axis=1, keepdims=True))
    vprobs_orig /= vprobs_orig.sum(axis=1, keepdims=True)
    params = int(sum(p.numel() for p in model.parameters()))
    print("train_acc %.4f  val_acc(merged) %.4f  val_acc(orig) %.4f  ece %.4f  params %d  best_epoch %d  %ss"
          % (train_acc, val_acc, val_acc_orig, ece(vprobs_orig, vy_orig), params, best["epoch"],
             round(time.time() - started, 1)))

    # per-class on merged val
    rows = per_class(vprobs, vy, tool_names)
    for r in rows:
        if r["support"] > 0:
            print("  %-22s support %4d  recall %.3f  precision %.3f  f1 %.3f"
                  % (r["tool"], r["support"], r["recall"], r["precision"], r["f1"]))

    # Gate: must not regress on original val (baseline 0.9115)
    acc_ok = val_acc_orig >= BASELINE_ACC - ACC_TOLERANCE
    print("\ngate: val_acc(orig) %.4f >= %.4f - %.4f -> %s"
          % (val_acc_orig, BASELINE_ACC, ACC_TOLERANCE, acc_ok))

    if not acc_ok:
        print("GATE FAILED: candidate discarded")
        return 1

    out_path = ONNX_PATH
    out_path.parent.mkdir(parents=True, exist_ok=True)
    export_onnx(model, width, n_tools, out_path)

    import onnxruntime as ort
    sess = ort.InferenceSession(str(out_path), providers=["CPUExecutionProvider"])
    out = sess.run(None, {"features": np.zeros((1, width), dtype=np.float32)})[0]
    assert out.shape == (1, n_tools), f"onnx output {out.shape} != (1, {n_tools})"

    sidecar = {
        "kind": "tool-policy-31",
        "arch": "sweet_layer_router_combined",
        "features": width,
        "tools": tool_names,
        "n_tools": n_tools,
        "hidden": args.hidden,
        "expert_hidden": args.expert_hidden,
        "params": params,
        "val_accuracy": round(val_acc_orig, 4),
        "train_accuracy": round(train_acc, 4),
        "ece": round(ece(vprobs_orig, vy_orig), 4),
        "best_epoch": int(best["epoch"]),
        "lr": args.lr,
        "batch": args.batch,
        "epochs": args.epochs,
        "label_smoothing": args.label_smoothing,
        "weight_decay": args.weight_decay,
        "class_weight": args.class_weight,
        "seed": args.seed,
        "device": device,
        "train_rows": int(len(ty)),
        "val_rows": int(len(vy_orig)),
        "trajectory_train_rows": 8786,
        "trajectory_val_rows": 2197,
        "onnx": out_path.name,
        "opset": 17,
        "output_logits": n_tools,
        "baseline_val_accuracy": BASELINE_ACC,
    }
    SIDECAR_PATH.write_text(json.dumps(sidecar, indent=2), encoding="utf-8")
    print("wrote %s (%s) and %s" % (out_path.name, out_path.stat().st_size, SIDECAR_PATH.name))
    return 0


if __name__ == "__main__":
    try:
        code = main()
    except SystemExit as exc:
        code = int(exc.code or 0)
    except Exception as exc:  # noqa: BLE001
        print("FAILED: %s" % exc, file=sys.stderr)
        code = 1
    sys.exit(code)
