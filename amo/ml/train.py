"""Offline fit, evaluate, freeze and optionally promote one client-specific model."""

from __future__ import annotations

import copy
import hashlib
import importlib.metadata
import json
import os
import platform
import time
import uuid
import warnings
from collections import Counter
from pathlib import Path

import joblib
import numpy as np
import psutil
from sklearn.compose import ColumnTransformer
from sklearn.ensemble import RandomForestClassifier, VotingClassifier
from sklearn.exceptions import ConvergenceWarning
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import f1_score
from sklearn.neural_network import MLPClassifier
from sklearn.pipeline import make_pipeline
from sklearn.svm import LinearSVC
from threadpoolctl import threadpool_limits

from . import VERSION, client_dir
from .evaluation import evaluate, latency
from .model import META, Attribution, scores
from .splits import eligible, split


def membership(rows):
    return {
        hashlib.sha256(f"{field}\0{r[field]}".encode()).hexdigest()
        for r in rows
        for field in ("conversation_id", "family_id", "sample_id")
        if r.get(field)
    }


def candidates(seed, embedding_columns, style_columns, skipped):
    logistic = LogisticRegression(C=0.2, max_iter=500)
    forest = RandomForestClassifier(
        n_estimators=80, min_samples_leaf=2, random_state=seed, n_jobs=1
    )
    yield "logistic", logistic
    yield "linear_svm", LinearSVC(C=0.1, random_state=seed, max_iter=3000)
    yield "random_forest", forest
    yield (
        "mlp",
        MLPClassifier(hidden_layer_sizes=(48,), max_iter=100, random_state=seed),
    )
    yield (
        "soft_vote",
        VotingClassifier(
            [("lr", logistic), ("forest", forest)], voting="soft", n_jobs=1
        ),
    )
    if embedding_columns:
        yield (
            "style_lr",
            make_pipeline(
                ColumnTransformer([("style", "passthrough", style_columns)]),
                LogisticRegression(C=0.2, max_iter=500),
            ),
        )
        yield (
            "embedding_lr",
            make_pipeline(
                ColumnTransformer([("embedding", "passthrough", embedding_columns)]),
                LogisticRegression(max_iter=500),
            ),
        )
    else:
        skipped["embedding_lr"] = "no compatible local embeddings"
    try:
        from lightgbm import LGBMClassifier
    except (ImportError, OSError) as e:
        skipped["lightgbm"] = type(e).__name__
    else:
        yield (
            "lightgbm",
            LGBMClassifier(
                n_estimators=70,
                num_leaves=15,
                n_jobs=1,
                verbosity=-1,
                random_state=seed,
            ),
        )
    try:
        from xgboost import XGBClassifier
    except (ImportError, OSError) as e:
        skipped["xgboost"] = type(e).__name__
    else:
        yield (
            "xgboost",
            XGBClassifier(
                n_estimators=70,
                max_depth=4,
                n_jobs=1,
                random_state=seed,
                tree_method="hist",
                device=os.environ.get("AMO_XGB_DEVICE", "cpu"),
            ),
        )


def _encoder(rows):
    configs = {
        (r["features"].get("encoder"), len(r["features"].get("semantic") or []))
        for r in rows
    }
    if not any(n for _, n in configs):
        return None
    if len(configs) != 1 or not all(key and n for key, n in configs):
        raise ValueError(
            "use a single embedding version and size, or omit all embeddings"
        )
    return configs.pop()


