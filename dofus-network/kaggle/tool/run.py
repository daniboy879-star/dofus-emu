#!/usr/bin/env python3
"""Kaggle GPU training: encoder30_v15 command encoder + ONNX export.

Trains the tool head (and optional zero-init residual tool adapter) on top of
a frozen pretrained encoder30_v15 trunk when a checkpoint exists in the
toolkit dataset. If no checkpoint exists, trains a full model from scratch
with weight decay, label smoothing, and higher dropout to avoid overfitting
on 16k rows.

Exports FP32 + dynamically quantized INT8 ONNX models to /kaggle/working.
Fully self-contained — no agent package imports.
"""

from __future__ import annotations

import copy
import inspect
import json
import math
import random
import sys
import time
from pathlib import Path

import numpy as np
import torch
from torch import nn

WORK = Path("/kaggle/working")
TOOLKIT = Path("/kaggle/input/datasets/tajdinenizar/thx-02-sim-toolkit")

# ── Model & Training Config (matches encoder30_v15 metrics.json) ────────────
SEED = 42
VOCAB_SIZE = 4096
MAX_SEQ_LEN = 256
D_MODEL = 512
N_LAYERS = 7
N_HEADS = 8
FFN = 2048
DROPOUT = 0.1

EPOCHS_FROM_SCRATCH = 80
EPOCHS_FROZEN = 30
LR_FROM_SCRATCH = 3e-4
LR_FROZEN = 1e-3
WEIGHT_DECAY_FROM_SCRATCH = 0.05
WEIGHT_DECAY_FROZEN = 1e-2
LABEL_SMOOTHING = 0.1
GRAD_CLIP = 1.0
PATIENCE = 6

USE_TOOL_ADAPTER = True
ADAPTER_BOTTLENECK = 128

# ── Device ─────────────────────────────────────────────────────────────────
DEVICE = torch.device("cuda" if torch.cuda.is_available() else "cpu")


def seed_everything(seed: int) -> None:
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(seed)


# ── Transformer Trunk (inlined from ai/transformer.py) ─────────────────────
class EncoderConfig:
    def __init__(
        self,
        vocab_size: int,
        max_seq_len: int,
        d_model: int,
        n_layers: int,
        n_heads: int,
        ffn: int,
        dropout: float,
        use_anchors: bool = True,
        anchor_scale: float = 10.0,
        use_tool_adapter: bool = True,
        adapter_bottleneck: int = 128,
    ):
        self.vocab_size = vocab_size
        self.max_seq_len = max_seq_len
        self.d_model = d_model
        self.n_layers = n_layers
        self.n_heads = n_heads
        self.ffn = ffn
        self.dropout = dropout
        self.use_anchors = use_anchors
        self.anchor_scale = anchor_scale
        self.use_tool_adapter = use_tool_adapter
        self.adapter_bottleneck = adapter_bottleneck


def build_trunk(config: EncoderConfig):
    tok_emb = nn.Embedding(config.vocab_size, config.d_model)
    pos_emb = nn.Embedding(config.max_seq_len, config.d_model)
    layer = nn.TransformerEncoderLayer(
        d_model=config.d_model,
        nhead=config.n_heads,
        dim_feedforward=config.ffn,
        dropout=config.dropout,
        activation="gelu",
        batch_first=True,
        norm_first=True,
    )
    encoder = nn.TransformerEncoder(
        layer, num_layers=config.n_layers, enable_nested_tensor=False
    )
    norm = nn.LayerNorm(config.d_model)
    return tok_emb, pos_emb, encoder, norm


def init_weights(module: nn.Module) -> None:
    if isinstance(module, nn.Linear):
        nn.init.normal_(module.weight, mean=0.0, std=0.02)
        if module.bias is not None:
            nn.init.zeros_(module.bias)
    elif isinstance(module, nn.Embedding):
        nn.init.normal_(module.weight, mean=0.0, std=0.02)


class ResidualAdapter(nn.Module):
    """Zero-initialized bottleneck adapter so training starts from exact trunk output."""

    def __init__(self, d_model: int, bottleneck: int, dropout: float):
        super().__init__()
        self.norm = nn.LayerNorm(d_model)
        self.down = nn.Linear(d_model, bottleneck)
        self.act = nn.GELU()
        self.drop = nn.Dropout(dropout)
        self.up = nn.Linear(bottleneck, d_model)
        nn.init.zeros_(self.up.weight)
        nn.init.zeros_(self.up.bias)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return x + self.up(self.drop(self.act(self.down(self.norm(x)))))


