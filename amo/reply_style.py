"""Fit grouped development-only style rankings and apply a frozen JSON model locally."""

import argparse
import hashlib
import json
import math
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median

from .ml.features import STRUCTURE, VERSION
from .reply_ensemble import CALIBRATION as ENSEMBLE_CALIBRATION
from .reply_ensemble import METHOD as ENSEMBLE
from .reply_ensemble import decisions
from .reply_terms import valid_reranker

FORMAT = "amo-codex-reply-style-v1"
METHODS = ("canberra_10", "shrunken_centroid", "logistic_l2", "linear_svm")
KINDS = ("canberra_similarity", "centroid_discriminant", "logit", "svm_margin")
EXCLUDED = {"question_coverage", "json_valid"}
CLIP = 8.0
CALIBRATION = "grouped-oof-temperature-v1"


def _digest(value):
    raw = json.dumps(
        value,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
        allow_nan=False,
    ).encode()
    return hashlib.sha256(raw).hexdigest()


def source_digest(document):
    """Bind actual features, prompts, fold identities, and requested labels irrespective of row order."""
    return _digest(sorted(_digest(s) for s in document["samples"]))


def artifact_compatible(artifact, document):
    """Runtime compatibility. The caller must also verify content integrity."""
    if not isinstance(artifact, dict) or artifact.get("format") != FORMAT:
        return False
    try:
        ensemble = artifact.get("ensemble")
        if isinstance(ensemble, dict) and "reranker" in ensemble:
            reranker = ensemble["reranker"]
            if not valid_reranker(reranker, artifact["labels"]):
                return False
            if ensemble["terms"]["reranker_sha256"] != _digest(reranker):
                return False
        return (
            artifact["extractor"] == VERSION
            and artifact["method"] in (*METHODS, ENSEMBLE)
            and artifact["source_version"] == document["version"]
            and artifact["source_kind"] == document["source_kind"] == "codex_controlled"
            and artifact["source_label"] == document["source_label"]
            and artifact["labels"]
            == sorted({s["configured_model"] for s in document["samples"]})
        )
    except (ValueError, KeyError, TypeError, OverflowError):
        return False


def artifact_matches(artifact, document):
    try:
        return (
            artifact_compatible(artifact, document)
            and artifact["source_sha256"] == source_digest(document)
            and artifact["artifact_sha256"]
            == _digest({k: v for k, v in artifact.items() if k != "artifact_sha256"})
        )
    except (ValueError, KeyError, TypeError, OverflowError):
        return False


def _geometry(features):
    if (
        not isinstance(features, dict)
        or features.get("version") != VERSION
        or type(features.get("usable_tokens")) is not int
        or features["usable_tokens"] < 32
    ):
        return None
    behavior = features.get("behavior")
    if not isinstance(behavior, dict):
        return None
    values = [behavior.get(k) for k in STRUCTURE]
    if all(
        type(v) in (int, float) and math.isfinite(v) and 0 <= v <= 1e7 for v in values
    ) and any(values):
        return values
    return None


def _canberra(a, b):
    return math.fsum(
        abs(x - y) / (x + y) if x + y else 0.0 for x, y in zip(a, b, strict=True)
    ) / len(a)


def _eligible_panels(rows, labels):
    panels = defaultdict(lambda: defaultdict(dict))
    for row in rows:
        f = row["features"]
        if not _geometry(f) or f.get("language") not in ("en", "zh", "mixed"):
            continue
        label = row["configured_model"]
        if label not in labels:
            continue
        key = (f["language"], row["prompt_id"])
        # One independent cell per prompt/model. Deduplicate identical extractions.
        panels[key][label][_digest(f["behavior"])] = row
    domains = defaultdict(list)
    for (lang, _), cells in panels.items():
        if set(cells) == set(labels):
            domains[lang].append(cells)
    return domains


