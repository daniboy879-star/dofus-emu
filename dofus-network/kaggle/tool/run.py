#!/usr/bin/env python3
"""Kaggle GPU training: encoder30_v15 command encoder + tool policy.

Fully self-contained — no agent package imports. Runs on Kaggle GPU.
Stage 1: Train the command encoder (frozen trunk + residual adapter + heads).
Stage 2: Train the 31-tool policy on the 42-dim corpus.
Exports ONNX models to /kaggle/working.
"""

from __future__ import annotations

import json
import math
import os
import sys
import time
from pathlib import Path

import numpy as np
import torch
from torch import nn

WORK = Path("/kaggle/working")
TOOLKIT = Path("/kaggle/input/datasets/tajdinenizar/thx-02-sim-toolkit")

# ── Model config (matches encoder30_v15 metrics.json) ──────────────────────
VOCAB_SIZE = 4096
MAX_SEQ_LEN = 256
D_MODEL = 512
N_LAYERS = 7
N_HEADS = 8
FFN = 2048
DROPOUT = 0.1

# ── Device ─────────────────────────────────────────────────────────────────
DEVICE = torch.device("cuda" if torch.cuda.is_available() else "cpu")
print(f"Device: {DEVICE}", flush=True)
if torch.cuda.is_available():
    print(f"GPU: {torch.cuda.get_device_name(0)}", flush=True)
    print(f"CUDA: {torch.version.cuda}", flush=True)


# ── Transformer trunk (inlined from ai/transformer.py) ─────────────────────
class EncoderConfig:
    def __init__(self, vocab_size, max_seq_len, d_model, n_layers, n_heads,
                 ffn, dropout, use_anchors=True, anchor_scale=10.0):
        self.vocab_size = vocab_size
        self.max_seq_len = max_seq_len
        self.d_model = d_model
        self.n_layers = n_layers
        self.n_heads = n_heads
        self.ffn = ffn
        self.dropout = dropout
        self.use_anchors = use_anchors
        self.anchor_scale = anchor_scale


def build_trunk(config):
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
        layer, num_layers=config.n_layers, enable_nested_tensor=False)
    norm = nn.LayerNorm(config.d_model)
    return tok_emb, pos_emb, encoder, norm


def init_weights(module):
    if isinstance(module, nn.Linear):
        nn.init.normal_(module.weight, mean=0.0, std=0.02)
        if module.bias is not None:
            nn.init.zeros_(module.bias)
    elif isinstance(module, nn.Embedding):
        nn.init.normal_(module.weight, mean=0.0, std=0.02)


# ── Encoder policy (inlined from ai/encoder_policy.py) ─────────────────────
# FIELDS and ENUM_FIELDS derived from capabilities.json at runtime


class EncoderPolicy(nn.Module):
    def __init__(self, config, n_fields, n_tools, n_enum_fields, enum_sizes):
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
        self.enum_heads = nn.ModuleList([
            nn.Linear(config.d_model, size) for size in enum_sizes
        ])
        self.dropout = nn.Dropout(config.dropout)
        self.apply(init_weights)

    def forward(self, input_ids, attention_mask=None):
        _batch, length = input_ids.shape
        if length > self.config.max_seq_len:
            raise ValueError(
                f"sequence of {length} exceeds max_seq_len {self.config.max_seq_len}")
        positions = torch.arange(length, device=input_ids.device)
        hidden = self.tok_emb(input_ids) + self.pos_emb(positions)
        padding = attention_mask.eq(0) if attention_mask is not None else None
        hidden = self.encoder(hidden, src_key_padding_mask=padding)
        hidden = self.norm(hidden)
        if attention_mask is not None:
            lengths = attention_mask.sum(dim=1).clamp_min(2)
            last_content = (lengths - 2).clamp_min(0)
            pooled = hidden[
                torch.arange(_batch, device=input_ids.device), last_content]
        else:
            pooled = hidden[:, -1]
        pooled = self.dropout(pooled)
        if self.config.use_anchors:
            weights = nn.functional.normalize(self.tool_head.weight, dim=-1)
            tool_logits = (nn.functional.normalize(pooled, dim=-1)
                           @ weights.t() * self.config.anchor_scale)
            lexical_tool = torch.zeros_like(tool_logits)
        else:
            lexical = self.lex_tool(self.tok_emb(input_ids))
            if attention_mask is not None:
                lexical_weight = attention_mask.unsqueeze(-1).to(lexical.dtype)
            else:
                lexical_weight = torch.ones_like(lexical[..., :1])
            lexical_tool = (lexical * lexical_weight).sum(dim=1) / (
                lexical_weight.sum(dim=1).clamp_min(1.0))
            tool_logits = self.tool_head(pooled)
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


# ── Data loading ───────────────────────────────────────────────────────────
def load_corpus(path):
    """Load train.jsonl / val.jsonl with 42-dim x, y tool index."""
    rows = []
    with open(path) as f:
        for line in f:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def collate(rows, vocab_size):
    """Convert rows to padded tensors."""
    batch = len(rows)
    max_len = min(MAX_SEQ_LEN, max(len(r["x"]) for r in rows))
    input_ids = np.zeros((batch, max_len), dtype=np.int64)
    attention_mask = np.zeros((batch, max_len), dtype=np.int64)
    y_tool = np.zeros(batch, dtype=np.int64)
    for i, row in enumerate(rows):
        x = row["x"][:max_len]
        input_ids[i, :len(x)] = x
        attention_mask[i, :len(x)] = 1
        y_tool[i] = row["y"]
    return (torch.from_numpy(input_ids).to(DEVICE),
            torch.from_numpy(attention_mask).to(DEVICE),
            torch.from_numpy(y_tool).to(DEVICE))


