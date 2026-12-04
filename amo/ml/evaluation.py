"""Metrics on untouched groups. Closed-set ranking and operational abstention are distinct."""

import json
import re
import time
from collections import Counter

import numpy as np
from scipy.special import softmax
from sklearn.metrics import (
    accuracy_score,
    confusion_matrix,
    f1_score,
    precision_recall_fscore_support,
    roc_auc_score,
)

from .model import scores


def _rate(numerator, denominator):
    return float(numerator / denominator) if denominator else None


def calibration_error(y, proba, bins=10):
    confidence = proba.max(axis=1)
    correct = y == proba.argmax(axis=1)
    groups = np.minimum((confidence * bins).astype(int), bins - 1)
    return sum(
        float(mask.mean() * abs(correct[mask].mean() - confidence[mask].mean()))
        for i in range(bins)
        if (mask := groups == i).any()
    )


def grouped_interval(rows, correct, keep):
    """Percentile interval resampling entire connected groups, including all sibling responses."""
    from .splits import groups

    indexed = [{**r, "_index": i} for i, r in enumerate(rows) if keep[i]]
    blocks = groups(indexed)
    if len(blocks) < 2:
        return None
    totals = np.asarray(
        [[sum(correct[r["_index"]] for r in block), len(block)] for block in blocks]
    )
    random = np.random.default_rng(42)
    estimates = []
    for _ in range(1000):
        numerator, denominator = totals[
            random.integers(len(blocks), size=len(blocks))
        ].sum(axis=0)
        estimates.append(numerator / denominator)
    return np.quantile(estimates, [0.025, 0.975]).tolist()


def closed_metrics(y, probabilities, labels):
    if not len(y):
        return None
    predicted = probabilities.argmax(axis=1)
    indices = np.arange(len(labels))
    precision, recall, f1, support = precision_recall_fscore_support(
        y, predicted, labels=indices, zero_division=0
    )
    auc = [
        roc_auc_score(y == i, probabilities[:, i])
        for i in indices
        if 0 < (y == i).sum() < len(y)
    ]
    return {
        "n": len(y),
        "accuracy": float(accuracy_score(y, predicted)),
        "balanced_accuracy": float(recall[support > 0].mean()),
        "macro_f1": float(
            f1_score(y, predicted, labels=indices, average="macro", zero_division=0)
        ),
        "macro_ovr_auroc": float(np.mean(auc)) if auc else None,
        "ece_10": calibration_error(y, probabilities),
        "nll": float(
            -np.log(np.maximum(probabilities[np.arange(len(y)), y], 1e-15)).mean()
        ),
        "confusion_rows_true": confusion_matrix(y, predicted, labels=indices).tolist(),
        "per_class": {
            label: {
                "precision": float(precision[i]),
                "recall": float(recall[i]),
                "f1": float(f1[i]),
                "n": int(support[i]),
            }
            for i, label in enumerate(labels)
        },
    }


def evaluate(model, rows, *, detailed=True):
    if not rows:
        return {"n": 0}
    indices = {label: i for i, label in enumerate(model.labels)}
    y = np.asarray([indices.get(row["label"], -1) for row in rows])
    known = y >= 0
    x = model.transform(rows)
    raw = scores(model.estimator, x)
    temperature, _, _ = model.reference(rows[0].get("prefix_tokens"))
    probabilities = softmax(raw / temperature, axis=1)
    distances = model.distances(x)
    decisions = [
        model.decide(row, logits, p, distance)
        for row, logits, p, distance in zip(
            rows, raw, probabilities, distances, strict=True
        )
    ]
    accepted = np.asarray([d["status"] == "known" for d in decisions])
    unknown = np.asarray([d["status"] == "unknown" for d in decisions])
    correct = y == probabilities.argmax(axis=1)
    closed = closed_metrics(y[known], probabilities[known], model.labels)
    if detailed and closed:
        closed["group_bootstrap_accuracy_95"] = grouped_interval(rows, correct, known)
    if not detailed and closed:
        closed = {k: closed[k] for k in ("n", "accuracy", "macro_f1", "ece_10")}
    result = {
        "n": len(rows),
        "closed_known_before_abstention": closed,
        "unknown_n": int((~known).sum()),
        "unknown_recall": _rate((unknown & ~known).sum(), (~known).sum()),
        "false_unknown_rate": _rate((unknown & known).sum(), known.sum()),
        "missed_unknown_including_abstentions": _rate(
            (~unknown & ~known).sum(), (~known).sum()
        ),
        "unknown_accepted_as_known": _rate((accepted & ~known).sum(), (~known).sum()),
        "coverage": float(accepted.mean()),
        "selective_accuracy": _rate((accepted & correct).sum(), accepted.sum()),
        "decisions": dict(Counter(d["reason"] for d in decisions)),
    }
    if known.any() and not known.all():
        result["unknown_auroc"] = {
            "nearest_centroid": float(roc_auc_score(~known, distances)),
            "low_max_probability": float(
                roc_auc_score(~known, -probabilities.max(axis=1))
            ),
        }
    return result


def latency(model, rows):
    times = []
    for row in rows[:32]:
        start = time.perf_counter()
        model.predict_one(row)
        times.append((time.perf_counter() - start) * 1000)
    return {
        "n": len(times),
        "p50_ms": float(np.median(times)),
        "p95_ms": float(np.quantile(times, 0.95)),
    }


def frozen_report(model_dir, client, version=None, records=None):
    """Read archived metrics, or independently evaluate a new, disjoint file."""
    from . import VERSION, _load, client_dir
    from .splits import eligible, expand_prefixes
    from .train import membership

    root = client_dir(model_dir, client)
    if version is None:
        version = json.loads((root / "active.json").read_text(encoding="utf-8"))[
            "version"
        ]
    if not re.fullmatch("[a-f0-9]{32}", version):
        raise ValueError("invalid version")
    directory = root / version
    if records is None:
        report = json.loads((directory / "report.json").read_text(encoding="utf-8"))
        return {"model_version": version, **report}
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    path = directory / "model.joblib"
    bundle = _load(path, manifest["sha256"], path.stat().st_mtime_ns)
    if bundle["client"] != client or bundle["version"] != VERSION:
        raise ValueError("incompatible model")
    rows, excluded = eligible(records, client)
    rows = expand_prefixes(rows)
    if not rows:
        raise ValueError("no eligible independent samples")
    if membership(rows).intersection(bundle["membership"]):
        raise ValueError(
            "independent evaluation overlaps a previous conversation, family or sample"
        )
    full = [r for r in rows if not r.get("prefix_tokens")]
    sizes = sorted({r["prefix_tokens"] for r in rows if r.get("prefix_tokens")})
    result = {}
    for name, model in bundle["models"].items():
        if model.encoder and any(
            (r["features"].get("encoder"), len(r["features"].get("semantic") or []))
            != model.encoder
            for r in rows
        ):
            raise ValueError("incompatible evaluation encoder")
        result[name] = {
            "algorithm": model.algorithm,
            "labels": model.labels,
            "test": evaluate(model, full),
            "prefix_transfer_estimated_tokens": {
                str(n): evaluate(
                    model,
                    [r for r in rows if r.get("prefix_tokens") == n],
                    detailed=False,
                )
                for n in sizes
            },
        }
    return {
        "model_version": version,
        "client": client,
        "excluded": excluded,
        "schemes": result,
    }