def _fit_domains(rows, labels, methods):
    import numpy as np
    from sklearn.linear_model import LogisticRegression
    from sklearn.preprocessing import StandardScaler
    from sklearn.svm import LinearSVC

    from .ml.model import vector

    output = {m: {} for m in methods}
    for lang, panels in _eligible_panels(rows, labels).items():
        samples, weights, y, geometry = [], [], [], []
        for panel in panels:
            for i, label in enumerate(labels):
                for r in panel[label].values():
                    f = r["features"]
                    y.append(i)
                    weights.append(1 / len(panel[label]))
                    style = vector({"features": f}, "A", None)
                    for k in EXCLUDED:
                        style.pop(k, None)
                    samples.append(style)
                    geometry.append(
                        [
                            i,
                            r["prompt_id"],
                            r.get("draft_task") or f.get("task"),
                            _geometry(f),
                        ]
                    )
        columns = sorted(set().union(*(s.keys() for s in samples)))
        raw = np.asarray([[s.get(k, 0) for k in columns] for s in samples], dtype=float)
        scale = StandardScaler().fit(raw, sample_weight=weights)
        keep = scale.var_ > 1e-12
        if not keep.any():
            keep[0] = True
        x = np.clip(scale.transform(raw)[:, keep], -CLIP, CLIP)
        base = {
            "geometry": geometry,
            "columns": [k for k, valid in zip(columns, keep, strict=True) if valid],
            "mean": scale.mean_[keep].tolist(),
            "scale": scale.scale_[keep].tolist(),
        }
        for method in methods:
            if method == "canberra_10":
                output[method][lang] = {"geometry": geometry}
                continue
            if method == "shrunken_centroid":
                centers = []
                for i in range(len(labels)):
                    indices = np.asarray(y) == i
                    w = np.asarray(weights)[indices]
                    # A single pooled pseudo-observation shrinks a small class toward the training mean.
                    centers.append(
                        (
                            np.average(x[indices], axis=0, weights=w)
                            * w.sum()
                            / (1 + w.sum())
                        ).tolist()
                    )
                output[method][lang] = dict(base, centers=centers)
                continue
            classifier = (
                LogisticRegression(C=0.2, max_iter=1000, random_state=42)
                if method == "logistic_l2"
                else LinearSVC(C=0.1, max_iter=5000, random_state=42, dual="auto")
            )
            classifier.fit(x, y, sample_weight=weights)
            output[method][lang] = dict(
                base,
                coef=classifier.coef_.tolist(),
                intercept=classifier.intercept_.tolist(),
            )
    return output