def _fit_scheme(scheme, parts, seed, alpha, min_tokens, algorithms):
    fit = parts["train"]
    labels = sorted({r["label"] for r in fit})
    index = {label: i for i, label in enumerate(labels)}

    def targets(name):
        return np.asarray([index[r["label"]] for r in parts[name]])

    model = Attribution(scheme, _encoder(fit), labels, alpha, min_tokens)
    y = targets("train")
    x = model.fit_features(fit, y)
    validation = model.transform(parts["validation"])
    val_y = targets("validation")
    embedding_columns = [
        i
        for i, col in enumerate(model.columns.feature_names_)
        if col.startswith("embedding_")
    ]
    report = {"labels": labels, "features": x.shape[1], "trials": {}, "skipped": {}}
    trained = {}
    style_names = {name for r in fit for name in r["features"]["behavior"]}
    style_columns = [
        i for i, col in enumerate(model.columns.feature_names_) if col in style_names
    ]
    for name, estimator in candidates(
        seed, embedding_columns, style_columns, report["skipped"]
    ):
        if algorithms and name not in algorithms:
            continue
        start = time.perf_counter()
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", ConvergenceWarning)
            estimator.fit(x, y)
            val = scores(estimator, validation)
        val_pred = val.argmax(axis=1)
        if not np.isfinite(val).all():
            raise ValueError(f"nonfinite {name} validation scores")
        report["trials"][name] = {
            "validation_macro_f1": float(
                f1_score(val_y, val_pred, average="macro", zero_division=0)
            ),
            "fit_and_validation_s": time.perf_counter() - start,
            "convergence_warning": any(
                issubclass(w.category, ConvergenceWarning) for w in caught
            ),
        }
        trained[name] = estimator
    if not trained:
        raise ValueError("no requested algorithm is available")
    # Freeze the candidate decision before using any calibration or test outcomes.
    winner = max(trained, key=lambda key: report["trials"][key]["validation_macro_f1"])
    report["winner_by_validation"] = winner
    full = [r for r in parts["test"] if not r.get("prefix_tokens")]
    if not full:
        raise ValueError("test split requires full responses")
    prefix_sizes = sorted(
        {r["prefix_tokens"] for r in parts["test"] if r.get("prefix_tokens")}
    )
    calibration = [r for r in parts["calibration"] if not r.get("prefix_tokens")]
    if {r["label"] for r in calibration} != set(labels):
        raise ValueError("full-response calibration must cover all known labels")
    lengths = {
        r["prefix_tokens"] for r in parts["calibration"] if r.get("prefix_tokens")
    }
    for name, estimator in trained.items():
        candidate = copy.copy(model)
        candidate.algorithm = name
        candidate.estimator = estimator
        candidate.full_calibration = candidate.calibrate(
            calibration, np.asarray([index[r["label"]] for r in calibration])
        )
        candidate.prefix_calibrations = {}
        for length in sorted(lengths):
            subset = [
                r for r in parts["calibration"] if r.get("prefix_tokens") == length
            ]
            if {r["label"] for r in subset} == set(labels) and len(
                {r["_group"] for r in subset}
            ) + 1 >= 1 / alpha:
                candidate.prefix_calibrations[length] = candidate.calibrate(
                    subset, np.asarray([index[r["label"]] for r in subset])
                )
        trial = report["trials"][name]
        trial.update(
            temperature=candidate.full_calibration[0],
            test=evaluate(candidate, full),
            single_inference=latency(candidate, full),
        )
        if name == winner:
            best = candidate
            report["calibrated_prefixes"] = sorted(candidate.prefix_calibrations)
            report["prefix_transfer_estimated_tokens"] = {
                str(n): evaluate(
                    candidate,
                    [r for r in parts["test"] if r.get("prefix_tokens") == n],
                    detailed=False,
                )
                for n in prefix_sizes
            }
    return best, report