# ── Encoder Policy (inlined from ai/encoder_policy.py) ─────────────────────
class EncoderPolicy(nn.Module):
    def __init__(
        self,
        config: EncoderConfig,
        n_fields: int,
        n_tools: int,
        enum_sizes: list[int],
    ):
        super().__init__()
        self.config = config
        self.tok_emb, self.pos_emb, self.encoder, self.norm = build_trunk(config)
        self.field_emb = nn.Embedding(n_fields, config.d_model)
        self.presence_bias = nn.Parameter(torch.zeros(n_fields))
        self.bool_bias = nn.Parameter(torch.zeros(n_fields))
        self.start_proj = nn.Linear(config.d_model, config.d_model)
        self.end_proj = nn.Linear(config.d_model, config.d_model)
        self.tool_head = nn.Linear(config.d_model, n_tools)
        self.lex_tool = nn.Linear(config.d_model, n_tools)
        self.enum_heads = nn.ModuleList(
            [nn.Linear(config.d_model, size) for size in enum_sizes]
        )
        self.dropout = nn.Dropout(config.dropout)
        self.apply(init_weights)

        # Kept separate from `pooled` so pretrained field/enum heads stay aligned
        self.tool_adapter = (
            ResidualAdapter(config.d_model, config.adapter_bottleneck, config.dropout)
            if config.use_tool_adapter
            else nn.Identity()
        )
        self._trunk_frozen = False

    def freeze_trunk(self) -> None:
        self._trunk_frozen = True
        for mod in (self.tok_emb, self.pos_emb, self.encoder, self.norm):
            for param in mod.parameters():
                param.requires_grad = False
            mod.eval()

    def train(self, mode: bool = True):
        super().train(mode)
        # Keep frozen trunk deterministic (no transformer dropout noise)
        if mode and self._trunk_frozen:
            for mod in (self.tok_emb, self.pos_emb, self.encoder, self.norm):
                mod.eval()
        return self

    def _encode_trunk(
        self, input_ids: torch.Tensor, attention_mask: torch.Tensor | None
    ) -> torch.Tensor:
        _batch, length = input_ids.shape
        if length > self.config.max_seq_len:
            raise ValueError(
                f"sequence of {length} exceeds max_seq_len {self.config.max_seq_len}"
            )
        positions = torch.arange(length, device=input_ids.device)
        hidden = self.tok_emb(input_ids) + self.pos_emb(positions)
        padding = attention_mask.eq(0) if attention_mask is not None else None
        hidden = self.encoder(hidden, src_key_padding_mask=padding)
        return self.norm(hidden)

    def forward(
        self, input_ids: torch.Tensor, attention_mask: torch.Tensor | None = None
    ) -> dict[str, torch.Tensor | list[torch.Tensor]]:
        # Skip storing trunk activations during training when trunk is frozen
        if self.training and self._trunk_frozen:
            with torch.no_grad():
                hidden = self._encode_trunk(input_ids, attention_mask)
        else:
            hidden = self._encode_trunk(input_ids, attention_mask)

        if attention_mask is not None:
            mask = attention_mask.unsqueeze(-1).float()
            pooled = (hidden * mask).sum(dim=1) / mask.sum(dim=1).clamp(min=1.0)
        else:
            pooled = hidden.mean(dim=1)

        pooled = self.dropout(pooled)
        tool_feat = self.tool_adapter(pooled)

        if self.config.use_anchors:
            weights = nn.functional.normalize(self.tool_head.weight, dim=-1)
            tool_logits = (
                nn.functional.normalize(tool_feat, dim=-1)
                @ weights.t()
                * self.config.anchor_scale
            )
            lexical_tool = torch.zeros_like(tool_logits)
        else:
            lexical = self.lex_tool(self.tok_emb(input_ids))
            if attention_mask is not None:
                lexical_weight = attention_mask.unsqueeze(-1).to(lexical.dtype)
            else:
                lexical_weight = torch.ones_like(lexical[..., :1])
            lexical_tool = (lexical * lexical_weight).sum(dim=1) / (
                lexical_weight.sum(dim=1).clamp_min(1.0)
            )
            tool_logits = self.tool_head(tool_feat)

        field_weights = self.field_emb.weight
        start = torch.matmul(self.start_proj(hidden), field_weights.t()).transpose(1, 2)
        end = torch.matmul(self.end_proj(hidden), field_weights.t()).transpose(1, 2)
        presence = torch.matmul(pooled, field_weights.t()) + self.presence_bias
        bool_logits = torch.matmul(pooled, field_weights.t()) + self.bool_bias

        return {
            "pooled": pooled,
            "tool": tool_logits + lexical_tool,
            "presence": presence,
            "bool": bool_logits,
            "span_start": start,
            "span_end": end,
            "enum": [head(pooled) for head in self.enum_heads],
        }