def _rank(method, domain, labels, features, *, include_decisions=False, ensemble=None):
    point = _geometry(features)
    if point is None or not domain:
        return None
    geometry = domain["geometry"]
    scope = "same_language"
    if method == "canberra_10":
        by_prompt = defaultdict(set)
        for model, prompt, task, _ in geometry:
            if task == features.get("task"):
                by_prompt[prompt].add(model)
        full = {p for p, models in by_prompt.items() if len(models) == len(labels)}
        if full:
            geometry = [
                row
                for row in geometry
                if row[1] in full and row[2] == features.get("task")
            ]
            scope = "same_task"
    cells = defaultdict(list)
    counts = Counter()
    for model, prompt, _, geo in geometry:
        if not any(a and b for a, b in zip(point, geo, strict=True)):
            return None
        cells[model, prompt].append(_canberra(point, geo))
        counts[labels[model]] += 1
    nearest = [
        1 - min(median(v) for (j, _), v in cells.items() if i == j)
        for i in range(len(labels))
    ]
    if method == "canberra_10":
        values = nearest
    elif method == ENSEMBLE:
        values = decisions(ensemble, features)
        if (
            not values
            or len(values) != len(labels)
            or not all(map(math.isfinite, values))
        ):
            return None
        if max(values) == min(values):
            return None
    else:
        x = []
        for k, mean, scale in zip(
            domain["columns"], domain["mean"], domain["scale"], strict=True
        ):
            # Absent shape patterns and optional Python AST nodes are genuine zeros.
            # A missing dense coordinate can indicate a legacy structure-only sample.
            missing = 0 if k.startswith(("shape_", "python_")) else None
            value = features["behavior"].get(k, missing)
            if type(value) not in (int, float) or not math.isfinite(value):
                return None
            x.append(max(-CLIP, min(CLIP, (value - mean) / scale)))
        if method == "shrunken_centroid":
            values = [
                -math.fsum((v - c) ** 2 for v, c in zip(x, center, strict=True))
                / len(x)
                for center in domain["centers"]
            ]
        else:
            values = [
                b + math.fsum(v * c for v, c in zip(x, coefs, strict=True))
                for b, coefs in zip(domain["intercept"], domain["coef"], strict=True)
            ]
    ranked = sorted(range(len(labels)), key=lambda i: -values[i])
    top, second = values[ranked[0]], values[ranked[1]]
    winners = [
        i for i in ranked if math.isclose(values[i], top, abs_tol=1e-12, rel_tol=0)
    ]
    geometry_score = max(nearest[i] for i in winners)
    result = {
        "status": "historical_match",
        "labels": sorted(labels[i] for i in winners),
        "label": labels[winners[0]] if len(winners) == 1 else None,
        "score": geometry_score,
        "distance": 1 - geometry_score,
        "score_kind": "nearest_structure_similarity",
        "method": method,
        "decision_kind": "ensemble_logit"
        if method == ENSEMBLE
        else KINDS[METHODS.index(method)],
        "decision_value": top,
        "decision_gap": 0.0 if len(winners) > 1 else top - second,
        "runner_up_labels": sorted(
            labels[i]
            for i in ranked
            if math.isclose(values[i], second, abs_tol=1e-12, rel_tol=0)
        ),
        "dimensions": len(STRUCTURE),
        "rank_dimensions": len(ensemble["forest"]["columns"])
        if method == ENSEMBLE
        else len(domain.get("columns", STRUCTURE)),
        "config_count": len(labels),
        "available_config_count": len(labels),
        "match_scope": scope,
        "sample_count": sum(counts.values()),
        "samples_by_config": dict(sorted(counts.items())),
        "prompt_count": len({p for _, p in cells}),
        "comparison_count": len(cells),
    }
    if include_decisions:
        result["candidate_decisions"] = values
    return result


def predict_reference(artifact, features):
    """Pure-Python numerical scoring; coefficients and nearest-reference geometry are frozen."""
    if (
        not isinstance(features, dict)
        or not isinstance(artifact, dict)
        or artifact.get("format") != FORMAT
    ):
        return None
    try:
        calibration = artifact.get("calibration")
        temperature = (
            calibration.get("temperature")
            if isinstance(calibration, dict)
            and calibration.get("method") == CALIBRATION
            and artifact["method"] == "logistic_l2"
            else None
        )
        if artifact["method"] == ENSEMBLE:
            if (
                not isinstance(calibration, dict)
                or calibration.get("method") != ENSEMBLE_CALIBRATION
            ):
                return None
            # The fusion itself includes nonnegative scales learned on held-out folds.
            temperature = 1.0
        calibrated = (
            type(temperature) in (int, float)
            and math.isfinite(temperature)
            and temperature > 0
        )
        result = _rank(
            artifact["method"],
            artifact["domains"].get(features.get("language")),
            artifact["labels"],
            features,
            include_decisions=calibrated,
            ensemble=artifact.get("ensemble"),
        )
        if result:
            if calibrated:
                decisions = result.pop("candidate_decisions")
                top = max(decisions)
                weights = [math.exp((v - top) / temperature) for v in decisions]
                total = math.fsum(weights)
                result["candidate_shares"] = {
                    label: w / total
                    for label, w in zip(artifact["labels"], weights, strict=True)
                }
            result.update(
                pool="controlled_reference",
                source_label=artifact["source_label"],
                version=artifact["source_version"],
            )
        return result
    except (
        AttributeError,
        KeyError,
        ValueError,
        TypeError,
        IndexError,
        OverflowError,
        ZeroDivisionError,
    ):
        return None


