"""Offline attribution benchmark. Only --download retrieves public files. No model calls."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import urllib.request
from pathlib import Path

REV = "cd543a149df89434d8a54582c0151c0b945c3d20"
SOURCES = (
    "Meta-Llama-3-8B-Instruct",
    "Mistral-7B-Instruct-v0.2",
    "Qwen2-72B-Instruct",
    "gemma-7b-it",
    "Mixtral-8x7B-Instruct-v0.1",
)
ROOT = Path(__file__).resolve().parent
CACHE = ROOT / "private"
URL = (
    "https://raw.githubusercontent.com/tatsu-lab/alpaca_eval/"
    + REV
    + "/results/{}/model_outputs.json"
)


def download():
    checksums = json.loads((ROOT / "sources.json").read_text(encoding="utf-8"))[
        "source_sha256"
    ]
    CACHE.mkdir(parents=True, exist_ok=True)
    for label in SOURCES:
        dest = CACHE / (label + ".json")
        if (
            dest.exists()
            and hashlib.sha256(dest.read_bytes()).hexdigest() == checksums[label]
        ):
            continue
        with urllib.request.urlopen(URL.format(label), timeout=120) as response:
            data = response.read()
        if hashlib.sha256(data).hexdigest() != checksums[label]:
            raise ValueError("unexpected upstream content")
        dest.write_bytes(data)
        print("Fetched", label, flush=True)


def records(text_only=False):
    import numpy as np
    from scipy.sparse.csgraph import connected_components
    from sklearn.feature_extraction.text import TfidfVectorizer

    from amo.ml import extract, prefixes, sanitize
    from amo.ml.splits import split

    files = {label: (CACHE / (label + ".json")).read_bytes() for label in SOURCES}
    sums = {key: hashlib.sha256(data).hexdigest() for key, data in files.items()}
    if (
        sums
        != json.loads((ROOT / "sources.json").read_text(encoding="utf-8"))[
            "source_sha256"
        ]
    ):
        raise ValueError("source digest mismatch")
    by_source = {
        label: {
            entry["instruction"]: entry["output"]
            for entry in json.loads(data)
            if entry["output"]
        }
        for label, data in files.items()
    }
    prompts = sorted(set.intersection(*(set(values) for values in by_source.values())))
    # Link near-identical normalized prompts and substantial duplicate answers before splitting.
    normalized = [re.sub(r"\d+", "0", p.casefold()) for p in prompts]
    matrix = TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 5)).fit_transform(
        normalized
    )
    similarity = (matrix @ matrix.T).toarray()
    connected = similarity >= 0.8
    owners = {}
    for i, prompt in enumerate(prompts):
        for values in by_source.values():
            answer = re.sub(r"\s+", " ", sanitize(values[prompt]).casefold())
            if len(answer) >= 100:
                connected[i, owners.setdefault(answer, i)] = True
    _, components = connected_components(connected, directed=False)
    base = []
    source_text = {}
    for i, prompt in enumerate(prompts):
        family = "family-" + str(components[i])
        for label, values in by_source.items():
            sample = f"{i}-{label}"
            source_text[sample] = (prompt, values[prompt])
            base.append(
                {
                    "client": "alpaca_eval",
                    "sample_id": sample,
                    "conversation_id": str(i),
                    "family_id": family,
                    "environment": "public-benchmark",
                    "label": label,
                    "label_source": "reported",
                }
            )
    partitions, _ = split(base, strategy="group")
    skipped = 0

    def features(answer, question):
        result = extract(answer, question)
        if (
            os.getenv("AMO_ENCODER_DIR")
            and result["usable_tokens"]
            and not result["semantic"]
        ):
            raise ValueError(result["semantic_status"])
        return result

    stem = "style" if text_only else "samples"
    if text_only:
        os.environ.pop("AMO_ENCODER_DIR", None)
    temporary = CACHE / (stem + ".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        for name, rows in partitions.items():
            for row in rows:
                row.pop("_group")
                question, answer = source_text[row["sample_id"]]
                full = {**row, "split": name, "features": features(answer, question)}
                if not full["features"]["usable_tokens"]:
                    skipped += 1
                    continue
                print(json.dumps(full, ensure_ascii=False), file=stream)
                if name in ("calibration", "test"):
                    for n, partial in prefixes(answer):
                        prefix = {
                            **row,
                            "split": name,
                            "prefix_tokens": n,
                            "features": features(partial, question),
                        }
                        if not prefix["features"]["usable_tokens"]:
                            skipped += 1
                            continue
                        print(json.dumps(prefix, ensure_ascii=False), file=stream)
    temporary.replace(CACHE / (stem + ".jsonl"))
    provenance = {
        "repository": "https://github.com/tatsu-lab/alpaca_eval/tree/" + REV,
        "source_sha256": sums,
        "shared_prompts": len(prompts),
        "prompt_groups": len(np.unique(components)),
        "held_out_source": SOURCES[-1],
        "skipped_empty": skipped,
    }
    (ROOT / "sources.json").write_text(
        json.dumps(provenance, indent=2), encoding="utf-8"
    )


def task_transfer():
    """One prespecified stress test: withhold code-family tasks and retain original test boundaries."""
    from amo.ml.__main__ import read_rows
    from amo.ml.train import train

    rows = [r for r in read_rows(CACHE / "samples.jsonl") if not r.get("prefix_tokens")]
    code_families = {r["family_id"] for r in rows if r["features"]["task"] == "code"}
    selected = [
        r
        for r in rows
        if (
            r["features"]["task"] == "code"
            if r["split"] == "test"
            else r["family_id"] not in code_families
        )
    ]
    directory = train(
        selected,
        CACHE / "models",
        "alpaca_eval",
        unknown=[SOURCES[-1]],
        algorithms=["logistic"],
        publish=False,
    )
    print(directory / "report.json")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--download", action="store_true")
    mode.add_argument("--task-transfer", action="store_true")
    mode.add_argument("--text-only", action="store_true")
    args = parser.parse_args()
    if args.download:
        download()
    elif args.task_transfer:
        task_transfer()
    else:
        records(args.text_only)
