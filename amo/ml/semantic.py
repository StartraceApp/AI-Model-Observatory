"""Optional offline sentence encoder for BERT-compatible ONNX bundles."""

import hashlib
import os
from functools import lru_cache
from pathlib import Path

import numpy as np


@lru_cache(maxsize=1)
def _load(directory: Path, device: str, stamp: tuple):
    import onnxruntime as ort
    from tokenizers import Tokenizer

    providers = ["CPUExecutionProvider"]
    if device == "cuda" and "CUDAExecutionProvider" in ort.get_available_providers():
        providers.insert(0, "CUDAExecutionProvider")
    options = ort.SessionOptions()
    options.intra_op_num_threads = int(os.environ.get("AMO_ENCODER_THREADS", "1"))
    options.inter_op_num_threads = 1
    options.log_severity_level = 3
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    model = ort.InferenceSession(
        str(directory / "model.onnx"), options, providers=providers
    )
    tokenizer = Tokenizer.from_file(str(directory / "tokenizer.json"))
    tokenizer.enable_truncation(max_length=512)
    digest = hashlib.sha256()
    for name, *_ in stamp:
        with (directory / name).open("rb") as stream:
            digest.update(hashlib.file_digest(stream, "sha256").digest())
    return model, tokenizer, digest.hexdigest()


def encode(text: str, question: str) -> dict:
    directory = Path(os.environ["AMO_ENCODER_DIR"]).resolve()
    files = [
        directory / "model.onnx",
        directory / "tokenizer.json",
        *sorted(directory.glob("*.data")),
    ]
    stamp = tuple((p.name, p.stat().st_size, p.stat().st_mtime_ns) for p in files)
    model, tokenizer, fingerprint = _load(
        directory, os.getenv("AMO_ENCODER_DEVICE", "cpu"), stamp
    )
    pooling = os.getenv("AMO_ENCODER_POOLING", "mean")
    if pooling not in {"mean", "dc-ac"}:
        raise ValueError("unknown pooling mode")

    def embedding(value: str) -> np.ndarray:
        tokens = tokenizer.encode(value)
        fields = {
            "input_ids": tokens.ids,
            "attention_mask": tokens.attention_mask,
            "token_type_ids": tokens.type_ids,
        }
        inputs = {
            arg.name: np.asarray(
                [fields[arg.name]],
                dtype=np.int32 if arg.type == "tensor(int32)" else np.int64,
            )
            for arg in model.get_inputs()
        }
        vectors = model.run([model.get_outputs()[0].name], inputs)[0][0]
        if vectors.ndim == 2:
            states = vectors[np.asarray(tokens.attention_mask, dtype=bool)]
            vectors = states.mean(axis=0)
            if pooling == "dc-ac":
                phase = np.pi * (np.arange(len(states)) + 0.5) / len(states)
                first_ac = np.sqrt(2) * np.cos(phase) @ states / len(states)
                vectors = np.concatenate((vectors, first_ac))
        elif pooling == "dc-ac":
            raise ValueError("dc-ac requires token-level vectors")
        if (
            vectors.ndim != 1
            or not np.isfinite(vectors).all()
            or not np.linalg.norm(vectors)
        ):
            raise ValueError("invalid embedding")
        return vectors / np.linalg.norm(vectors)

    answer = embedding(text)
    result = {
        "encoder": pooling + "512-" + fingerprint,
        "semantic": answer.tolist(),
        "semantic_status": "ready",
    }
    if question:
        result["prompt_similarity"] = float(embedding(question) @ answer)
    return result