def _groups(rows):
    # Join any shared family, prompt, invocation or coordinated fold block transitively.
    parents = list(range(len(rows)))
    seen = {}

    def root(i):
        while parents[i] != i:
            parents[i] = parents[parents[i]]
            i = parents[i]
        return i

    for i, row in enumerate(rows):
        for field in ("prompt_id", "family_id", "fold_group", "batch_id"):
            value = row.get(field)
            if not isinstance(value, str) or not value:
                raise ValueError(f"missing development group: {field}")
            parents[root(i)] = root(seen.setdefault((field, value), i))
    grouped = defaultdict(list)
    for i, row in enumerate(rows):
        grouped[root(i)].append(row)
    return list(grouped.values())


def _development_folds(document):
    if (
        document.get("format") != "amo-reply-controls-v1"
        or document.get("source_kind") != "codex_controlled"
        or document.get("split") != "dev"
        or document.get("complete") is not True
    ):
        raise ValueError("fit requires a complete controlled development panel")
    rows = sorted(document["samples"], key=_digest)
    labels = sorted({s["configured_model"] for s in rows})
    if len(labels) < 3:
        raise ValueError(
            "the development ranking requires at least three requested labels"
        )
    folds = _groups(rows)
    if len(folds) < 3:
        raise ValueError("too few independent prompt/family/batch blocks")
    return rows, labels, folds


def calibrate_reference(document, artifact):
    """Attach one temperature from held-out development decisions to an unchanged ranking."""
    import numpy as np

    from .ml.model import fit_temperature

    rows, labels, folds = _development_folds(document)
    method = "logistic_l2"
    if not artifact_matches(artifact, document) or artifact.get("method") != method:
        raise ValueError("calibration requires the bound frozen logistic ranking")
    if "calibration" in artifact:
        raise ValueError("this ranking already has a calibration")
    decisions, y = [], []
    for i, test in enumerate(folds):
        train = [s for j, g in enumerate(folds) if i != j for s in g]
        domains = _fit_domains(train, labels, [method])[method]
        for row in test:
            features = row["features"]
            vote = _rank(
                method,
                domains.get(features.get("language")),
                labels,
                features,
                include_decisions=True,
            )
            if vote:
                decisions.append(vote["candidate_decisions"])
                y.append(labels.index(row["configured_model"]))
    if set(y) != set(range(len(labels))):
        raise ValueError("every candidate needs held-out decisions for calibration")
    upgraded = {k: v for k, v in artifact.items() if k != "artifact_sha256"}
    upgraded["calibration"] = {
        "method": CALIBRATION,
        "temperature": fit_temperature(np.asarray(decisions), np.asarray(y)),
        "folds": len(folds),
        "oof_rows": len(y),
        "development_rows": len(rows),
        "parent_sha256": artifact["artifact_sha256"],
    }
    upgraded["artifact_sha256"] = _digest(upgraded)
    return upgraded


def _freeze_ranking(document, rows, labels, method):
    domains = _fit_domains(rows, labels, [method])[method]
    if not domains:
        raise ValueError(
            "no same-language controls shared by all requested configurations"
        )
    artifact = {
        "format": FORMAT,
        "extractor": VERSION,
        "method": method,
        "labels": labels,
        "source_version": document["version"],
        "source_kind": document["source_kind"],
        "source_label": document["source_label"],
        "source_sha256": source_digest(document),
        "domains": domains,
    }
    artifact["artifact_sha256"] = _digest(artifact)
    return artifact


def fit_calibrated_reference(document):
    """Refit the established logistic method on a new candidate panel and calibrate its shares."""
    rows, labels, _ = _development_folds(document)
    return calibrate_reference(
        document, _freeze_ranking(document, rows, labels, "logistic_l2")
    )