class OnnxExportWrapper(nn.Module):
    """Flattens EncoderPolicy dict output into an ordered tuple matching ONNX output_names."""

    def __init__(self, model: EncoderPolicy):
        super().__init__()
        self.model = model

    def forward(
        self, input_ids: torch.Tensor, attention_mask: torch.Tensor
    ) -> tuple[torch.Tensor, ...]:
        out = self.model(input_ids, attention_mask)
        return (
            out["tool"],
            out["presence"],
            out["bool"],
            out["span_start"],
            out["span_end"],
            *out["enum"],
        )


# ── Data Loading ───────────────────────────────────────────────────────────
def load_corpus(path: Path) -> list[dict]:
    """Load JSONL rows with integer token ID list `x` and integer tool index `y`."""
    rows: list[dict] = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    if not rows:
        raise ValueError(f"Empty corpus: {path}")

    sample_x = rows[0]["x"]
    if not isinstance(sample_x, list) or not sample_x:
        raise ValueError(
            f"Expected non-empty token list in row['x'], got {type(sample_x)}"
        )
    # Convert any float features to ints (round + clip to vocab range)
    if any(isinstance(v, float) for v in sample_x):
        print("WARNING: corpus contains float features; rounding to ints", flush=True)
        for row in rows:
            row["x"] = [int(round(v)) for v in row["x"]]
    return rows


def collate(
    rows: list[dict], vocab_size: int
) -> tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
    batch = len(rows)
    max_len = min(MAX_SEQ_LEN, max(len(r["x"]) for r in rows))
    input_ids = np.zeros((batch, max_len), dtype=np.int64)
    attention_mask = np.zeros((batch, max_len), dtype=np.int64)
    y_tool = np.zeros(batch, dtype=np.int64)

    for i, row in enumerate(rows):
        x = np.asarray(row["x"][:max_len], dtype=np.int64)
        np.clip(x, 0, vocab_size - 1, out=x)
        input_ids[i, : len(x)] = x
        attention_mask[i, : len(x)] = 1
        y_tool[i] = int(row["y"])

    return (
        torch.from_numpy(input_ids).to(DEVICE, non_blocking=True),
        torch.from_numpy(attention_mask).to(DEVICE, non_blocking=True),
        torch.from_numpy(y_tool).to(DEVICE, non_blocking=True),
    )


def load_schema() -> tuple[int, int, list[int]]:
    cap_path = TOOLKIT / "data" / "capabilities.json"
    if not cap_path.exists():
        print("capabilities.json not found; using defaults (31 tools, 44 fields)", flush=True)
        return 31, 44, []

    with open(cap_path, encoding="utf-8") as f:
        caps = json.load(f)

    capabilities = caps["capabilities"]
    n_tools = len(capabilities)
    all_fields = sorted(
        {p for c in capabilities for p in c.get("params", {})}
    )
    enum_sizes = [
        len(p["enum"])
        for c in capabilities
        for p in c.get("params", {}).values()
        if "enum" in p
    ]
    return n_tools, len(all_fields), enum_sizes


