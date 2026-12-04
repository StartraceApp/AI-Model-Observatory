"""Exploratory rotating-source rejection comparison confined to the original train prompts."""

import json
from pathlib import Path

import numpy as np
from sklearn.covariance import LedoitWolf
from sklearn.ensemble import IsolationForest
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score
from threadpoolctl import threadpool_limits

from amo.ml.__main__ import read_rows
from amo.ml.model import Attribution, group_max, tail_p
from amo.ml.splits import split

ROOT = Path(__file__).resolve().parent
ALPHA = 0.05


def experiment(rows, unknown):
    parts, manifest = split(
        [dict(r) for r in rows], seed=73, strategy="group", unknown=[unknown]
    )
    train, calibration, test = (parts[k] for k in ("train", "calibration", "test"))
    labels = sorted({r["label"] for r in train})
    y = np.array([labels.index(r["label"]) for r in train])
    unknown_mask = np.array([r["label"] == unknown for r in test])
    model = Attribution("A", None, labels, ALPHA, 32)
    x = model.fit_features(train, y)
    observed = model.transform(calibration + test)
    classifier = LogisticRegression(C=0.2, max_iter=500).fit(x, y)
    forest = IsolationForest(n_estimators=96, random_state=73, n_jobs=1).fit(x)
    covariance = LedoitWolf(assume_centered=True).fit(x - model.centers[y])
    scores = {
        "centroid": model.distances(observed),
        "shrinkage_mahalanobis": np.min(
            [covariance.mahalanobis(observed - center) for center in model.centers],
            axis=0,
        ),
        "isolation_forest": -forest.score_samples(observed),
        "low_logistic_confidence": 1 - classifier.predict_proba(observed).max(axis=1),
    }
    result = {}
    for name, values in scores.items():
        reference, test_scores = values[: len(calibration)], values[len(calibration) :]
        report = {"auroc": float(roc_auc_score(unknown_mask, test_scores))}
        for unit, distribution in (
            ("group_max", group_max(reference, calibration)),
            ("individual", np.sort(reference)),
        ):
            rejected = tail_p(distribution, test_scores) <= ALPHA
            report[unit] = {
                "calibration_units": len(distribution),
                "unknown_detected": int(rejected[unknown_mask].sum()),
                "known_false_rejections": int(rejected[~unknown_mask].sum()),
                "unknown_recall": float(rejected[unknown_mask].mean()),
                "false_unknown_rate": float(rejected[~unknown_mask].mean()),
            }
        result[name] = report
    return {
        "groups": manifest["groups"],
        "split_sha256": manifest["manifest_sha256"],
        "known_test": int((~unknown_mask).sum()),
        "unknown_test": int(unknown_mask.sum()),
        "methods": result,
    }


def main():
    rows = []
    for row in read_rows(ROOT / "private" / "style.jsonl"):
        if row.pop("split") == "train" and not row.get("prefix_tokens"):
            rows.append(row)
    with threadpool_limits(limits=1):
        trials = {
            label: experiment(rows, label)
            for label in sorted({r["label"] for r in rows})
        }
    summary = {}
    methods = next(iter(trials.values()))["methods"]
    for method in methods:
        results = [trial["methods"][method] for trial in trials.values()]
        summary[method] = {"auroc": float(np.mean([r["auroc"] for r in results]))}
        for unit in ("group_max", "individual"):
            summary[method][unit] = {
                metric: float(np.mean([r[unit][metric] for r in results]))
                for metric in ("unknown_recall", "false_unknown_rate")
            }
    report = {
        "scope": "Exploratory only. Original training prompt groups, all five sources before removing the unknown. No original validation, calibration or final test groups.",
        "seed": 73,
        "alpha_per_detector": ALPHA,
        "features": "style only",
        "threshold": "Smoothed upper-tail rank on known calibration scores. Group maxima control within-group multiplicity. Individual scores ignore dependence.",
        "decision": "Binary score rejection only, before short-text and ambiguous-candidate abstention.",
        "macro_over_held_out_sources": summary,
        "trials": trials,
    }
    (ROOT / "open-set-report.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
