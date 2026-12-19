"""Cross-fitted fusion of two independent text representations, with no model metadata."""

import math

from .reply_forest import fit_forest, predict_forest
from .reply_terms import fit_terms, term_logits

METHOD = "style_ensemble"
CALIBRATION = "grouped-text-fusion-v1"


def forest_logits(forest, features):
    votes = predict_forest(forest, features)
    if votes is None:
        return None
    # Half a vote of smoothing per class. Zero votes do not rule out a candidate.
    return [math.log(v + 0.5 / len(forest["trees"])) for v in votes]


def _redistribute(logits, reranker, trio):
    """Blend conditional log odds without moving mass into or out of the trio."""
    if not isinstance(reranker, dict) or not isinstance(trio, list):
        return logits
    indices = reranker.get("indices")
    blend = reranker.get("blend")
    if not (
        type(blend) in (int, float)
        and 0 < blend <= 1
        and isinstance(indices, list)
        and len(indices) == len(trio) == 3
        and all(type(i) is int and 0 <= i < len(logits) for i in indices)
        and len(set(indices)) == 3
        and all(type(v) in (int, float) and math.isfinite(v) for v in trio)
    ):
        return logits
    previous = [logits[i] for i in indices]
    mixed = [(1 - blend) * x + blend * y for x, y in zip(previous, trio, strict=True)]
    # Work relative to the peaks even for large common offsets in either head.
    old_peak, peak = max(previous), max(mixed)
    old_mass = math.fsum(math.exp(x - old_peak) for x in previous)
    mass = math.fsum(math.exp(x - peak) for x in mixed)
    shift = math.log(old_mass / mass)
    result = logits.copy()
    for i, value in zip(indices, mixed, strict=True):
        result[i] = (value - peak) + shift + old_peak
    return result if all(map(math.isfinite, result)) else logits


def _score_parts(ensemble, features):
    """Combined logits and their two weighted inputs, in candidate order."""
    raw = forest_logits(ensemble["forest"], features)
    if not raw:
        return None
    evidence = features.get("style_evidence") or {}
    terms = ensemble.get("terms")
    if terms and evidence.get("id") == terms["id"]:
        values = evidence.get("values")
        if (
            isinstance(values, list)
            and len(values) == len(raw)
            and all(type(v) in (float, int) and math.isfinite(v) for v in values)
        ):
            a, b = ensemble["weights"]
            structure = [a * x for x in raw]
            wording = [b * y for y in values]
            combined = [x + y for x, y in zip(structure, wording, strict=True)]
            reranker, trio = ensemble.get("reranker"), evidence.get("trio")
            if reranker and trio:
                original = combined
                combined = _redistribute(combined, reranker, trio)
                wording = _redistribute(wording, reranker, trio)
                if combined is not original and (pair := reranker.get("pair")):
                    from .reply_pair import apply_pair

                    return apply_pair(pair, features, combined, structure, wording)
            return combined, structure, wording
    structure = [v / ensemble["forest_temperature"] for v in raw]
    return structure, structure, None


def decisions(ensemble, features):
    parts = _score_parts(ensemble, features)
    return parts[0] if parts is not None else None


def _share(logits, index):
    if not all(map(math.isfinite, logits)):
        raise ValueError("non-finite candidate scores")
    peak = max(logits)
    weights = [math.exp(v - peak) for v in logits]
    return weights[index] / math.fsum(weights)


def explain_score(ensemble, features, index):
    """Split a candidate's share above uniform by averaging both evidence orders."""
    try:
        parts = _score_parts(ensemble, features)
        if parts is None:
            return None
        combined, structure, wording = parts
        n = len(combined)
        if type(index) is not int or not 0 <= index < n:
            return None
        baseline = 1 / n
        share = _share(combined, index)
        if wording is None:
            s_only, w_only = share, None
            s_delta, w_delta = share - baseline, None
        else:
            # Keep the deployed fusion weights fixed in both single-input cases.
            s_only = _share(structure, index)
            w_only = _share(wording, index)
            s_delta = ((s_only - baseline) + (share - w_only)) / 2
            w_delta = ((w_only - baseline) + (share - s_only)) / 2
        return {
            "classes": n,
            "baseline": baseline,
            "structure": s_delta,
            "wording": w_delta,
            "share": share,
            "structure_only": s_only,
            "wording_only": w_only,
        }
    except (
        AttributeError,
        KeyError,
        IndexError,
        TypeError,
        ValueError,
        ArithmeticError,
    ):
        return None