# ── Stage 1: Train Encoder ─────────────────────────────────────────────────
def train_encoder(
    train_path: Path,
    val_path: Path,
    epochs: int = EPOCHS_FROM_SCRATCH,
    batch_size: int = 64,
    lr: float = LR_FROM_SCRATCH,
) -> tuple[EncoderPolicy, EncoderConfig, dict]:
    print(f"\n=== Stage 1: Train encoder on {train_path} ===", flush=True)

    train_rows = load_corpus(train_path)
    val_rows = load_corpus(val_path)
    print(f"Train rows: {len(train_rows)}, Val rows: {len(val_rows)}", flush=True)

    n_tools, n_fields, enum_sizes = load_schema()
    print(
        f"Schema: n_tools={n_tools}, n_fields={n_fields}, n_enums={len(enum_sizes)}",
        flush=True,
    )

    max_y = max(max(int(r["y"]) for r in train_rows), max(int(r["y"]) for r in val_rows))
    if max_y >= n_tools:
        raise ValueError(f"Label y={max_y} out of bounds for n_tools={n_tools}")

    config = EncoderConfig(
        vocab_size=VOCAB_SIZE,
        max_seq_len=MAX_SEQ_LEN,
        d_model=D_MODEL,
        n_layers=N_LAYERS,
        n_heads=N_HEADS,
        ffn=FFN,
        dropout=DROPOUT,
        use_anchors=True,
        anchor_scale=10.0,
        use_tool_adapter=USE_TOOL_ADAPTER,
        adapter_bottleneck=ADAPTER_BOTTLENECK,
    )
    model = EncoderPolicy(config, n_fields, n_tools, enum_sizes).to(DEVICE)

    # Load pretrained checkpoint if available
    ckpt_path = TOOLKIT / "models" / "encoder30_v15" / "model.pt"
    ckpt_loaded = False
    if ckpt_path.exists():
        print(f"Loading checkpoint from {ckpt_path}", flush=True)
        blob = torch.load(ckpt_path, map_location="cpu", weights_only=False)
        state = blob["state_dict"] if isinstance(blob, dict) and "state_dict" in blob else blob
        model_dict = model.state_dict()
        matched = {
            k: v
            for k, v in state.items()
            if k in model_dict and model_dict[k].shape == v.shape
        }
        skipped = [k for k in state if k not in matched]
        model_dict.update(matched)
        model.load_state_dict(model_dict)
        print(
            f"Loaded {len(matched)}/{len(model_dict)} tensors "
            f"(skipped {len(skipped)} mismatched/extra keys)",
            flush=True,
        )
        ckpt_loaded = True
    else:
        print("No checkpoint found; training from scratch", flush=True)

    if ckpt_loaded:
        # Frozen trunk + head-only training
        model.freeze_trunk()
        trainable_prefixes = ("tool_head", "tool_adapter", "lex_tool")
        for name, param in model.named_parameters():
            if not name.startswith(trainable_prefixes):
                param.requires_grad = False
        epochs = EPOCHS_FROZEN
        lr = LR_FROZEN
        weight_decay = WEIGHT_DECAY_FROZEN
        print("Mode: frozen trunk + head-only training", flush=True)
    else:
        # Full model training from scratch
        trainable_prefixes = ()  # everything trainable
        for name, param in model.named_parameters():
            param.requires_grad = True
        epochs = EPOCHS_FROM_SCRATCH
        lr = LR_FROM_SCRATCH
        weight_decay = WEIGHT_DECAY_FROM_SCRATCH
        print("Mode: full model training from scratch", flush=True)

    trainable_params = [p for p in model.parameters() if p.requires_grad]
    n_trainable = sum(p.numel() for p in trainable_params)
    n_total = sum(p.numel() for p in model.parameters())
    print(f"Trainable params: {n_trainable:,} / {n_total:,}", flush=True)

    opt = torch.optim.AdamW(trainable_params, lr=lr, weight_decay=weight_decay)
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(
        opt, T_max=epochs, eta_min=lr * 0.05
    )
    criterion = nn.CrossEntropyLoss(label_smoothing=LABEL_SMOOTHING)

    rng = random.Random(SEED)
    best_acc = -1.0
    best_loss = float("inf")
    best_epoch = 0
    best_state = copy.deepcopy(model.state_dict())
    history: list[dict] = []
    epochs_without_improvement = 0

    for epoch in range(1, epochs + 1):
        t0 = time.perf_counter()
        rng.shuffle(train_rows)

        model.train()
        train_loss_sum = 0.0
        train_correct = 0
        train_total = 0

        for i in range(0, len(train_rows), batch_size):
            batch_rows = train_rows[i : i + batch_size]
            input_ids, attn_mask, y_tool = collate(batch_rows, VOCAB_SIZE)
            opt.zero_grad(set_to_none=True)
            out = model(input_ids, attn_mask)
            loss = criterion(out["tool"], y_tool)
            loss.backward()
            nn.utils.clip_grad_norm_(trainable_params, GRAD_CLIP)
            opt.step()

            bs = len(batch_rows)
            train_loss_sum += loss.item() * bs
            train_correct += (out["tool"].argmax(dim=-1) == y_tool).sum().item()
            train_total += bs

        scheduler.step()

        # Validation
        model.eval()
        val_loss_sum = 0.0
        val_correct = 0
        val_total = 0
        with torch.inference_mode():
            for i in range(0, len(val_rows), batch_size):
                batch_rows = val_rows[i : i + batch_size]
                input_ids, attn_mask, y_tool = collate(batch_rows, VOCAB_SIZE)
                out = model(input_ids, attn_mask)
                loss = criterion(out["tool"], y_tool)
                bs = len(batch_rows)
                val_loss_sum += loss.item() * bs
                val_correct += (out["tool"].argmax(dim=-1) == y_tool).sum().item()
                val_total += bs

        train_loss = train_loss_sum / max(1, train_total)
        train_acc = train_correct / max(1, train_total)
        val_loss = val_loss_sum / max(1, val_total)
        val_acc = val_correct / max(1, val_total)
        dt = time.perf_counter() - t0

        improved = val_loss < best_loss
        if improved:
            best_acc = val_acc
            best_loss = val_loss
            best_epoch = epoch
            best_state = copy.deepcopy(model.state_dict())
            epochs_without_improvement = 0
        else:
            epochs_without_improvement += 1

        marker = " *" if improved else ""
        print(
            f"Epoch {epoch:02d}/{epochs} ({dt:.1f}s) | "
            f"lr={scheduler.get_last_lr()[0]:.2e} | "
            f"train_loss={train_loss:.4f} train_acc={train_acc:.4f} | "
            f"val_loss={val_loss:.4f} val_acc={val_acc:.4f}{marker}",
            flush=True,
        )
        history.append(
            {
                "epoch": epoch,
                "train_loss": round(train_loss, 6),
                "train_acc": round(train_acc, 6),
                "val_loss": round(val_loss, 6),
                "val_acc": round(val_acc, 6),
            }
        )

        if epochs_without_improvement >= PATIENCE:
            print(
                f"Early stopping at epoch {epoch} (no val_loss improvement for {PATIENCE} epochs)",
                flush=True,
            )
            break

    # Restore best checkpoint
    model.load_state_dict(best_state)
    print(
        f"Restored best checkpoint from epoch {best_epoch}: "
        f"val_acc={best_acc:.4f}, val_loss={best_loss:.4f}",
        flush=True,
    )

    metrics = {
        "best_epoch": best_epoch,
        "best_val_acc": round(best_acc, 6),
        "best_val_loss": round(best_loss, 6),
        "n_tools": n_tools,
        "n_fields": n_fields,
        "enum_sizes": enum_sizes,
        "use_tool_adapter": USE_TOOL_ADAPTER,
        "ckpt_loaded": ckpt_loaded,
        "history": history,
    }
    return model, config, metrics


