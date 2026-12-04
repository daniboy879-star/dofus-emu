"""Train SweetLayerRouter from scratch on trajectory (real client) data.

Uses objective_features() encoding (42-dim, consistent with trajectory step
rows). No mixing with tool_sft_v3 — that encoding differs and would corrupt
the model. Synthetic rows are added for tools absent from trajectories using
the same objective_features() space.

Writes:
  models/tool_policy_31.onnx   (candidate — shipped only if gate passes)
  models/tool_policy_31.json
Exit 0 on success.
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
    SweetLayerRouter, ece, export_onnx, per_class,
)

ONNX_PATH = Path("models/tool_policy_31.onnx")
SIDECAR_PATH = Path("models/tool_policy_31.json")

TRAIN_JSONL = Path("data/tool_sft_v3/traj_train.jsonl")
VAL_JSONL = Path("data/tool_sft_v3/traj_val.jsonl")

# 31-tool registry order (matches tool_policy_31.json sidecar)
REGISTRY_TOOLS = [
    "knowledge.search", "nav.goto", "nav.follow", "quest.list", "quest.advance",
    "farm.start", "farm.stop", "fight.join", "fight.pass", "inv.list", "inv.sell",
    "hdv.scan", "hdv.list", "chat.say", "state.snapshot", "safe.stop",
    "knowledge.remember", "knowledge.forget", "fight.state", "fight.plan",
    "fight.estimate", "hdv.buy", "inv.equip", "hdv.prices", "tap.interactive",
    "ui.tap", "ui.icons", "shop.buy", "ui.close_window", "ui.accept_window",
    "ui.press_escape",
]
REGISTRY_INDEX = {t: i for i, t in enumerate(REGISTRY_TOOLS)}

TOOL_FEATURE_PRIORS: Dict[str, List[Tuple[int, int]]] = {
    # dims where objective_features() fires for each tool type
    "knowledge.search": [(32, 1)],   # map_known
    "nav.goto": [(20, 1)],           # on_target map present
    "nav.follow": [(20, 1)],
    "quest.list": [(16, 1)],         # active_count
    "quest.advance": [(10, 1)],      # on_target
    "farm.start": [(21, 1)],         # hops_to_target
    "farm.stop": [(21, 1)],
    "fight.join": [(22, 1)],         # level (scaled)
    "fight.pass": [(22, 1)],
    "inv.list": [(17, 1)],           # inv_stacks
    "inv.sell": [(17, 1)],
    "hdv.scan": [(31, 1)],           # hops_to_target
    "hdv.list": [(31, 1)],
    "chat.say": [(35, 1)],           # err_other
    "state.snapshot": [(26, 1)],     # obs_partial
    "safe.stop": [(34, 1)],          # inv_full
    "knowledge.remember": [(32, 1)],
    "knowledge.forget": [(32, 1)],
    "fight.state": [(22, 1)],
    "fight.plan": [(22, 1)],
    "fight.estimate": [(22, 1)],
    "hdv.buy": [(31, 1)],
    "inv.equip": [(17, 1)],
    "hdv.prices": [(31, 1)],
    "tap.interactive": [(20, 1)],
    "ui.tap": [(33, 1)],             # obs_stale
    "ui.icons": [(33, 1)],
    "shop.buy": [(31, 1)],
    "ui.close_window": [(33, 1)],
    "ui.accept_window": [(33, 1)],
    "ui.press_escape": [(33, 1)],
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


def make_synthetic_row(rng: random.Random, tool_name: str, width: int) -> List[float]:
    x = [0.0] * width
    for dim, val in TOOL_FEATURE_PRIORS.get(tool_name, []):
        if dim < width:
            x[dim] = float(val)
    for dim in range(width):
        if rng.random() < 0.05:
            x[dim] = rng.choice([0.0, 0.25, 0.5, 1.0])
    return x


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Train on trajectory data (objective_features encoding)")
    ap.add_argument("--train", type=Path, default=TRAIN_JSONL)
    ap.add_argument("--val", type=Path, default=VAL_JSONL)
    ap.add_argument("--out", type=Path, default=ONNX_PATH)
    ap.add_argument("--sidecar", type=Path, default=SIDECAR_PATH)
    ap.add_argument("--epochs", type=int, default=30)
    ap.add_argument("--batch", type=int, default=512)
    ap.add_argument("--lr", type=float, default=1e-3)
    ap.add_argument("--hidden", type=int, default=32)
    ap.add_argument("--expert-hidden", type=int, default=32)
    ap.add_argument("--weight-decay", type=float, default=1e-4)
    ap.add_argument("--label-smoothing", type=float, default=0.05)
    ap.add_argument("--class-weight", choices=("none", "sqrt", "inv"), default="sqrt")
    ap.add_argument("--synthetic-per-tool", type=int, default=1000)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--device", default="cpu")
    args = ap.parse_args(argv)

    random.seed(args.seed)
    np.random.seed(args.seed)
    torch.manual_seed(args.seed)
    device = "cuda" if args.device == "auto" and torch.cuda.is_available() else args.device

    tx, ty = read_jsonl_xy(args.train)
    vx, vy = read_jsonl_xy(args.val)
    width = tx.shape[1]
    n_tools = len(REGISTRY_TOOLS)

    # Add synthetic rows ONLY for tools missing from trajectories entirely.
    # Tools with real data train on real data only — no synthetic dilution.
    present = set(int(y) for y in ty) | set(int(y) for y in vy)
    missing = [t for t in REGISTRY_TOOLS if REGISTRY_INDEX[t] not in present]
    rng = random.Random(args.seed)
    synth_x, synth_y = [], []
    for t in missing:
        i = REGISTRY_INDEX[t]
        for _ in range(args.synthetic_per_tool):
            synth_x.append(make_synthetic_row(rng, t, width))
            synth_y.append(i)
    if synth_x:
        tx = np.concatenate([tx, np.asarray(synth_x, dtype="float32")], axis=0)
        ty = np.concatenate([ty, np.asarray(synth_y, dtype="int64")], axis=0)

    print("train %d  val %d  width %d  tools %d  device %s" % (len(ty), len(vy), width, n_tools, device))
    print("synthetic-only tools: %s" % missing)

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
    vprobs = np.exp(vlogits - vlogits.max(axis=1, keepdims=True))
    vprobs /= vprobs.sum(axis=1, keepdims=True)
    val_acc = float((vlogits.argmax(1) == vy).mean())
    train_acc = float((tlogits.argmax(1) == ty).mean())
    params = int(sum(p.numel() for p in model.parameters()))
    print("train_acc %.4f  val_acc %.4f  ece %.4f  params %d  best_epoch %d  %ss"
          % (train_acc, val_acc, ece(vprobs, vy), params, best["epoch"],
             round(time.time() - started, 1)))

    # per-class report on val
    rows = per_class(vprobs, vy, REGISTRY_TOOLS)
    for r in rows:
        if r["support"] > 0:
            print("  %-22s support %4d  recall %.3f  precision %.3f  f1 %.3f"
                  % (r["tool"], r["support"], r["recall"], r["precision"], r["f1"]))

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    export_onnx(model, width, n_tools, out_path)

    import onnxruntime as ort
    sess = ort.InferenceSession(str(out_path), providers=["CPUExecutionProvider"])
    out = sess.run(None, {"features": np.zeros((1, width), dtype=np.float32)})[0]
    assert out.shape == (1, n_tools), f"onnx output {out.shape} != (1, {n_tools})"

    sidecar = {
        "kind": "tool-policy-31",
        "arch": "sweet_layer_router_scratch",
        "features": width,
        "tools": REGISTRY_TOOLS,
        "n_tools": n_tools,
        "hidden": args.hidden,
        "expert_hidden": args.expert_hidden,
        "params": params,
        "val_accuracy": round(val_acc, 4),
        "train_accuracy": round(train_acc, 4),
        "ece": round(ece(vprobs, vy), 4),
        "best_epoch": int(best["epoch"]),
        "lr": args.lr,
        "batch": args.batch,
        "epochs": args.epochs,
        "label_smoothing": args.label_smoothing,
        "weight_decay": args.weight_decay,
        "class_weight": args.class_weight,
        "seed": args.seed,
        "device": device,
        "synthetic_per_tool": args.synthetic_per_tool,
        "synthetic_tools": missing,
        "train_rows": int(len(ty)),
        "val_rows": int(len(vy)),
        "onnx": out_path.name,
        "opset": 17,
        "output_logits": n_tools,
    }
    Path(args.sidecar).write_text(json.dumps(sidecar, indent=2), encoding="utf-8")
    print("wrote %s (%s) and %s" % (out_path.name, out_path.stat().st_size, args.sidecar))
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
