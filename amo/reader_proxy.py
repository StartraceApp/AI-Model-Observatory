"""Explicit, offline Qwen3 reader for local response fingerprints.

No generation, account handling, tool calls, model downloads or model-provided
Python code. Imports torch only when the caller constructs the optional proxy.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import numpy as np

from .reader import HIDDEN, LAYERS, MAX_TOKENS, clean_reply, spectral_weights

REVISION = "c1899de289a04d12100db370d81485cdf75e47ca"
FILES = {
    "config.json": (
        726,
        "660db3b73d788119c04535e48cf9be5f55bc3100841a718637ae695b442f27dd",
    ),
    "tokenizer.json": (
        11422654,
        "aeb13307a71acd8fe81861d94ad54ab689df773318809eed3cbe794b4492dae4",
    ),
    "model.safetensors": (
        1503300328,
        "f47f71177f32bcd101b7573ec9171e6a57f4f4d31148d38e382306f42996874b",
    ),
}


def check_weights(folder: Path):
    for name, (size, digest) in FILES.items():
        path = folder / name
        if path.is_symlink() or not path.is_file() or path.stat().st_size != size:
            raise ValueError("reader files unavailable")
        with path.open("rb") as source:
            if hashlib.file_digest(source, "sha256").hexdigest() != digest:
                raise ValueError("reader file checksum mismatch")
    if any(
        (folder / name).exists()
        for name in ("adapter_config.json", "model.safetensors.index.json")
    ):
        raise ValueError("unexpected model adapter")


class LocalReader:
    """One frozen decoder, stopping after the last requested block (one-based)."""

    def __init__(self, folder: Path, layers=(14,), device="cpu"):
        layers = tuple(sorted(set(layers)))
        if not layers or not all(
            type(depth) is int and 1 <= depth <= LAYERS for depth in layers
        ):
            raise ValueError("invalid decoder depth")
        if device not in ("cpu", "cuda"):
            raise ValueError("unknown device")
        folder = Path(folder).resolve(strict=True)
        check_weights(folder)
        # Run in a dedicated process so the host and other model users are unaffected.
        os.environ.update(
            HF_HUB_OFFLINE="1",
            HF_HUB_DISABLE_TELEMETRY="1",
            TRANSFORMERS_OFFLINE="1",
            TOKENIZERS_PARALLELISM="false",
            HF_HUB_DISABLE_IMPLICIT_TOKEN="1",
            USE_TF="0",
            USE_FLAX="0",
        )
        import torch
        from tokenizers import Tokenizer
        from transformers import Qwen3Config, Qwen3Model
        from transformers.utils import logging as tf_logging

        self.torch = torch
        self.device = device
        self.layers = layers
        self.tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
        self.tokenizer.no_padding()
        self.tokenizer.no_truncation()
        cfg = Qwen3Config(**json.loads((folder / "config.json").read_bytes()))
        if cfg.hidden_size != HIDDEN or cfg.num_hidden_layers != LAYERS:
            raise ValueError("unexpected proxy architecture")
        cfg.num_hidden_layers = max(layers)
        cfg.use_cache = False
        if device == "cuda":
            if not torch.cuda.is_available() or not torch.cuda.is_bf16_supported():
                raise RuntimeError("BF16 CUDA unavailable")
            dtype = torch.bfloat16
        else:
            dtype = torch.float32
        previous = tf_logging.get_verbosity()
        try:
            tf_logging.set_verbosity_error()
            model, info = Qwen3Model.from_pretrained(
                str(folder),
                config=cfg,
                local_files_only=True,
                token=False,
                use_safetensors=True,
                torch_dtype=dtype,
                attn_implementation="sdpa",
                output_loading_info=True,
            )
        finally:
            tf_logging.set_verbosity(previous)
        if any(info.get(k) for k in ("missing_keys", "mismatched_keys", "error_msgs")):
            raise ValueError("incomplete proxy block")
        # Expose the residual stream after each block. Do not substitute the
        # final token normalization for an intermediate block's raw output.
        model.norm = torch.nn.Identity()
        self.model = model.eval().requires_grad_(False).to(device)

    def tokenize(self, text: str):
        ids = self.tokenizer.encode(clean_reply(text), add_special_tokens=False).ids
        if not 1 <= len(ids) <= MAX_TOKENS:
            raise ValueError("outside supported proxy length")
        return ids

    def encode(self, text: str):
        return self.batch([self.tokenize(text)])[0]

    def batch(self, items):
        """Return [responses, layers, DC|AC]. Only true token positions contribute."""
        if not 1 <= len(items) <= 128:
            raise ValueError("invalid reader batch size")
        lengths = [len(row) for row in items]
        if (
            not 1 <= min(lengths) <= max(lengths) <= MAX_TOKENS
            or len(items) * max(lengths) > 16384
        ):
            raise ValueError("invalid reader token count")
        ids = np.zeros((len(items), max(lengths)), dtype=np.int64)
        basis = np.zeros((len(items), 2, max(lengths)), dtype=np.float32)
        for i, (row, n) in enumerate(zip(items, lengths, strict=True)):
            a = np.asarray(row)
            if (
                a.dtype.kind not in "ui"
                or a.ndim != 1
                or a.min() < 0
                or a.max() >= self.model.config.vocab_size
            ):
                raise ValueError("invalid proxy tokens")
            ids[i, :n] = a
            basis[i, :, :n] = spectral_weights(n)
        t = self.torch
        with t.inference_mode():
            x = t.as_tensor(ids, device=self.device)
            w = t.as_tensor(basis, device=self.device)
            # Right padding cannot influence a preceding token in a causal decoder.
            # SDPA on an unpadded single message follows the same path.
            live = len(self.layers) == 1
            outputs = self.model(
                input_ids=x,
                use_cache=False,
                output_hidden_states=not live,
                output_attentions=False,
                return_dict=True,
            )
            states = (
                (outputs.last_hidden_state,)
                if live
                else tuple(outputs.hidden_states[d] for d in self.layers)
            )
            pooled = t.stack([t.bmm(w, s.float()).flatten(1) for s in states], dim=1)
            array = pooled.cpu().numpy()
        if not np.isfinite(array).all():
            raise ValueError("invalid proxy output")
        return array