# ── Stage 2: Export & Quantize ONNX ────────────────────────────────────────
def export_and_quantize_onnx(
    model: EncoderPolicy, fp32_path: Path, int8_path: Path
) -> None:
    print("\n=== Stage 2: Export ONNX (FP32 + INT8) ===", flush=True)
    model_cpu = copy.deepcopy(model).cpu().eval()
    wrapper = OnnxExportWrapper(model_cpu).eval()

    # Match collate() dtypes exactly (both int64)
    dummy_ids = torch.randint(0, VOCAB_SIZE, (2, 32), dtype=torch.int64)
    dummy_mask = torch.ones((2, 32), dtype=torch.int64)
    dummy_mask[1, 20:] = 0

    output_names = [
        "tool",
        "presence",
        "bool",
        "span_start",
        "span_end",
        *[f"enum_{i}" for i in range(len(model_cpu.enum_heads))],
    ]
    dynamic_axes = {
        "input_ids": {0: "batch", 1: "seq"},
        "attention_mask": {0: "batch", 1: "seq"},
        "tool": {0: "batch"},
        "presence": {0: "batch"},
        "bool": {0: "batch"},
        "span_start": {0: "batch", 2: "seq"},
        "span_end": {0: "batch", 2: "seq"},
        **{f"enum_{i}": {0: "batch"} for i in range(len(model_cpu.enum_heads))},
    }

    export_kwargs = dict(
        input_names=["input_ids", "attention_mask"],
        output_names=output_names,
        dynamic_axes=dynamic_axes,
        opset_version=13,
        do_constant_folding=True,
    )
    if "dynamo" in inspect.signature(torch.onnx.export).parameters:
        export_kwargs["dynamo"] = False

    # onnxscript is required by torch.onnx.export in torch>=2.x
    try:
        import onnxscript  # noqa: F401
    except ImportError:
        print("Installing onnxscript...", flush=True)
        import subprocess
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "onnxscript"], check=True)
        import onnxscript  # noqa: F401

    torch.onnx.export(wrapper, (dummy_ids, dummy_mask), str(fp32_path), **export_kwargs)
    print(f"FP32 ONNX exported: {fp32_path} ({fp32_path.stat().st_size / 1e6:.2f} MB)", flush=True)

    # Dynamic INT8 quantization + parity verification
    try:
        import onnxruntime as ort
        from onnxruntime.quantization import QuantType, quantize_dynamic

        quantize_dynamic(
            model_input=str(fp32_path),
            model_output=str(int8_path),
            weight_type=QuantType.QUInt8,
        )
        print(
            f"INT8 ONNX quantized: {int8_path} ({int8_path.stat().st_size / 1e6:.2f} MB)",
            flush=True,
        )

        with torch.inference_mode():
            pt_tool = wrapper(dummy_ids, dummy_mask)[0].numpy()

        feeds = {
            "input_ids": dummy_ids.numpy(),
            "attention_mask": dummy_mask.numpy(),
        }
        for label, onnx_path in (("FP32", fp32_path), ("INT8", int8_path)):
            sess = ort.InferenceSession(str(onnx_path), providers=["CPUExecutionProvider"])
            ort_tool = sess.run(["tool"], feeds)[0]
            max_diff = float(np.max(np.abs(pt_tool - ort_tool)))
            argmax_match = bool(np.array_equal(pt_tool.argmax(-1), ort_tool.argmax(-1)))
            print(
                f"Parity [{label}]: max_abs_diff={max_diff:.6f}, argmax_match={argmax_match}",
                flush=True,
            )
    except ImportError:
        print(
            "WARNING: onnxruntime not installed; skipping INT8 quantization and parity check. "
            "Install with `pip install onnxruntime` to produce the INT8 model.",
            flush=True,
        )


