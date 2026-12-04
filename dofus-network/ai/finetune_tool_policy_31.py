"""Fine-tune models/tool_policy_31.onnx from its own weights.

Warm-starts the SweetLayerRouter from the shipped ONNX initializers
(parameter names survive export), then continues training on the real
corpus with inverse-sqrt class weights so rare tools (knowledge.search 12
rows, fight.pass 6, safe.stop 3, ...) gain recall without sacrificing the
big four (quest.advance / nav.goto / fight.join / farm.start).

Gate: the shipped ONNX is replaced only when
  val_acc >= baseline_val_acc - 0.002  AND
  mean per-class recall over val-supported tools improves.
Otherwise the candidate is discarded and nothing is overwritten.

Copy-pasteable: python ai/finetune_tool_policy_31.py
Writes only on success:
  models/tool_policy_31.onnx
  models/tool_policy_31.json
Exit 0 on success (or --dry-run report), exit 1 on gate failure.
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
    TOOL_FEATURE_PRIORS,
    SweetLayerRouter,
    ece,
    export_onnx,
    load_tool_names,
    make_synthetic_row,
    per_class,
)

try:
    import onnx
    from onnx import numpy_helper
except ImportError as exc:  # pragma: no cover
    raise SystemExit("onnx is required: pip install onnx onnxruntime") from exc


ONNX_PATH = MODELS_DIR / "tool_policy_31.onnx"
SIDECAR_PATH = MODELS_DIR / "tool_policy_31.json"
CANDIDATE_ONNX = MODELS_DIR / "tool_policy_31.candidate.onnx"

ACC_TOLERANCE = 0.002  # allow ≤0.2% val_acc regression in exchange for recall


# ---------------------------------------------------------------------------
# ONNX -> PyTorch warm start
# ---------------------------------------------------------------------------

def load_onnx_state(onnx_path: Path) -> Dict[str, torch.Tensor]:
    model = onnx.load(str(onnx_path))
    state: Dict[str, torch.Tensor] = {}
    for init in model.graph.initializer:
        state[init.name] = torch.from_numpy(numpy_helper.to_array(init).copy())
    if not state:
        raise SystemExit(f"no initializers found in {onnx_path}")
    return state


def warm_start(model: SweetLayerRouter, onnx_path: Path) -> None:
    state = load_onnx_state(onnx_path)
    own = model.state_dict()
    missing = [k for k in own if k not in state]
    mismatched = [
        (k, tuple(own[k].shape), tuple(state[k].shape))
        for k in own
        if k in state and own[k].shape != state[k].shape
    ]
    if missing or mismatched:
        raise SystemExit(
            f"cannot warm-start: missing={missing} mismatched={mismatched}"
        )
    model.load_state_dict(state)
    model.eval()


# ---------------------------------------------------------------------------
# corpus (real rows + synthetic rows for tools absent from the corpus)
# ---------------------------------------------------------------------------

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


def build_training_set(seed: int, synthetic_per_tool: int) -> Tuple[np.ndarray, ...]:
    tx, ty = read_jsonl_xy(DATA_DIR / "train.jsonl")
    vx, vy = read_jsonl_xy(DATA_DIR / "val.jsonl")
    width = tx.shape[1]

    tool_names = load_tool_names()
    index = {name: i for i, name in enumerate(tool_names)}
    present = set(int(y) for y in ty) | set(int(y) for y in vy)
    missing = [name for name in tool_names if index[name] not in present]

    rng = random.Random(seed)
    synth_x: List[List[float]] = []
    synth_y: List[int] = []
    for name in missing:
        i = index[name]
        for _ in range(synthetic_per_tool):
            synth_x.append(make_synthetic_row(rng, name, width))
            synth_y.append(i)
    if synth_x:
        tx = np.concatenate([tx, np.asarray(synth_x, dtype="float32")], axis=0)
        ty = np.concatenate([ty, np.asarray(synth_y, dtype="int64")], axis=0)
    return tx, ty, vx, vy, tool_names


# ---------------------------------------------------------------------------
# evaluation
# ---------------------------------------------------------------------------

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
        "acc": acc,
        "ece": ece(probs, y),
        "per_class": rows,
        "mean_recall": float(np.mean([r["recall"] for r in supported])),
        "macro_f1": float(np.mean([r["f1"] for r in supported])),
        "n_supported": len(supported),
    }


# ---------------------------------------------------------------------------
# fine-tune loop
# ---------------------------------------------------------------------------

def finetune(model: SweetLayerRouter, tx: np.ndarray, ty: np.ndarray,
             vx: np.ndarray, vy: np.ndarray, n_tools: int, *,
             epochs: int, batch: int, lr: float, weight_decay: float,
             label_smoothing: float, class_weight: str, seed: int,
             device: str) -> Dict[str, Any]:
    torch.manual_seed(seed)
    np.random.seed(seed)
    model.to(device)

    cw = None
    if class_weight != "none":
        counts = np.bincount(ty, minlength=n_tools).astype("float64")
        seen = counts > 0
        power = 0.5 if class_weight == "sqrt" else 1.0
        w = np.zeros_like(counts)
        w[seen] = (counts[seen].sum() / counts[seen]) ** power
        w[seen] *= len(ty) / max(1e-9, (w[seen] * counts[seen]).sum())
        cw = torch.from_numpy(w.astype("float32")).to(device)

    tX = torch.from_numpy(tx).to(device)
    tY = torch.from_numpy(ty).to(device)

    opt = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=weight_decay)
    steps = max(1, math.ceil(tX.shape[0] / batch))
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=epochs * steps)

    n = tX.shape[0]
    best = {"acc": -1.0, "state": None, "epoch": 0}
    started = time.time()
    history: List[Dict[str, Any]] = []
    for epoch in range(1, epochs + 1):
        model.train()
        order = torch.randperm(n, device=device)
        total = 0.0
        for i in range(steps):
            idx = order[i * batch:(i + 1) * batch]
            if len(idx) == 0:
                continue
            opt.zero_grad(set_to_none=True)
            logits = model(tX[idx])
            loss = torch.nn.functional.cross_entropy(
                logits, tY[idx], weight=cw, label_smoothing=label_smoothing)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            opt.step()
            sched.step()
            total += float(loss.detach()) * len(idx)

        val = evaluate(model, vx, vy, [None] * n_tools)  # names unused here
        history.append({"epoch": epoch, "train_loss": round(total / n, 4),
                        "val_acc": round(val["acc"], 4),
                        "mean_recall": round(val["mean_recall"], 4)})
        print("  epoch %2d/%d  loss %.4f  val_acc %.4f  mean_recall %.4f%s"
              % (epoch, epochs, total / n, val["acc"], val["mean_recall"],
                 " *" if val["acc"] > best["acc"] else ""), flush=True)
        if val["acc"] > best["acc"] + 1e-12:
            best = {"acc": val["acc"], "epoch": epoch,
                    "state": {k: v.detach().clone() for k, v in model.state_dict().items()}}

    if best["state"] is not None:
        model.load_state_dict(best["state"])
    model.eval()
    return {"best_epoch": best["epoch"], "history": history,
            "seconds": round(time.time() - started, 1)}


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Fine-tune tool_policy_31 from its ONNX weights")
    ap.add_argument("--epochs", type=int, default=12)
    ap.add_argument("--batch", type=int, default=1024)
    ap.add_argument("--lr", type=float, default=3e-4)
    ap.add_argument("--weight-decay", type=float, default=1e-4)
    ap.add_argument("--label-smoothing", type=float, default=0.05)
    ap.add_argument("--class-weight", choices=("none", "sqrt", "inv"), default="sqrt")
    ap.add_argument("--synthetic-per-tool", type=int, default=2000)
    ap.add_argument("--train-traj", type=Path, default=None,
                    help="extra trajectory JSONL to merge into training set")
    ap.add_argument("--val-traj", type=Path, default=None,
                    help="extra trajectory JSONL to merge into validation set")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--device", default="cpu")
    ap.add_argument("--dry-run", action="store_true",
                    help="evaluate and report; never overwrite the shipped model")
    args = ap.parse_args(argv)

    random.seed(args.seed)
    np.random.seed(args.seed)
    torch.manual_seed(args.seed)
    device = "cuda" if args.device == "auto" and torch.cuda.is_available() else args.device

    if not ONNX_PATH.exists() or not SIDECAR_PATH.exists():
        raise SystemExit(f"missing {ONNX_PATH} or {SIDECAR_PATH}; run train_tool_policy_31.py first")
    with SIDECAR_PATH.open(encoding="utf-8") as fh:
        sidecar = json.load(fh)
    baseline_acc = float(sidecar["val_accuracy"])

    tx, ty, vx, vy, tool_names = build_training_set(args.seed, args.synthetic_per_tool)

    # Merge trajectory data (real client labels) on top of the corpus
    merged = {"train": (tx, ty), "val": (vx, vy)}
    for key, traj_path in (("train", args.train_traj), ("val", args.val_traj)):
        if traj_path is None or not traj_path.exists():
            continue
        txx, tyy = read_jsonl_xy(traj_path)
        cx, cy = merged[key]
        merged[key] = (np.concatenate([cx, txx], axis=0), np.concatenate([cy, tyy], axis=0))
        print(f"merged {traj_path.name}: +{len(tyy)} rows into {key}")
    tx, ty = merged["train"]
    vx, vy = merged["val"]

    n_tools = len(tool_names)
    print("corpus: train %d  val %d  tools %d  device %s" % (len(ty), len(vy), n_tools, device))

    model = SweetLayerRouter(tx.shape[1], n_tools,
                             hidden=int(sidecar["router_hidden"]),
                             expert_hidden=int(sidecar["expert_hidden"]))
    warm_start(model, ONNX_PATH)

    base = evaluate(model, vx, vy, tool_names)
    print("baseline (loaded from ONNX): val_acc %.4f (sidecar %.4f)  ece %.4f  "
          "mean_recall %.4f  macro_f1 %.4f"
          % (base["acc"], baseline_acc, base["ece"], base["mean_recall"], base["macro_f1"]))
    if abs(base["acc"] - baseline_acc) > 0.005:
        print("WARNING: loaded-model val_acc deviates from sidecar by %.4f"
              % abs(base["acc"] - baseline_acc))

    ft = finetune(model, tx, ty, vx, vy, n_tools, epochs=args.epochs, batch=args.batch,
                  lr=args.lr, weight_decay=args.weight_decay,
                  label_smoothing=args.label_smoothing, class_weight=args.class_weight,
                  seed=args.seed, device=device)
    best_epoch = ft["best_epoch"]

    new = evaluate(model, vx, vy, tool_names)
    print("\nfine-tuned: val_acc %.4f  ece %.4f  mean_recall %.4f  macro_f1 %.4f  best_epoch %d  %ss"
          % (new["acc"], new["ece"], new["mean_recall"], new["macro_f1"],
             best_epoch, ft["seconds"]))

    acc_ok = new["acc"] >= baseline_acc - ACC_TOLERANCE
    recall_ok = new["mean_recall"] > base["mean_recall"]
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
        if CANDIDATE_ONNX.exists():
            CANDIDATE_ONNX.unlink()
        print("\nGATE FAILED: shipped model untouched")
        return 1

    export_onnx(model, tx.shape[1], n_tools, CANDIDATE_ONNX)
    import onnxruntime as ort
    sess = ort.InferenceSession(str(CANDIDATE_ONNX), providers=["CPUExecutionProvider"])
    out = sess.run(None, {"features": np.zeros((1, tx.shape[1]), dtype=np.float32)})[0]
    assert out.shape == (1, n_tools), f"candidate output {out.shape} != (1, {n_tools})"

    CANDIDATE_ONNX.replace(ONNX_PATH)
    sidecar.update({
        "val_accuracy": round(new["acc"], 4),
        "train_accuracy": round(float((model(torch.from_numpy(tx)).argmax(1).numpy() == ty).mean()), 4),
        "ece": round(new["ece"], 4),
        "best_epoch": int(best_epoch),
        "lr": args.lr,
        "batch": args.batch,
        "epochs": args.epochs,
        "label_smoothing": args.label_smoothing,
        "class_weight": args.class_weight,
        "finetuned_from": "tool_policy_31.onnx (warm start)",
        "mean_recall": round(new["mean_recall"], 4),
        "macro_f1": round(new["macro_f1"], 4),
    })
    SIDECAR_PATH.write_text(json.dumps(sidecar, indent=2), encoding="utf-8")
    print("\nwrote %s and %s" % (ONNX_PATH.name, SIDECAR_PATH.name))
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
