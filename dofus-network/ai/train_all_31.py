"""Train SweetLayerRouter on tool_sft_v3 + sim data + synthetic rows for missing tools.

Both real datasets use objective_features() encoding (consistent feature space).
For the 23 tools that never appear in sim or tool_sft_v3, we add synthetic rows
encoded in the same 42-dim space using the tool preconditions from
train_tool_policy_31.py's TOOL_FEATURE_PRIORS (mapped to objective_features dims).

Gate: replace shipped model only when
  mean per-class recall over val-supported tools improves (primary),
  AND overall val_acc doesn't regress more than 0.002 (secondary).

Usage:
  python ai/train_all_31.py --sim-dir /tmp/opencode/tool_sft_rare --epochs 40

Writes only on gate pass:
  models/tool_policy_31.onnx
  models/tool_policy_31.json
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
    TOOL_FEATURE_PRIORS,
)

try:
    import onnx
    from onnx import numpy_helper
except ImportError as exc:  # pragma: no cover
    raise SystemExit("onnx is required: pip install onnx onnxruntime") from exc

ONNX_PATH = MODELS_DIR / "tool_policy_31.onnx"
SIDECAR_PATH = MODELS_DIR / "tool_policy_31.json"
CANDIDATE_ONNX = MODELS_DIR / "tool_policy_31.candidate.onnx"
ACC_TOLERANCE = 0.002

# tool_sft_v3 dims (per train_tool_policy_31.py comments) mapped to tool preconditions:
#   [0..3]   one-hot objective_type (0 kill,1 harvest,2 talk,3 explore)
#   [4..6]   fight state / hp flags
#   [7]      in_fight
#   [8..10]  hp/ap/mp ratios
#   [14]     map_known
#   [16]     has_quest
#   [17]     progress
#   [19]     enemy_near
#   [20]     has_target
#   [25]     can_cast
#   [30]     bags_full
#   [31]     at_merchant
#   [32]     near_hdv
#   [33]     near_npc
#   [34]     has_item
#   [40]     tutorial_active
#   [41]     step_index / 64

SYNTHETIC_PRIORS: Dict[str, List[Tuple[int, float]]] = {
    # Tools missing from both tool_sft_v3 and sim data — encoded with tool_sft_v3 dims
    "knowledge.search": [(14, 1.0), (32, 0.5)],     # map known + near hdv
    "nav.follow": [(14, 1.0), (20, 1.0)],            # map known + has target
    "farm.stop": [(25, 1.0), (30, 1.0)],             # can cast + bags full
    "inv.list": [(34, 1.0)],                          # has item
    "hdv.scan": [(32, 1.0)],                          # near hdv
    "hdv.list": [(32, 1.0)],                          # near hdv
    "chat.say": [(40, 1.0)],                          # tutorial active
    "state.snapshot": [(14, 1.0), (40, 0.5)],        # map known + tutorial
    "safe.stop": [(7, 1.0), (19, 1.0)],               # in fight + enemy near
    "knowledge.remember": [(14, 1.0), (16, 1.0)],    # map known + has quest
    "knowledge.forget": [(14, 1.0), (16, 1.0)],
    "fight.plan": [(7, 1.0), (19, 1.0), (25, 1.0)],  # in fight + enemy near + can cast
    "fight.estimate": [(7, 1.0), (19, 1.0)],
    "hdv.buy": [(32, 1.0), (34, 1.0), (31, 0.5)],    # near hdv + has item + at merchant
    "inv.equip": [(34, 1.0), (7, 0.25)],              # has item + in fight
    "hdv.prices": [(32, 1.0)],                        # near hdv
    "tap.interactive": [(33, 1.0), (14, 0.5)],        # near npc + map known
    "ui.tap": [(40, 1.0), (33, 0.5)],                 # tutorial + near npc
    "ui.icons": [(33, 0.5)],                          # near npc
    "shop.buy": [(31, 1.0), (40, 0.5)],               # at merchant + tutorial
    "ui.close_window": [(33, 0.25), (40, 0.5)],
    "ui.accept_window": [(33, 0.25), (40, 0.5)],
    "ui.press_escape": [(40, 0.5)],
}

SYNTHETIC_PER_TOOL = 3000  # rows per missing tool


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
        raise SystemExit(f"cannot warm-start: missing={missing} mismatched={mismatched}")
    model.load_state_dict(state)
    model.eval()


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
        "mean_recall": float(np.mean([r["recall"] for r in supported])) if supported else 0.0,
        "macro_f1": float(np.mean([r["f1"] for r in supported])) if supported else 0.0,
    }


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
    vX = torch.from_numpy(vx).to(device)
    vY = torch.from_numpy(vy).to(device)

    opt = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=weight_decay)
    steps = max(1, math.ceil(tX.shape[0] / batch))
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=epochs * steps)

    n = tX.shape[0]
    best = {"acc": -1.0, "recall": -1.0, "state": None, "epoch": 0}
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

        val = evaluate(model, vx, vy, [None] * n_tools)
        history.append({"epoch": epoch, "train_loss": round(total / n, 4),
                        "val_acc": round(val["acc"], 4),
                        "mean_recall": round(val["mean_recall"], 4)})
        print("  epoch %2d/%d  loss %.4f  val_acc %.4f  mean_recall %.4f%s"
              % (epoch, epochs, total / n, val["acc"], val["mean_recall"],
                 " *" if (val["acc"] > best["acc"] or val["mean_recall"] > best["recall"]) else ""), flush=True)
        if val["acc"] > best["acc"] or val["mean_recall"] > best["recall"]:
            best = {"acc": val["acc"], "recall": val["mean_recall"], "epoch": epoch,
                    "state": {k: v.detach().clone() for k, v in model.state_dict().items()}}

    if best["state"] is not None:
        model.load_state_dict(best["state"])
    model.eval()
    return {"best_epoch": best["epoch"], "history": history,
            "seconds": round(time.time() - started, 1)}


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Train on all 31 tools with per-tool recall gate")
    ap.add_argument("--sim-dir", type=Path, required=True,
                    help="directory with train.jsonl/val.jsonl from sim/tool_choice.py")
    ap.add_argument("--epochs", type=int, default=40)
    ap.add_argument("--batch", type=int, default=512)
    ap.add_argument("--lr", type=float, default=1e-3)
    ap.add_argument("--weight-decay", type=float, default=1e-4)
    ap.add_argument("--label-smoothing", type=float, default=0.05)
    ap.add_argument("--class-weight", choices=("none", "sqrt", "inv"), default="sqrt")
    ap.add_argument("--synthetic-per-tool", type=int, default=SYNTHETIC_PER_TOOL)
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
        raise SystemExit(f"missing {ONNX_PATH} or {SIDECAR_PATH}")
    with SIDECAR_PATH.open(encoding="utf-8") as fh:
        sidecar = json.load(fh)
    baseline_acc = float(sidecar["val_accuracy"])

    # Original tool_sft_v3
    tx, ty = read_jsonl_xy(DATA_DIR / "train.jsonl")
    vx_orig, vy_orig = read_jsonl_xy(DATA_DIR / "val.jsonl")
    print("tool_sft_v3: train %d  val(orig) %d" % (len(ty), len(vy_orig)))

    # Sim data — keep only rows for RARE tools (fewer than 200 real examples).
    # Sim data is dominated by nav.goto (71%); including all of it overwhelms
    # the original distribution and causes forgetting of the big four.
    real_counts = {int(y): 0 for y in ty}
    for y in ty:
        real_counts[int(y)] = real_counts.get(int(y), 0) + 1
    rare_tools = {i for i, c in real_counts.items() if c < 200}
    print("rare tools (<200 real examples): %d" % len(rare_tools))

    sim_train = args.sim_dir / "train.jsonl"
    sim_val = args.sim_dir / "val.jsonl"
    stx_filtered, sty_filtered = [], []
    if sim_train.exists():
        stx_all, sty_all = read_jsonl_xy(sim_train)
        for x, y in zip(stx_all, sty_all):
            if int(y) in rare_tools:
                stx_filtered.append(x)
                sty_filtered.append(int(y))
        if stx_filtered:
            tx = np.concatenate([tx, np.asarray(stx_filtered, dtype="float32")], axis=0)
            ty = np.concatenate([ty, np.asarray(sty_filtered, dtype="int64")], axis=0)
            print("sim train (rare tools only): +%d rows" % len(sty_filtered))
    svx_filtered, svy_filtered = [], []
    if sim_val.exists():
        svx_all, svy_all = read_jsonl_xy(sim_val)
        for x, y in zip(svx_all, svy_all):
            if int(y) in rare_tools:
                svx_filtered.append(x)
                svy_filtered.append(int(y))
        if svx_filtered:
            vx = np.concatenate([vx_orig, np.asarray(svx_filtered, dtype="float32")], axis=0)
            vy = np.concatenate([vy_orig, np.asarray(svy_filtered, dtype="int64")], axis=0)
            print("sim val (rare tools only): +%d rows" % len(svy_filtered))
    else:
        vx, vy = vx_orig, vy_orig

    tool_names = load_tool_names()
    n_tools = len(tool_names)

    # Add synthetic rows for tools missing from real data
    present = set(int(y) for y in ty) | set(int(y) for y in vy)
    missing = [t for t in tool_names if tool_names.index(t) not in present]
    rng = random.Random(args.seed)
    synth_x, synth_y = [], []
    for t in missing:
        i = tool_names.index(t)
        for _ in range(args.synthetic_per_tool):
            x = [0.0] * 42
            for dim, val in SYNTHETIC_PRIORS.get(t, []):
                if dim < 42:
                    x[dim] = val
            for dim in range(42):
                if rng.random() < 0.05:
                    x[dim] = rng.choice([0.0, 0.25, 0.5, 1.0])
            synth_x.append(x)
            synth_y.append(i)
    if synth_x:
        tx = np.concatenate([tx, np.asarray(synth_x, dtype="float32")], axis=0)
        ty = np.concatenate([ty, np.asarray(synth_y, dtype="int64")], axis=0)
        print("synthetic: +%d rows for %d missing tools: %s"
              % (len(synth_y), len(missing), ", ".join(missing)))

    print("combined: train %d  val(merged) %d  val(orig) %d  tools %d  device %s"
          % (len(ty), len(vy), len(vy_orig), n_tools, device))

    model = SweetLayerRouter(tx.shape[1], n_tools,
                             hidden=int(sidecar["router_hidden"]),
                             expert_hidden=int(sidecar["expert_hidden"]))
    warm_start(model, ONNX_PATH)
    # Warm-start preserves the 4 common tools; rare-tool-only sim data then
    # adds signal for the 23 tools without causing catastrophic forgetting.

    # Baseline on original val
    base = evaluate(model, vx_orig, vy_orig, tool_names)
    print("baseline (warm-started from ONNX): val_acc %.4f (sidecar %.4f)  ece %.4f  "
          "mean_recall %.4f  macro_f1 %.4f"
          % (base["acc"], baseline_acc, base["ece"], base["mean_recall"], base["macro_f1"]))

    ft = finetune(model, tx, ty, vx, vy, n_tools, epochs=args.epochs, batch=args.batch,
                  lr=args.lr, weight_decay=args.weight_decay,
                  label_smoothing=args.label_smoothing, class_weight=args.class_weight,
                  seed=args.seed, device=device)
    best_epoch = ft["best_epoch"]

    # Gate on original val only
    new = evaluate(model, vx_orig, vy_orig, tool_names)
    print("\nfine-tuned: val_acc(orig) %.4f  ece %.4f  mean_recall %.4f  macro_f1 %.4f  best_epoch %d  %ss"
          % (new["acc"], new["ece"], new["mean_recall"], new["macro_f1"],
             best_epoch, ft["seconds"]))

    # Primary gate: mean per-class recall must improve
    recall_ok = new["mean_recall"] > base["mean_recall"]
    # Secondary gate: overall acc must not regress more than tolerance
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
        "finetuned_from": "tool_policy_31.onnx + sim data + synthetic (all 31 tools)",
        "mean_recall": round(new["mean_recall"], 4),
        "macro_f1": round(new["macro_f1"], 4),
        "sim_train_rows": len(sty) if sim_train.exists() else 0,
        "sim_val_rows": len(svy) if sim_val.exists() else 0,
        "synthetic_per_tool": args.synthetic_per_tool,
        "synthetic_tools": missing,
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