def _fit_weights(tree, words, targets):
    import numpy as np
    from scipy.optimize import minimize
    from scipy.special import log_softmax

    def objective(weights):
        logits = weights[0] * tree + weights[1] * words
        return -log_softmax(logits, axis=1)[
            np.arange(len(targets)), targets
        ].mean() + 0.002 * np.dot(weights, weights)

    result = minimize(
        objective, [1.0, 1.0], bounds=[(0.0, 12.0), (0.0, 12.0)], method="L-BFGS-B"
    )
    if not result.success or not np.isfinite(result.x).all():
        raise ValueError("could not calibrate fusion")
    return result.x.tolist()


def fit_ensemble(document):
    """Groups bind all renderings of the same question, even across CLI versions."""
    import numpy as np

    from .ml.features import VERSION
    from .ml.model import fit_temperature
    from .reply_style import (
        FORMAT,
        _development_folds,
        _digest,
        _fit_domains,
        source_digest,
    )

    rows, labels, folds = _development_folds(document)
    if any(s.get("label_source") != "requested_configuration" for s in rows):
        raise ValueError("use independent controlled labels only")
    trees, words, targets = [], [], []
    for i, test in enumerate(folds):
        fresh = [r for r in test if "control_terms" in r["features"]]
        if not fresh:
            continue
        training = [r for j, block in enumerate(folds) if j != i for r in block]
        forest = fit_forest(training, labels)
        terms = fit_terms(training, labels)
        for row in fresh:
            f = row["features"]
            a = forest_logits(forest, f)
            b = term_logits(terms, f["control_terms"])
            if a is None or b is None:
                continue
            trees.append(a)
            words.append(b)
            targets.append(labels.index(row["configured_model"]))
    if set(targets) != set(range(len(labels))):
        raise ValueError("not enough grouped calibration observations")
    trees, words, targets = map(np.asarray, (trees, words, targets))
    weights = _fit_weights(trees, words, targets)
    forest_temperature = fit_temperature(trees, targets)
    combined = weights[0] * trees + weights[1] * words
    report = {
        "measure": "development, grouped holdout scores; fusion weights fitted here",
        "rows": len(targets),
        "folds": len(folds),
        "weights": weights,
        "correct": {
            name: int((np.argmax(logits, axis=1) == targets).sum())
            for name, logits in (
                ("forest", trees),
                ("terms", words),
                ("combined", combined),
            )
        },
    }
    # Numerical coefficients are sufficient for deployment. Control term counts
    # are not needed in the distributed reference library.
    public = []
    for r in document["samples"]:
        f = dict(r["features"])
        if (counts := f.pop("control_terms", None)) is not None:
            f["control_digest"] = _digest(counts)
        public.append(r | {"features": f})
    doc = document | {"samples": public}
    forest = fit_forest(rows, labels)
    terms = fit_terms(rows, labels)
    domains = _fit_domains(rows, labels, ["canberra_10"])["canberra_10"]
    model = {
        "format": FORMAT,
        "extractor": VERSION,
        "labels": labels,
        "method": METHOD,
        "domains": domains,
        "source_kind": doc["source_kind"],
        "source_version": doc["version"],
        "source_label": doc["source_label"],
        "source_sha256": source_digest(doc),
        "calibration": {
            "method": CALIBRATION,
            "folds": len(folds),
            "oof_rows": len(targets),
        },
        "ensemble": {
            "forest": forest,
            "terms": terms,
            "weights": weights,
            "forest_temperature": forest_temperature,
        },
    }
    model["artifact_sha256"] = _digest(model)
    return doc | {"style_model": model}, report