def main() -> int:
    seed_everything(SEED)
    print(f"Device: {DEVICE}", flush=True)
    if torch.cuda.is_available():
        print(f"GPU: {torch.cuda.get_device_name(0)}", flush=True)
        print(f"CUDA: {torch.version.cuda}", flush=True)

    WORK.mkdir(parents=True, exist_ok=True)

    train_path = TOOLKIT / "data" / "tool_sft_v3" / "train.jsonl"
    val_path = TOOLKIT / "data" / "tool_sft_v3" / "val.jsonl"

    if not train_path.exists():
        print(f"ERROR: {train_path} not found", flush=True)
        return 1
    if not val_path.exists():
        print(f"ERROR: {val_path} not found", flush=True)
        return 1

    model, config, metrics = train_encoder(
        train_path, val_path
    )

    # Save PyTorch checkpoint + metrics
    torch.save(
        {"state_dict": model.state_dict(), "config": vars(config), "metrics": metrics},
        WORK / "encoder30_v15_best.pt",
    )
    with open(WORK / "metrics.json", "w", encoding="utf-8") as f:
        json.dump(metrics, f, indent=2)

    export_and_quantize_onnx(
        model,
        fp32_path=WORK / "encoder30_v15_fp32.onnx",
        int8_path=WORK / "encoder30_v15_int8.onnx",
    )
    print("DONE", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())