"""Blindly compare a frozen reply classifier and two instances of the deployed v1 rule."""

import argparse
import hashlib
import importlib.util
import json
import os
import random
import shutil
import sqlite3
import tempfile
from collections import Counter
from contextlib import ExitStack, closing
from pathlib import Path
from types import SimpleNamespace

from amo import reply_similarity, reply_style
from amo.storage import DEFAULTS


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save(path, data):
    raw = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False).encode()
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(raw)
    try:
        if path.exists():
            if path.read_bytes() != raw:
                raise ValueError(f"Existing frozen result differs: {path.name}")
        else:
            os.link(temporary, path)
    finally:
        temporary.unlink()


def check_grid(rows, models, prompts_per_model):
    keys = {(row["configured_model"], row["prompt_id"]) for row in rows}
    if (
        len(rows) != len(keys)
        or {key[0] for key in keys} != set(models)
        or len({key[1] for key in keys}) != prompts_per_model
        or len(keys) != len(models) * prompts_per_model
    ):
        raise ValueError("Incomplete or repeated model/prompt cells")


def blind_rows(rows):
    # The scorer receives neither labels nor filenames, prompts, IDs, timings or call order.
    shuffled = list(rows)
    random.Random(191207).shuffle(shuffled)
    key, features = {}, {}
    for number, row in enumerate(shuffled):
        anonymous_id = f"r{number:04}"
        key[anonymous_id] = {
            k: row[k] for k in ("configured_model", "prompt_id", "fold_group")
        }
        original = row["features"]
        features[anonymous_id] = {
            "version": original["version"],
            "language": original["language"],
            "task": row["draft_task"],
            "usable_tokens": original["usable_tokens"],
            "behavior": {
                k: v
                for k, v in original["behavior"].items()
                if k not in {"question_coverage", "json_valid"}
            },
        }
    return key, features


def panel_scorer(module, path, stack, *, artifact=None):
    root = Path(
        stack.enter_context(tempfile.TemporaryDirectory(prefix="amo-baseline-"))
    )
    (root / "references").mkdir()
    panel_path = root / "references" / "reply-controls-v1.json"
    if artifact is None:
        shutil.copyfile(path, panel_path)
    else:
        document = read(path)
        if not reply_style.artifact_matches(artifact, document):
            raise ValueError("Candidate artifact does not match the reference snapshot")
        save(panel_path, document | {"style_model": artifact})
    db = stack.enter_context(closing(sqlite3.connect(root / "sandbox.sqlite")))
    index = SimpleNamespace(
        db=db, settings=DEFAULTS | {"monitor_enabled": True, "inference_enabled": True}
    )
    return lambda f: module.reference_match(index, f)


def summarize(preds, truth, models):
    by_model, by_batch = {}, {}
    ties = skips = reduced = 0
    for sample_id, row in truth.items():
        expected = row["configured_model"]
        prediction = preds[sample_id]
        labels = prediction["labels"]
        if not labels:
            skips += 1
            choice = "(abstained)"
        elif len(labels) > 1:
            ties += 1
            choice = "(tied)"
        else:
            choice = labels[0]
        reduced += 0 < prediction["config_count"] < len(models)
        by_model.setdefault(expected, Counter())[choice] += 1
        counts = by_batch.setdefault(row["fold_group"], {"hits": 0, "total": 0})
        counts["total"] += 1
        counts["hits"] += choice == expected
    hits = sum(by_model[label][label] for label in models)
    return {
        "hits": hits,
        "total": len(truth),
        "accuracy": hits / len(truth),
        "ties": ties,
        "abstentions": skips,
        "fewer_than_four_candidates": reduced,
        "by_model": {
            m: {"hits": by_model[m][m], "total": sum(by_model[m].values())}
            for m in models
        },
        "confusion": by_model,
        "by_batch": by_batch,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("work", "development", "artifact", "blind"):
        parser.add_argument(name, type=Path)
    parser.add_argument(
        "--standalone",
        action="store_true",
        help="separate three-question, single-turn transfer check",
    )
    args = parser.parse_args()
    output = args.work / "standalone" if args.standalone else args.work
    output.mkdir(exist_ok=True)
    freeze = read(args.work / "freeze.json")
    for key, path in {
        "development": args.development,
        "artifact": args.artifact,
        "production_predictor": Path(reply_style.__file__),
        "production_router": Path(reply_similarity.__file__),
        "evaluator": Path(__file__),
        "baseline_source": args.work / "baseline_v1.py",
        "baseline_panel": args.work / "baseline_panel.json",
    }.items():
        if sha(path) != freeze[key]:
            raise ValueError(f"Frozen input changed: {key}")
    dev, artifact = read(args.development), read(args.artifact)
    test = read(args.blind)
    train_rows, test_rows = dev["samples"], test["samples"]
    if not dev.get("complete") or not test.get("complete"):
        raise ValueError("Cannot evaluate unfinished panels")
    models = sorted({r["configured_model"] for r in train_rows})
    if len(models) != 4:
        raise ValueError("Expected four configured-model labels")
    check_grid(train_rows, models, 48)
    check_grid(test_rows, models, 3 if args.standalone else 24)
    for field in (
        "family_id",
        "fold_group",
        "batch_id",
        "prompt_id",
        "response_sha256",
    ):
        if {r[field] for r in train_rows} & {r[field] for r in test_rows}:
            raise ValueError(f"Development/blind overlap: {field}")
    if {r["prompt_sha256"] for r in train_rows} & {
        r.get("prompt_sha256") for r in test_rows
    }:
        raise ValueError("Development/blind overlap: question text")
    key, features = blind_rows(test_rows)
    save(output / "answer-key.json", key)
    spec = importlib.util.spec_from_file_location(
        "amo._frozen_baseline", args.work / "baseline_v1.py"
    )
    baseline = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(baseline)
    with ExitStack() as stack:
        methods = {
            "deployed": panel_scorer(
                baseline, args.work / "baseline_panel.json", stack
            ),
            "expanded": panel_scorer(baseline, args.development, stack),
            "candidate": panel_scorer(
                reply_similarity, args.development, stack, artifact=artifact
            ),
        }
        predictions = {}
        for name, score in methods.items():
            group = {}
            for sample_id, f in features.items():
                match = score(f) or {}
                group[sample_id] = {
                    "labels": match.get("labels", []),
                    "config_count": match.get("config_count", 0),
                    "method": match.get("method", "legacy" if match else "abstained"),
                }
            predictions[name] = group
    predictions_path = output / "predictions.json"
    save(predictions_path, predictions)
    # Reveal the key and count hits only after the three sets of calls have finished.
    key = read(output / "answer-key.json")
    report = {
        name: summarize(group, key, models)
        for name, group in read(predictions_path).items()
    }
    report["sha256"] = {
        "blind": sha(args.blind),
        "predictions": sha(predictions_path),
        "frozen": sha(args.work / "freeze.json"),
    }
    save(output / "blind-results.json", report)
    print(
        json.dumps(
            {
                k: {
                    m: r[m]
                    for m in (
                        "hits",
                        "total",
                        "by_model",
                        "abstentions",
                        "ties",
                        "by_batch",
                    )
                }
                for k, r in report.items()
                if k != "sha256"
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