def fit_reference(document):
    rows, labels, folds = _development_folds(document)
    metrics = {
        m: {"correct": 0, "answered": 0, "by_label": Counter(), "folds": []}
        for m in METHODS
    }
    totals = Counter(s["configured_model"] for s in rows)
    for i, test in enumerate(folds):
        train = [r for j, g in enumerate(folds) if j != i for r in g]
        domains = _fit_domains(train, labels, METHODS)
        for method in METHODS:
            outcome = metrics[method]
            hit = 0
            answered = 0
            for s in test:
                f = s["features"] | {
                    "task": s.get("draft_task") or s["features"].get("task")
                }
                vote = _rank(method, domains[method].get(f.get("language")), labels, f)
                if vote and vote["label"]:
                    answered += 1
                    if vote["label"] == s["configured_model"]:
                        hit += 1
                        outcome["by_label"][s["configured_model"]] += 1
            outcome["answered"] += answered
            outcome["correct"] += hit
            outcome["folds"].append(
                {
                    "fold_groups": sorted({s["fold_group"] for s in test}),
                    "n": len(test),
                    "answered": answered,
                    "correct": hit,
                }
            )
    for m in METHODS:
        stats = metrics[m]
        stats["balanced_accuracy"] = sum(
            stats["by_label"][label] / n for label, n in totals.items()
        ) / len(labels)
        stats["coverage"] = stats["answered"] / len(rows)
    best = max(
        METHODS, key=lambda m: (metrics[m]["balanced_accuracy"], metrics[m]["coverage"])
    )
    artifact = _freeze_ranking(document, rows, labels, best)
    report = {
        "rows": len(rows),
        "labels": dict(totals),
        "folds": len(folds),
        "methods": metrics,
        "chosen": best,
        "selection": "macro recall over all held-out rows, then coverage, then fixed candidate order",
        "excluded_prompt_features": sorted(EXCLUDED),
        "artifact_sha256": artifact["artifact_sha256"],
        "source_sha256": artifact["source_sha256"],
    }
    return artifact, report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    fit = commands.add_parser(
        "fit", help="fit the ranking and write its development report"
    )
    fit.add_argument("input", type=Path)
    fit.add_argument("artifact", type=Path)
    fit.add_argument("report", type=Path)
    calibrate = commands.add_parser(
        "calibrate", help="add development-only candidate shares"
    )
    calibrate.add_argument("input", type=Path)
    calibrate.add_argument("frozen", type=Path)
    calibrate.add_argument("output", type=Path)
    refit = commands.add_parser(
        "fit-calibrated",
        help="fit a fixed logistic ranking to a new panel and calibrate it",
    )
    refit.add_argument("input", type=Path)
    refit.add_argument("output", type=Path)
    args = parser.parse_args()
    document = json.loads(args.input.read_text(encoding="utf-8-sig"))
    if args.action != "fit":
        if args.action == "calibrate":
            frozen = json.loads(args.frozen.read_text(encoding="utf-8-sig"))
            upgraded = calibrate_reference(document, frozen)
        else:
            upgraded = fit_calibrated_reference(document)
        serialized = json.dumps(
            upgraded, ensure_ascii=False, allow_nan=False, sort_keys=True
        )
        with args.output.open("x", encoding="utf8") as stream:
            stream.write(serialized + "\n")
        print(
            json.dumps(
                upgraded["calibration"]
                | {"artifact_sha256": upgraded["artifact_sha256"]}
            )
        )
        return
    artifact, report = fit_reference(document)
    for path, data in ((args.artifact, artifact), (args.report, report)):
        path.write_text(
            json.dumps(data, ensure_ascii=False, allow_nan=False, sort_keys=True)
            + "\n",
            encoding="utf8",
        )
    print(
        json.dumps(
            {
                k: report[k]
                for k in ("chosen", "rows", "folds", "source_sha256", "artifact_sha256")
            }
        )
    )


if __name__ == "__main__":
    main()
