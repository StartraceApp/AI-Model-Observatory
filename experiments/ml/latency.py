"""Warm, in-process CPU extraction costs on fixed public responses."""

import json
import os
import time
from pathlib import Path

import numpy as np
import psutil

from amo.ml import extract

ROOT = Path(__file__).resolve().parent


def measure(rows):
    process = psutil.Process()
    before = process.memory_info().rss
    warmup = extract(rows[0]["output"], rows[0]["instruction"])
    if os.getenv("AMO_ENCODER_DIR") and warmup["semantic_status"] != "ready":
        raise RuntimeError(warmup["semantic_status"])
    times = []
    for row in rows:
        start = time.perf_counter()
        result = extract(row["output"], row["instruction"])
        times.append(1000 * (time.perf_counter() - start))
        if result["encoder"] != warmup["encoder"]:
            raise ValueError("encoder changed during benchmark")
    return {
        "encoder": warmup["encoder"],
        "n": len(times),
        "p50_ms": float(np.median(times)),
        "p95_ms": float(np.quantile(times, 0.95)),
        "process_rss_change_bytes_including_warmup": process.memory_info().rss - before,
    }


if __name__ == "__main__":
    directory = os.environ.pop("AMO_ENCODER_DIR")
    source = ROOT / "private" / "Meta-Llama-3-8B-Instruct.json"
    rows = json.loads(source.read_bytes())[:32]
    result = {
        "sample": "First 32 Meta-Llama-3-8B-Instruct prompt/answer pairs, warm CPU extraction",
        "style": measure(rows),
    }
    os.environ["AMO_ENCODER_DIR"] = directory
    result["semantic"] = measure(rows)
    (ROOT / "latency.json").write_text(
        json.dumps(result, indent=2) + "\n", encoding="utf-8"
    )
