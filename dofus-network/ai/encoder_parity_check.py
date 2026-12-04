#!/usr/bin/env python3
"""INT8 vs fp32 output parity check for the encoder model.

Loads ``models/encoder30_v15/model.pt`` (fp32 PyTorch) and
``models/encoder30_v15/encoder_int8.onnx`` (dynamic INT8 ONNX), runs both on
the same random token batch, and compares every output tensor (tool logits,
presence logits, bool logits, span_start/span_end, and each enum head).

Run from ``dofus-network/ai``::

    python encoder_parity_check.py

Exit 0 when every max abs diff is below threshold (default 0.05), exit 1
otherwise.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Dict

import numpy as np
import onnxruntime as ort
import torch
from torch import nn

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from ai.encoder_policy import EncoderConfig, EncoderPolicy

DEFAULT_MODEL_PT = REPO_ROOT / "models" / "encoder30_v15" / "model.pt"
DEFAULT_ONNX = REPO_ROOT / "models" / "encoder30_v15" / "encoder_int8.onnx"
DEFAULT_THRESHOLD = 0.05
DEFAULT_BATCH_SIZE = 10
DEFAULT_SEED = 1234

# Output names must match ``ai/export_encoder.py::_output_names()`` and the
# order ``session.run`` returns them in: tool, presence, bool, span_start,
# span_end, then one output per enum head.
OUTPUT_NAMES = ["tool", "presence", "bool", "span_start", "span_end"]


class _EmbeddedTokenizer:
    """Thin wrapper over the tokenizer_json embedded in the checkpoint.

    The ``tokenizers`` package is not a hard dependency of this check: we only
    need the vocab size and the special-token ids, both of which come straight
    from the embedded BPE vocab.
    """

    def __init__(self, tokenizer_json: object) -> None:
        data = json.loads(tokenizer_json) if isinstance(tokenizer_json, str) else tokenizer_json
        self._vocab: Dict[str, int] = data["model"]["vocab"]

    def get_vocab_size(self) -> int:
        return len(self._vocab)

    def token_to_id(self, token: str) -> int | None:
        return self._vocab.get(token)


def _config_from_blob(blob: Dict[str, object]) -> EncoderConfig:
    config = blob["config"]
    if isinstance(config, dict):
        fields = {field.name for field in EncoderConfig.__dataclass_fields__.values()}
        return EncoderConfig(**{k: v for k, v in config.items() if k in fields})
    return EncoderConfig(**config)  # type: ignore[arg-type]


def _load_fp32_model(path: Path) -> tuple:
    """Load the fp32 checkpoint into an architecture matching its own weights.

    The shipped schema has grown since ``encoder30_v15`` was trained/exported
    (16 tools / 44 fields / 6 enum heads there, more now), so output heads are
    resized to the checkpoint's dimensions before loading state. The trunk and
    embeddings are unchanged, so the forward pass reproduces exactly the graph
    that was exported to ONNX.
    """
    blob = torch.load(path, map_location="cpu", weights_only=False)
    state = blob["state_dict"]
    config = _config_from_blob(blob)
    model = EncoderPolicy(config)

    d_model = config.d_model
    n_tools = int(state["tool_head.weight"].shape[0])
    n_fields = int(state["field_emb.weight"].shape[0])

    model.tool_head = nn.Linear(d_model, n_tools)
    model.lex_tool = nn.Linear(d_model, n_tools)
    model.field_emb = nn.Embedding(n_fields, d_model)
    model.presence_bias = nn.Parameter(torch.zeros(n_fields))
    model.bool_bias = nn.Parameter(torch.zeros(n_fields))

    n_enum = sum(
        1 for key in state if key.startswith("enum_heads.") and key.endswith(".weight")
    )
    model.enum_heads = nn.ModuleList(
        [
            nn.Linear(d_model, int(state[f"enum_heads.{i}.weight"].shape[0]))
            for i in range(n_enum)
        ]
    )

    model.load_state_dict(state, strict=True)
    model.eval()
    return model, blob


def _special_id(tokenizer: _EmbeddedTokenizer, names, fallback: int) -> int:
    for name in names:
        value = tokenizer.token_to_id(name)
        if value is not None:
            return int(value)
    return int(fallback)


def _random_batch(
    tokenizer: _EmbeddedTokenizer,
    batch_size: int,
    seq_len: int,
    seed: int,
    device: torch.device,
) -> tuple[torch.Tensor, torch.Tensor]:
    """``batch_size`` random token sequences from the tokenizer vocab.

    Variable real length per row, padded with [PAD]; attention mask is 0 on
    padding so both runtimes exercise masked positions.
    """
    vocab_size = tokenizer.get_vocab_size()
    pad_id = _special_id(tokenizer, ["[PAD]", "PAD", "<pad>"], 0)
    bos_id = _special_id(tokenizer, ["[BOS]", "BOS", "<bos>"], 1)
    eos_id = _special_id(tokenizer, ["[EOS]", "EOS", "<eos>"], 2)

    generator = torch.Generator(device="cpu").manual_seed(seed)
    max_real = max(4, min(seq_len - 1, 96))
    lengths = torch.randint(4, max_real + 1, (batch_size,), generator=generator)

    input_ids = torch.full((batch_size, seq_len), pad_id, dtype=torch.long)
    attention_mask = torch.zeros((batch_size, seq_len), dtype=torch.long)
    for index in range(batch_size):
        n = int(lengths[index].item())
        ids = torch.randint(0, vocab_size, (n,), generator=generator)
        ids[0] = bos_id
        ids[-1] = eos_id
        input_ids[index, :n] = ids
        attention_mask[index, :n] = 1
    return input_ids.to(device), attention_mask.to(device)


def _torch_outputs(model: EncoderPolicy, input_ids, attention_mask) -> dict:
    with torch.inference_mode():
        return model(input_ids, attention_mask)


def _onnx_outputs(session: ort.InferenceSession, input_ids, attention_mask) -> dict:
    names = [output.name for output in session.get_outputs()]
    values = session.run(
        None,
        {
            "input_ids": input_ids.cpu().numpy(),
            "attention_mask": attention_mask.cpu().numpy(),
        },
    )
    return dict(zip(names, values))


def _max_abs_diff(torch_tensor: torch.Tensor, numpy_array: np.ndarray) -> float:
    return float(
        np.abs(
            torch_tensor.detach().cpu().numpy().astype(np.float32)
            - np.asarray(numpy_array, dtype=np.float32)
        ).max()
    )


def run_parity_check(
    model_pt: Path,
    onnx_path: Path,
    batch_size: int = DEFAULT_BATCH_SIZE,
    seq_len: int | None = None,
    seed: int = DEFAULT_SEED,
    threshold: float = DEFAULT_THRESHOLD,
    device: str = "cpu",
) -> dict:
    if not model_pt.is_file():
        raise SystemExit(f"fp32 checkpoint not found: {model_pt}")
    if not onnx_path.is_file():
        raise SystemExit(f"INT8 ONNX model not found: {onnx_path}")

    torch_device = torch.device(device)
    model, blob = _load_fp32_model(model_pt)
    tokenizer = _EmbeddedTokenizer(blob["tokenizer_json"])
    if seq_len is None:
        seq_len = int(model.config.max_seq_len)
    if seq_len > int(model.config.max_seq_len):
        raise SystemExit(
            f"--seq-len {seq_len} exceeds checkpoint max_seq_len "
            f"{model.config.max_seq_len}"
        )

    input_ids, attention_mask = _random_batch(
        tokenizer, batch_size, seq_len, seed, torch_device
    )

    torch_out = _torch_outputs(model, input_ids, attention_mask)
    session = ort.InferenceSession(
        str(onnx_path), providers=["CPUExecutionProvider"]
    )
    onnx_out = _onnx_outputs(session, input_ids, attention_mask)

    enum_count = len(torch_out["enum"])
    check_names = list(OUTPUT_NAMES) + [f"enum_{i}" for i in range(enum_count)]

    results = []
    for name in check_names:
        if name in OUTPUT_NAMES:
            torch_tensor = torch_out[name]
        else:
            torch_tensor = torch_out["enum"][int(name.split("_")[1])]
        numpy_array = onnx_out[name]
        if torch_tensor.shape != numpy_array.shape:
            raise SystemExit(
                f"shape mismatch on {name}: torch {tuple(torch_tensor.shape)} "
                f"vs onnx {tuple(numpy_array.shape)}"
            )
        diff = _max_abs_diff(torch_tensor, numpy_array)
        results.append(
            {
                "output": name,
                "shape": list(torch_tensor.shape),
                "max_abs_diff": diff,
                "passed": bool(diff < threshold),
            }
        )

    overall = all(item["passed"] for item in results)
    return {
        "model_pt": str(model_pt),
        "onnx": str(onnx_path),
        "batch_size": batch_size,
        "seq_len": seq_len,
        "seed": seed,
        "threshold": threshold,
        "device": device,
        "results": results,
        "passed": overall,
    }


def _report(report: dict) -> None:
    width = max(len(item["output"]) for item in report["results"])
    print("INT8 vs fp32 output parity — encoder30_v15")
    print(f"  fp32   : {report['model_pt']}")
    print(f"  int8   : {report['onnx']}")
    print(f"  batch  : {report['batch_size']} x {report['seq_len']} random token sequences "
          f"(seed {report['seed']})")
    print(f"  device : {report['device']}")
    print(f"  threshold: {report['threshold']}")
    print()
    print(f"{'output':<{width}}  shape            max_abs_diff   status")
    print(f"{'-' * width}  ----------------  ------------   ------")
    for item in report["results"]:
        shape = "x".join(str(dim) for dim in item["shape"])
        mark = "PASS" if item["passed"] else "FAIL"
        print(
            f"{item['output']:<{width}}  [{shape:<14}]  {item['max_abs_diff']:.6e}   {mark}"
        )
    print()
    count = len(report["results"])
    passed = sum(1 for item in report["results"] if item["passed"])
    verdict = "PASS" if report["passed"] else "FAIL"
    print(f"OVERALL: {verdict} ({passed}/{count} outputs within threshold "
          f"{report['threshold']})")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Compare INT8 ONNX encoder outputs against fp32 PyTorch outputs."
    )
    parser.add_argument("--model-pt", default=str(DEFAULT_MODEL_PT),
                        help="fp32 PyTorch checkpoint path")
    parser.add_argument("--onnx", default=str(DEFAULT_ONNX),
                        help="INT8 ONNX model path")
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE,
                        help="number of random sequences in the batch")
    parser.add_argument("--seq-len", type=int, default=None,
                        help="padded sequence length (default: checkpoint max_seq_len)")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED,
                        help="random seed for the input batch")
    parser.add_argument("--threshold", type=float, default=DEFAULT_THRESHOLD,
                        help="max abs diff threshold per output")
    parser.add_argument("--device", default="cpu", choices=("cpu", "cuda"),
                        help="torch device for the fp32 model")
    args = parser.parse_args(argv)

    report = run_parity_check(
        model_pt=Path(args.model_pt),
        onnx_path=Path(args.onnx),
        batch_size=args.batch_size,
        seq_len=args.seq_len,
        seed=args.seed,
        threshold=args.threshold,
        device=args.device,
    )
    _report(report)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