# ── Stage 1: Train encoder ─────────────────────────────────────────────────
def train_encoder(train_path, val_path, epochs=30, lr=1e-3):
    print(f"\n=== Stage 1: Train encoder on {train_path} ===", flush=True)

    train_rows = load_corpus(train_path)
    val_rows = load_corpus(val_path)
    print(f"Train rows: {len(train_rows)}, Val rows: {len(val_rows)}", flush=True)

    # Derive field info from capabilities
    cap_path = TOOLKIT / "data" / "capabilities.json"
    if cap_path.exists():
        with open(cap_path) as f:
            caps = json.load(f)
        tool_ids = [c["id"] for c in caps["capabilities"]]
        n_tools = len(tool_ids)
        # Count fields from all capabilities
        all_fields = set()
        for c in caps["capabilities"]:
            for p in c.get("params", {}):
                all_fields.add(p)
        n_fields = len(all_fields)
    else:
        n_tools = 31
        n_fields = 44

    # Enum field sizes (from capabilities enums)
    enum_sizes = []
    for c in caps["capabilities"] if cap_path.exists() else []:
        for pname, p in c.get("params", {}).items():
            if "enum" in p:
                enum_sizes.append(len(p["enum"]))

    config = EncoderConfig(
        vocab_size=VOCAB_SIZE, max_seq_len=MAX_SEQ_LEN,
        d_model=D_MODEL, n_layers=N_LAYERS, n_heads=N_HEADS,
        ffn=FFN, dropout=DROPOUT, use_anchors=True, anchor_scale=10.0,
    )
    model = EncoderPolicy(config, n_fields, n_tools, len(enum_sizes), enum_sizes)
    model.to(DEVICE)

    # Load frozen trunk from checkpoint if available
    ckpt_path = TOOLKIT / "models" / "encoder30_v15" / "model.pt"
    if ckpt_path.exists():
        print(f"Loading frozen trunk from {ckpt_path}", flush=True)
        blob = torch.load(ckpt_path, map_location="cpu", weights_only=False)
        state = blob["state_dict"]
        # Load matching trunk keys
        model_dict = model.state_dict()
        filtered = {k: v for k, v in state.items()
                    if k in model_dict and model_dict[k].shape == v.shape}
        model_dict.update(filtered)
        model.load_state_dict(model_dict)
        print(f"Loaded {len(filtered)} trunk params", flush=True)
    else:
        print("No checkpoint found; training from scratch", flush=True)

    # Freeze trunk, train heads only
    for name, param in model.named_parameters():
        if any(k in name for k in ("tok_emb", "pos_emb", "encoder", "norm")):
            param.requires_grad = False

    opt = torch.optim.Adam(
        [p for p in model.parameters() if p.requires_grad], lr=lr)
    criterion = nn.CrossEntropyLoss()

    best_val = 0.0
    for epoch in range(epochs):
        model.train()
        total_loss = 0
        n_batches = 0
        for i in range(0, len(train_rows), 64):
            batch_rows = train_rows[i:i + 64]
            input_ids, attn_mask, y_tool = collate(batch_rows, VOCAB_SIZE)
            opt.zero_grad()
            out = model(input_ids, attn_mask)
            loss = criterion(out["tool"], y_tool)
            loss.backward()
            opt.step()
            total_loss += loss.item()
            n_batches += 1

        # Val
        model.eval()
        val_correct = 0
        val_total = 0
        with torch.inference_mode():
            for i in range(0, len(val_rows), 64):
                batch_rows = val_rows[i:i + 64]
                input_ids, attn_mask, y_tool = collate(batch_rows, VOCAB_SIZE)
                out = model(input_ids, attn_mask)
                pred = out["tool"].argmax(dim=-1)
                val_correct += (pred == y_tool).sum().item()
                val_total += len(batch_rows)
        val_acc = val_correct / val_total if val_total else 0.0
        print(f"Epoch {epoch + 1}/{epochs}: "
              f"train_loss={total_loss / max(1, n_batches):.4f}, "
              f"val_acc={val_acc:.4f}", flush=True)
        best_val = max(best_val, val_acc)

    print(f"Best val accuracy: {best_val:.4f}", flush=True)
    return model, config


# ── Stage 2: Export ONNX ───────────────────────────────────────────────────
def export_onnx(model, path):
    model.eval()
    dummy_ids = torch.randint(0, VOCAB_SIZE, (1, 32), device=DEVICE)
    dummy_mask = torch.ones(1, 32, device=DEVICE)
    torch.onnx.export(
        model, (dummy_ids, dummy_mask), str(path),
        input_names=["input_ids", "attention_mask"],
        output_names=["tool", "presence", "bool", "span_start", "span_end"],
        dynamic_axes={
            "input_ids": {0: "batch", 1: "seq"},
            "attention_mask": {0: "batch", 1: "seq"},
        },
        opset_version=13,
        dynamo=False,
    )
    print(f"ONNX exported: {path} ({path.stat().st_size / 1e3:.1f} KB)", flush=True)


def main():
    WORK.mkdir(parents=True, exist_ok=True)

    train_path = TOOLKIT / "data" / "tool_sft_v3" / "train.jsonl"
    val_path = TOOLKIT / "data" / "tool_sft_v3" / "val.jsonl"

    if not train_path.exists():
        print(f"ERROR: {train_path} not found", flush=True)
        return 1

    model, config = train_encoder(train_path, val_path, epochs=20, lr=1e-3)
    export_onnx(model, WORK / "encoder30_v15_int8.onnx")
    print("DONE", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
