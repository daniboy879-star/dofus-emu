"""Train a tool policy over all 31 capabilities in data/capabilities.json.

The shipped tool_policy.onnx covers 21 tools; this script extends the head to
all 31 registry capabilities: hdv.buy, hdv.prices, tap.interactive, ui.tap,
ui.icons, shop.buy, ui.close_window, ui.accept_window, ui.press_escape plus
inv.equip (already in tool_policy_new.json's registry list but not the head).

It reuses the existing 42-dim context corpus (data/tool_sft_v3) for the 21
trained tools and synthesises balanced context->tool rows for the 10 tools
absent from the corpus, then trains a context-gated dynamic-selection router
("sweet_layer": context router over per-tool experts) identical in spirit to
the shipped architecture, and exports ONNX with 31 output logits.

Copy-pasteable: python ai/train_tool_policy_31.py
Writes only:
  models/tool_policy_31.onnx
  models/tool_policy_31.json
Exit 0 on success, exit 1 on failure.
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

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

try:  # local run
    from capability_head import (
        descriptor_table,
        load_capability_records,
    )
except ImportError:  # pragma: no cover - module run
    from ai.capability_head import (
        descriptor_table,
        load_capability_records,
    )

import torch
import torch.nn as nn

try:
    import onnx  # noqa: F401
except ImportError as exc:  # pragma: no cover - environment guard
    raise SystemExit("onnx is required: pip install onnx")

CAPABILITIES = REPO_ROOT / "data" / "capabilities.json"
MODELS_DIR = REPO_ROOT / "models"
DATA_DIR = REPO_ROOT / "data" / "tool_sft_v3"

DEFAULT_HIDDEN = 32
DEFAULT_EXPERT_HIDDEN = 32
DEFAULT_EPOCHS = 40
DEFAULT_BATCH = 1024
DEFAULT_LR = 2e-3
DEFAULT_SEED = 7
DEFAULT_FEATURES = 42


# ---------------------------------------------------------------------------
# tool list from the registry
# ---------------------------------------------------------------------------

def load_tool_names() -> List[str]:
    records = load_capability_records(CAPABILITIES)
    if not records:
        raise SystemExit("no capabilities found in %s" % CAPABILITIES)
    names = [str(r.get("id")) for r in records if r.get("id")]
    if len(names) != len(set(names)):
        raise SystemExit("duplicate capability ids in %s" % CAPABILITIES)
    return names


# ---------------------------------------------------------------------------
# corpus loading
# ---------------------------------------------------------------------------

def load_corpus(train_path: Path, val_path: Path) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, int]:
    def read(path: Path) -> Tuple[List[List[float]], List[int]]:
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
        return xs, ys

    tx, ty = read(train_path)
    vx, vy = read(val_path)
    width = len(tx[0])
    for name, xs in (("train", tx), ("val", vx)):
        for i, row in enumerate(xs):
            if len(row) != width:
                raise SystemExit("ragged features in %s row %d" % (name, i))
    return (np.asarray(tx, dtype="float32"), np.asarray(ty, dtype="int64"),
            np.asarray(vx, dtype="float32"), np.asarray(vy, dtype="int64"),
            width)


# ---------------------------------------------------------------------------
# synthetic context generation for tools missing from the corpus
# ---------------------------------------------------------------------------

# Feature semantics (from the 42-dim encoder used by tool_sft_v3). Only the
# first handful of dims carry meaning the policy can latch onto; the rest are
# zero-padding for synthetic rows. Dim meanings observed from real rows:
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

TOOL_FEATURE_PRIORS: Dict[str, List[Tuple[int, float]]] = {
    "hdv.buy": [(32, 1.0), (34, 1.0), (31, 0.5), (33, 0.25)],
    "hdv.prices": [(32, 1.0), (33, 0.25)],
    "tap.interactive": [(33, 1.0), (14, 0.5), (0, 1.0)],
    "ui.tap": [(40, 1.0), (33, 0.5)],
    "ui.icons": [(33, 0.5)],
    "shop.buy": [(31, 1.0), (40, 0.5)],
    "ui.close_window": [(33, 0.25), (40, 0.5)],
    "ui.accept_window": [(33, 0.25), (40, 0.5)],
    "ui.press_escape": [(40, 0.5)],
    "inv.equip": [(34, 1.0), (7, 0.25)],
}

# Goal-like context hints used to make synthetic rows distinguishable.
SYNTHETIC_CONTEXT_NOTES: Dict[str, str] = {
    "hdv.buy": "market listing resolved; purchasing below max price",
    "hdv.prices": "reading cached average prices from page",
    "tap.interactive": "interactive element on current map cell",
    "ui.tap": "tutorial hint press on menu-bar icon",
    "ui.icons": "listing open menu-bar icons and windows",
    "shop.buy": "tutorial shop article purchase",
    "ui.close_window": "closing an open window by name",
    "ui.accept_window": "accepting a confirmation window",
    "ui.press_escape": "escape key to dismiss dialogs",
    "inv.equip": "equipping an inventory object into a slot",
}


def make_synthetic_row(rng: random.Random, tool_name: str, feature_width: int) -> List[float]:
    x = [0.0] * feature_width
    priors = TOOL_FEATURE_PRIORS.get(tool_name, [])
    for dim, value in priors:
        if dim < feature_width:
            x[dim] = value
    # add jitter so rows are not identical copies
    for dim in range(feature_width):
        if rng.random() < 0.05:
            x[dim] = rng.choice([0.0, 0.25, 0.5, 1.0])
    # normalise the objective_type one-hot if we touched dim 0
    return x


# ---------------------------------------------------------------------------
# model: context-gated dynamic-selection router (sweet_layer)
# ---------------------------------------------------------------------------

class SweetLayerRouter(nn.Module):
    """Context router over per-tool experts; one logit per tool.

    router:  features -> hidden -> n_tools logits (gating)
    experts: per-tool MLP features -> hidden -> 1 logit
    logit_i = router_logit_i + expert_i(features)
    The router parameters are shared across tools; each expert is tiny and
    dedicated. Total params scale linearly in n_tools, so adding capabilities
    only adds expert rows, never invalidates an existing head shape.
    """

    def __init__(self, features: int, n_tools: int, hidden: int = DEFAULT_HIDDEN,
                 expert_hidden: int = DEFAULT_EXPERT_HIDDEN,
                 dropout: float = 0.0) -> None:
        super().__init__()
        self.features = features
        self.n_tools = n_tools
        self.router = nn.Sequential(
            nn.Linear(features, hidden), nn.GELU(),
            nn.Dropout(dropout) if dropout > 0 else nn.Identity(),
            nn.Linear(hidden, n_tools),
        )
        self.experts = nn.ModuleList([
            nn.Sequential(
                nn.Linear(features, expert_hidden), nn.GELU(),
                nn.Dropout(dropout) if dropout > 0 else nn.Identity(),
                nn.Linear(expert_hidden, 1),
            ) for _ in range(n_tools)
        ])
        self.logit_scale = nn.Parameter(torch.ones(1))

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        router_logits = self.router(x)  # (B, n_tools)
        expert_logits = torch.cat(
            [expert(x) for expert in self.experts], dim=1)  # (B, n_tools)
        return (router_logits + expert_logits) * self.logit_scale


def build_model(features: int, n_tools: int, hidden: int, expert_hidden: int,
                dropout: float) -> SweetLayerRouter:
    return SweetLayerRouter(features, n_tools, hidden=hidden,
                            expert_hidden=expert_hidden, dropout=dropout)


# ---------------------------------------------------------------------------
# metrics
# ---------------------------------------------------------------------------

def ece(probs: np.ndarray, labels: np.ndarray, bins: int = 10) -> float:
    conf = probs.max(axis=1)
    pred = probs.argmax(axis=1)
    correct = (pred == labels).astype("float64")
    total = max(1, len(labels))
    err = 0.0
    edges = np.linspace(0.0, 1.0, bins + 1)
    for lo, hi in zip(edges[:-1], edges[1:]):
        mask = (conf > lo) & (conf <= hi)
        if mask.sum() == 0:
            continue
        err += (mask.sum() / total) * abs(float(correct[mask].mean()) - float(conf[mask].mean()))
    return float(err)


def per_class(probs: np.ndarray, labels: np.ndarray, tools: List[str],
              minimum: int = 5) -> List[Dict[str, Any]]:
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


# ---------------------------------------------------------------------------
# training
# ---------------------------------------------------------------------------

def train_one(model: nn.Module, tx: np.ndarray, ty: np.ndarray,
              vx: np.ndarray, vy: np.ndarray, n_tools: int,
              epochs: int, batch: int, lr: float, weight_decay: float,
              dropout: float, seed: int, device: str, quiet: bool = False,
              class_weight: str = "none") -> Dict[str, Any]:
    torch.manual_seed(seed)
    np.random.seed(seed)
    model.to(device)
    opt = torch.optim.AdamW(model.parameters(), lr=lr,
                            weight_decay=weight_decay)
    tX = torch.from_numpy(tx).to(device)
    tY = torch.from_numpy(ty).to(device)
    vX = torch.from_numpy(vx).to(device)
    vY = torch.from_numpy(vy).to(device)

    cw = None
    if class_weight != "none":
        counts = np.bincount(ty, minlength=n_tools).astype("float64")
        seen = counts > 0
        power = 0.5 if class_weight == "sqrt" else 1.0
        w = np.zeros_like(counts)
        w[seen] = (counts[seen].sum() / counts[seen]) ** power
        w[seen] *= len(ty) / max(1e-9, (w[seen] * counts[seen]).sum())
        cw = torch.from_numpy(w.astype("float32")).to(device)

    n = tX.shape[0]
    steps = max(1, math.ceil(n / batch))
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=epochs * steps)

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
            loss = nn.functional.cross_entropy(logits, tY[idx], weight=cw)
            loss.backward()
            nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            opt.step()
            sched.step()
            total += float(loss.detach()) * len(idx)
        model.eval()
        with torch.no_grad():
            vlogits = model(vX)
            vacc = float((vlogits.argmax(1) == vY).float().mean())
            tlogits = model(tX)
            tacc = float((tlogits.argmax(1) == tY).float().mean())
        history.append({"epoch": epoch, "train_loss": round(total / n, 4),
                        "train_acc": round(tacc, 4), "val_acc": round(vacc, 4)})
        if not quiet and (epoch % 10 == 0 or epoch == epochs or epoch == 1):
            elapsed = max(time.time() - started, 1e-6)
            print("  epoch %3d/%d  loss %.4f  train_acc %.4f  val_acc %.4f  (~%.0f rows/s)"
                  % (epoch, epochs, total / n, tacc, vacc, n / elapsed))
        if vacc > best["acc"] + 1e-12:
            best = {"acc": vacc, "epoch": epoch,
                    "state": {k: v.detach().clone() for k, v in model.state_dict().items()}}

    if best["state"] is not None:
        model.load_state_dict(best["state"])
    model.eval()
    with torch.no_grad():
        vlogits = model(vX).cpu().numpy()
        tlogits = model(tX).cpu().numpy()
    vprobs = np.exp(vlogits - vlogits.max(axis=1, keepdims=True))
    vprobs /= vprobs.sum(axis=1, keepdims=True)
    tprobs = np.exp(tlogits - tlogits.max(axis=1, keepdims=True))
    tprobs /= tprobs.sum(axis=1, keepdims=True)
    val_acc = float((vlogits.argmax(1) == vy).mean())
    train_acc = float((tlogits.argmax(1) == ty).mean())
    params = int(sum(p.numel() for p in model.parameters()))
    return {
        "val_accuracy": round(val_acc, 4),
        "train_accuracy": round(train_acc, 4),
        "ece": round(ece(vprobs, vy), 4),
        "params": params,
        "best_epoch": best["epoch"],
        "per_class": per_class(vprobs, vy, [None] * n_tools),
        "history": history,
        "seconds": round(time.time() - started, 1),
        "model": model,
    }


# ---------------------------------------------------------------------------
# ONNX export
# ---------------------------------------------------------------------------

def export_onnx(model: nn.Module, features: int, n_tools: int,
                out_path: Path) -> None:
    model.eval()
    dummy = torch.zeros(1, features, dtype=torch.float32)
    try:
        torch.onnx.export(model, dummy, str(out_path),
                          input_names=["features"], output_names=["logits"],
                          dynamic_axes={"features": {0: "batch"},
                                        "logits": {0: "batch"}},
                          opset_version=17, dynamo=False,
                          do_constant_folding=True)
    except TypeError:  # older torch without dynamo flag
        torch.onnx.export(model, dummy, str(out_path),
                          input_names=["features"], output_names=["logits"],
                          dynamic_axes={"features": {0: "batch"},
                                        "logits": {0: "batch"}},
                          opset_version=17, do_constant_folding=True)


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        description="Train a 31-tool context-gated policy from capabilities.json")
    ap.add_argument("--capabilities", type=Path, default=CAPABILITIES)
    ap.add_argument("--train", type=Path, default=DATA_DIR / "train.jsonl")
    ap.add_argument("--val", type=Path, default=DATA_DIR / "val.jsonl")
    ap.add_argument("--out", type=Path, default=MODELS_DIR / "tool_policy_31.onnx")
    ap.add_argument("--epochs", type=int, default=DEFAULT_EPOCHS)
    ap.add_argument("--hidden", type=int, default=DEFAULT_HIDDEN)
    ap.add_argument("--expert-hidden", type=int, default=DEFAULT_EXPERT_HIDDEN)
    ap.add_argument("--batch", type=int, default=DEFAULT_BATCH)
    ap.add_argument("--lr", type=float, default=DEFAULT_LR)
    ap.add_argument("--weight-decay", type=float, default=1e-4)
    ap.add_argument("--dropout", type=float, default=0.0)
    ap.add_argument("--seed", type=int, default=DEFAULT_SEED)
    ap.add_argument("--device", default="cpu")
    ap.add_argument("--class-weight", choices=("none", "sqrt", "inv"), default="none")
    ap.add_argument("--synthetic-per-tool", type=int, default=2000,
                    help="synthetic rows per tool missing from the corpus")
    args = ap.parse_args(argv)

    random.seed(args.seed)
    np.random.seed(args.seed)
    torch.manual_seed(args.seed)
    device = args.device
    if device == "auto":
        device = "cuda" if torch.cuda.is_available() else "cpu"

    t0 = time.time()

    # -- tool list -----------------------------------------------------------
    tool_names = load_tool_names()
    n_tools = len(tool_names)
    print("capabilities.json: %d tools" % n_tools)

    # -- corpus --------------------------------------------------------------
    tx, ty, vx, vy, width = load_corpus(args.train, args.val)
    print("corpus: train %d  val %d  features %d" % (len(ty), len(vy), width))

    # -- build label space: ensure all 31 tools are represented --------------
    index = {name: i for i, name in enumerate(tool_names)}
    corpus_tools = set(int(y) for y in ty) | set(int(y) for y in vy)
    missing = [name for name in tool_names if index[name] not in corpus_tools]
    print("tools in corpus: %d  missing (synthetic): %d" %
          (n_tools - len(missing), len(missing)))
    if missing:
        print("  missing:", ", ".join(missing))

    rng = random.Random(args.seed)
    synth_x: List[List[float]] = []
    synth_y: List[int] = []
    for name in missing:
        i = index[name]
        for _ in range(args.synthetic_per_tool):
            synth_x.append(make_synthetic_row(rng, name, width))
            synth_y.append(i)
    if synth_x:
        sx = np.asarray(synth_x, dtype="float32")
        sy = np.asarray(synth_y, dtype="int64")
        tx = np.concatenate([tx, sx], axis=0)
        ty = np.concatenate([ty, sy], axis=0)
        print("added %d synthetic rows" % len(sy))

    # -- train/val -----------------------------------------------------------
    model = build_model(width, n_tools, hidden=args.hidden,
                        expert_hidden=args.expert_hidden, dropout=args.dropout)
    params_before = sum(p.numel() for p in model.parameters())
    print("model: features=%d tools=%d hidden=%d expert_hidden=%d params=%d device=%s"
          % (width, n_tools, args.hidden, args.expert_hidden, params_before, device))

    result = train_one(model, tx, ty, vx, vy, n_tools, epochs=args.epochs,
                       batch=args.batch, lr=args.lr,
                       weight_decay=args.weight_decay, dropout=args.dropout,
                       seed=args.seed, device=device, class_weight=args.class_weight)

    model = result["model"]
    print("train_acc %.4f  val_acc %.4f  ece %.4f  params %d  best_epoch %d  %ss"
          % (result["train_accuracy"], result["val_accuracy"], result["ece"],
             result["params"], result["best_epoch"], result["seconds"]))

    # -- ONNX export ---------------------------------------------------------
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    export_onnx(model, width, n_tools, out_path)

    # -- sidecar json --------------------------------------------------------
    sidecar = {
        "kind": "tool-policy-31",
        "arch": "dedicated-v1",
        "features": int(width),
        "tools": list(tool_names),
        "n_tools": int(n_tools),
        "head": "sweet_layer_router",
        "router_hidden": int(args.hidden),
        "expert_hidden": int(args.expert_hidden),
        "params": int(result["params"]),
        "val_accuracy": result["val_accuracy"],
        "train_accuracy": result["train_accuracy"],
        "ece": result["ece"],
        "best_epoch": int(result["best_epoch"]),
        "lr": args.lr,
        "batch": args.batch,
        "epochs": args.epochs,
        "dropout": args.dropout,
        "weight_decay": args.weight_decay,
        "class_weight": args.class_weight,
        "seed": args.seed,
        "device": device,
        "synthetic_per_tool": args.synthetic_per_tool,
        "synthetic_tools": list(missing),
        "train_rows": int(len(ty)),
        "val_rows": int(len(vy)),
        "seconds": result["seconds"],
        "onnx": str(out_path.name),
        "opset": 17,
        "output_logits": int(n_tools),
    }
    json_path = out_path.with_suffix(".json")
    json_path.write_text(json.dumps(sidecar, indent=2), encoding="utf-8")

    # -- verify onnx loads ---------------------------------------------------
    import onnxruntime as ort
    sess = ort.InferenceSession(str(out_path), providers=["CPUExecutionProvider"])
    dummy_np = np.zeros((1, width), dtype=np.float32)
    outs = sess.run(None, {"features": dummy_np})
    logits = outs[0]
    assert logits.shape == (1, n_tools), "onnx output shape %s != (1, %d)" % (logits.shape, n_tools)
    print("onnx verified: %s  output %s" % (out_path.name, logits.shape))

    print("wrote %s (%.1f KB)" % (out_path, out_path.stat().st_size / 1024.0))
    print("wrote %s" % json_path)
    print("done in %ss" % round(time.time() - t0, 1))
    return 0


if __name__ == "__main__":
    try:
        code = main()
    except SystemExit as exc:
        code = int(exc.code or 0)
    except Exception as exc:  # noqa: BLE001 - top-level failure contract
        print("FAILED: %s" % exc, file=sys.stderr)
        code = 1
    sys.exit(code)
