"""Offline single-response novelty evaluation on reviewed JSONL. Never publishes."""

import argparse
import hashlib
import json
import math
from collections import Counter
from pathlib import Path

import numpy as np
from scipy.stats import binomtest
from sklearn.ensemble import HistGradientBoostingClassifier
from threadpoolctl import threadpool_limits

from .__main__ import read_rows
from .model import Attribution
from .novelty import NoveltyRank
from .splits import eligible, partition


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def rate(flags):
    n = len(flags)
    hits = int(flags.sum())
    ci = binomtest(hits, n).proportion_ci(method="exact")
    return {
        "hits": hits,
        "n": n,
        "rate": hits / n,
        "ci95": [float(ci.low), float(ci.high)],
    }


def evaluate(records, client, proxy, unknown, alpha=0.05, seed=42, strategy="auto"):
    proxy, unknown = set(proxy), set(unknown)
    if not proxy or not unknown or proxy & unknown or "" in proxy | unknown:
        raise ValueError("need disjoint nonempty proxy and unknown labels")
    if not 0.000001 <= alpha < 1:
        raise ValueError("alpha must be in [0.000001, 1)")
    report = {
        "status": "insufficient",
        "published": False,
        "client": client,
        "seed": seed,
        "alpha": alpha,
        "proxy": sorted(proxy),
        "unknown": sorted(unknown),
        "rule": "Single full response per connected group and label. Smooth maximum compatibility, outer class-wise calibration. Flag suspected unknown only, otherwise abstain. No positive naming.",
        "uncertainty": "Pointwise exact 95% intervals by source, conditional on fitted detector and independent test groups. No continuous or transfer guarantee.",
        "reasons": [],
    }
    reasons = report["reasons"]
    full = []
    discarded = Counter()
    for r in records:
        if not isinstance(r, dict):
            raise TypeError("expected JSON objects")
        if r.get("prefix_tokens"):
            discarded["prefix"] += 1
        elif not r.get("sample_id"):
            discarded["missing_sample_id"] += 1
        elif not isinstance(r.get("features"), dict):
            discarded["missing_features"] += 1
        else:
            full.append(
                {
                    k: r.get(k)
                    for k in (
                        "client",
                        "sample_id",
                        "conversation_id",
                        "family_id",
                        "timestamp",
                        "split",
                        "label_source",
                        "quarantined",
                        "label",
                        "features",
                    )
                }
            )
    rows, rejected = eligible(full, client)
    discarded.update(rejected)
    report["discarded"] = discarded
    known = sorted({r["label"] for r in rows} - proxy - unknown)
    report["known"] = known
    report["eligible_counts"] = dict(Counter(r["label"] for r in rows))
    if len(known) < 2:
        reasons.append(
            "need at least two eligible known labels besides proxy and unknown"
        )
    for label in sorted((proxy | unknown) - set(report["eligible_counts"])):
        reasons.append(f"no eligible rows for requested source {label}")
    try:
        parts, dropped, actual = partition(rows, seed, strategy)
    except ValueError as e:
        reasons.append(str(e))
        return report
    report["strategy"] = actual
    discarded.update(dropped)
    need = math.ceil(1 / alpha) - 1
    report["minimum_outer_groups_per_known"] = need
    report["counts"] = {}
    manifest = []
    for stage, items in parts.items():
        allowed = set(known) | (
            proxy if stage == "train" else unknown if stage == "test" else set()
        )
        representatives = {}
        for r in items:
            if r["label"] not in allowed:
                discarded["source_reserved_for_other_stage"] += 1
                continue
            key = (r["_group"], r["label"])
            order = digest([seed, r["sample_id"]])
            if key in representatives:
                discarded["same_group_and_label"] += 1
                if order >= representatives[key][0]:
                    continue
            representatives[key] = (order, r)
        parts[stage] = [representatives[k][1] for k in sorted(representatives)]
        manifest.extend(
            (stage, g, label, representatives[g, label][0])
            for g, label in sorted(representatives)
        )
        counts = Counter(r["label"] for r in parts[stage])
        # Keep the finite-sample resolution check separate from fit/test minima.
        minimum = {"train": 2, "validation": 2, "calibration": max(2, need), "test": 1}[
            stage
        ]
        report["counts"][stage] = {label: counts[label] for label in sorted(allowed)}
        for label in sorted(allowed):
            if counts[label] < minimum:
                reasons.append(
                    f"{stage} / {label}: {counts[label]} independent groups, need {minimum}"
                )
    report["split_sha256"] = digest(manifest)
    if reasons:
        return report
    train = parts["train"]
    originals = [r for r in train if r["label"] in known]
    features = Attribution("A", None, known, alpha, 32)
    features.fit_features(
        originals, np.array([known.index(r["label"]) for r in originals])
    )
    classifier = HistGradientBoostingClassifier(
        max_iter=80,
        max_leaf_nodes=12,
        l2_regularization=2,
        early_stopping=False,
        random_state=seed,
    )
    classifier.fit(
        features.transform(train),
        [known.index(r["label"]) if r["label"] in known else len(known) for r in train],
    )

    def score(items):
        logits = classifier.decision_function(features.transform(items))
        return logits[:, [-1]] - logits[:, :-1]

    def panel(stage):
        items = parts[stage]
        return score(items), [r["label"] for r in items], [r["_group"] for r in items]

    detector = NoveltyRank.fit(
        known, panel("validation"), panel("calibration"), "smooth"
    )
    report["minimum_p"] = detector.minimum_p
    test = parts["test"]
    long_enough = np.array(
        [float(r["features"].get("usable_tokens") or 0) >= 32 for r in test]
    )
    flags = detector.flag(score(test), alpha) & long_enough
    report["by_source"] = {}
    fpr = []
    recall = []
    for label in sorted(set(known) | unknown):
        mask = np.array([r["label"] == label for r in test])
        stat = rate(flags[mask])
        (fpr if label in known else recall).append(stat["rate"])
        report["by_source"][label] = {
            "metric": "false_unknown" if label in known else "unknown_recall",
            "flagged": stat,
            "short_or_missing_length": int((~long_enough[mask]).sum()),
            "abstained": int((~flags[mask]).sum()),
        }
    report.update(
        status="evaluated",
        mean_false_unknown=float(np.mean(fpr)),
        worst_false_unknown=max(fpr),
        mean_unknown_recall=float(np.mean(recall)),
        worst_unknown_recall=min(recall),
    )
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--client", required=True)
    parser.add_argument(
        "--proxy",
        action="append",
        required=True,
        help="fit-only auxiliary source, repeatable",
    )
    parser.add_argument(
        "--unknown",
        action="append",
        required=True,
        help="test-only novel source, repeatable",
    )
    parser.add_argument("--alpha", type=float, default=0.05)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--strategy", choices=["auto", "time", "group"], default="auto")
    parser.add_argument(
        "--output", type=Path, help="create a new aggregate JSON file, never overwrite"
    )
    args = parser.parse_args()
    try:
        with threadpool_limits(limits=1):
            result = evaluate(
                read_rows(args.input),
                args.client,
                args.proxy,
                args.unknown,
                args.alpha,
                args.seed,
                args.strategy,
            )
        data = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False)
        if args.output:
            with args.output.open("x", encoding="utf8") as stream:
                stream.write(data + "\n")
        print(data)
    except (ValueError, TypeError, KeyError, OSError, AttributeError) as exc:
        parser.error(str(exc))
    if result["status"] != "evaluated":
        raise SystemExit(2)


if __name__ == "__main__":
    main()