def _versions():
    versions = {"python": platform.python_version(), "platform": platform.system()}
    for name in (
        "scikit-learn",
        "numpy",
        "scipy",
        "lightgbm",
        "xgboost",
        "onnxruntime",
    ):
        try:
            versions[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            pass
    return versions


def _write(path, obj):
    path.write_text(
        json.dumps(obj, indent=2, ensure_ascii=False, allow_nan=False) + "\n",
        encoding="utf-8",
    )


def activate(model_dir, client, version):
    import re

    if not re.fullmatch("[a-f0-9]{32}", version):
        raise ValueError("invalid version")
    directory = client_dir(model_dir, client)
    manifest = json.loads(
        (directory / version / "manifest.json").read_text(encoding="utf-8")
    )
    if (
        manifest["client"] != client
        or manifest["version"] != version
        or not manifest["deployable"]
    ):
        raise ValueError("incompatible or evaluation-only model")
    with (directory / version / "model.joblib").open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != manifest["sha256"]:
            raise ValueError("artifact digest mismatch")
    temp = directory / (uuid.uuid4().hex + ".tmp")
    _write(temp, manifest)
    os.replace(temp, directory / "active.json")


def train(
    records,
    model_dir: Path,
    client: str,
    *,
    seed=42,
    alpha=0.05,
    min_tokens=32,
    strategy="auto",
    holdout=None,
    unknown=(),
    algorithms=None,
    publish=True,
):
    if not 0 < alpha < 0.5 or min_tokens < 1:
        raise ValueError("alpha must be between 0 and 0.5; min_tokens must be positive")
    transfer = holdout[1] if holdout and holdout[0] == "client" else None
    if transfer == client:
        raise ValueError("transfer client must differ from the training client")
    rows, excluded = eligible(records, client, transfer)
    parts, details = split(rows, seed, strategy, holdout, unknown)
    for name in ("train", "validation"):
        if any(row.get("prefix_tokens") for row in parts[name]):
            raise ValueError(
                "prefixes are for transfer evaluation, fit on complete responses"
            )
    encoder = _encoder(parts["train"])
    if encoder:
        for name in ("validation", "calibration", "test"):
            if _encoder(parts[name]) != encoder:
                raise ValueError("incompatible validation, calibration or test encoder")
    uses_context = any(
        r["features"].get("timing") or r["features"].get("tools")
        for r in parts["train"]
    )
    uses_metadata = any(
        any((r.get("metadata") or {}).get(k) for k in META) for r in parts["train"]
    )
    bundle = {
        "version": VERSION,
        "client": client,
        "min_tokens": min_tokens,
        "uses_context": uses_context,
        "models": {},
        "equivalent": {},
        "membership": membership(rows),
    }
    report = {
        "client": client,
        "extractor": VERSION,
        "encoder": encoder,
        "versions": _versions(),
        "seed": seed,
        "xgb_device_requested": os.environ.get("AMO_XGB_DEVICE", "cpu"),
        "alpha_per_gate": alpha,
        "min_estimated_tokens": min_tokens,
        "excluded": excluded,
        "split": details,
        "uses_timing_or_tools": uses_context,
        "training_label_sources": dict(
            Counter(r["label_source"] for r in parts["train"])
        ),
        "uses_metadata": uses_metadata,
        "schemes": {},
    }
    with threadpool_limits(limits=1):
        for scheme in "ABC":
            equivalent = {
                "B": "A" if not uses_context else None,
                "C": "B" if not uses_metadata else None,
            }.get(scheme)
            if equivalent:
                bundle["equivalent"][scheme] = equivalent
                model = copy.copy(bundle["models"][equivalent])
                model.scheme = scheme
                details = {
                    "same_as": equivalent,
                    "reason": "no additional training signals",
                }
            else:
                model, details = _fit_scheme(
                    scheme, parts, seed, alpha, min_tokens, algorithms
                )
            bundle["models"][scheme] = model
            report["schemes"][scheme] = details
    version = uuid.uuid4().hex
    directory = client_dir(model_dir, client) / version
    directory.mkdir(parents=True, mode=0o700)
    artifact = directory / "model.joblib"
    joblib.dump(bundle, artifact, compress=3)
    with artifact.open("rb") as stream:
        checksum = hashlib.file_digest(stream, "sha256").hexdigest()
    memory = psutil.Process().memory_info()
    report["resources"] = {
        "artifact_bytes": artifact.stat().st_size,
        "process_rss_bytes": memory.rss,
        "process_peak_working_set_bytes": getattr(memory, "peak_wset", None),
    }
    _write(directory / "report.json", report)
    _write(
        directory / "manifest.json",
        {
            "version": version,
            "sha256": checksum,
            "client": client,
            "deployable": not holdout,
        },
    )
    if publish and not holdout:
        activate(model_dir, client, version)
    return directory
