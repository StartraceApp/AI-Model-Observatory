"""Text statistics for the controlled comparison. Never store user vocabulary."""

import hashlib
import itertools
import math
import re
from collections import Counter

from .ml.features import WORDS, sanitize
from .model_inventory import UNIFORM_RANKING

_TRIO = {"gpt-6.3-astra", "gpt-6.2-sol", "gpt-6.2-astra"}


def valid_reranker(reranker, labels):
    """The three columns follow indices in the supplied order, never label order."""
    if not isinstance(reranker, dict):
        return False
    indices = reranker.get("indices")
    blend = reranker.get("blend")
    terms = reranker.get("terms")
    if "pair" in reranker:
        from .reply_pair import LABELS

        pair = reranker["pair"]
        if (
            not isinstance(pair, dict)
            or not all(name in labels for name in LABELS)
            or pair.get("indices") != [labels.index(name) for name in LABELS]
            or not all(type(i) is int for i in pair["indices"])
        ):
            return False
    return (
        isinstance(indices, list)
        and len(indices) == 3
        and all(type(i) is int and 0 <= i < len(labels) for i in indices)
        and {labels[i] for i in indices} == _TRIO
        and type(blend) in (int, float)
        and 0 <= blend <= 1
        and isinstance(terms, dict)
        and isinstance(terms.get("weights"), dict)
        and isinstance(terms.get("bias"), list)
        and len(terms["bias"]) == 3
    )


def bind_reranker(artifact, reranker):
    """Bind a calibrated three-way vocabulary to a copy of a frozen ensemble.

    The archive key covers both vocabularies, column order and blend. A recorded
    primary score must never silently acquire a different secondary classifier.
    """
    from .reply_style import _digest

    if not valid_reranker(reranker, artifact["labels"]):
        raise ValueError("invalid three-way reranker")
    ensemble = artifact["ensemble"]
    trio = {k: v for k, v in reranker["terms"].items() if k != "id"}
    trio["id"] = _digest(trio)
    reranker = reranker | {"terms": trio}
    primary = {k: v for k, v in ensemble["terms"].items() if k != "id"}
    primary["reranker_sha256"] = _digest(reranker)
    primary["id"] = _digest(primary)
    result = {k: v for k, v in artifact.items() if k != "artifact_sha256"}
    result["ensemble"] = ensemble | {"terms": primary, "reranker": reranker}
    result["artifact_sha256"] = _digest(result)
    return result


def term_counts(text):
    """Only synthetic control jobs may persist counts. Live inference uses memory."""
    clean = re.sub(r"\s+", " ", sanitize(text[:16000]).lower())
    words = WORDS.findall(clean)
    features = Counter("w:" + w for w in words)
    features.update("b:" + x + " " + y for x, y in itertools.pairwise(words))
    for n in (3, 4, 5):
        features.update("c:" + clean[i : i + n] for i in range(len(clean) - n + 1))
    return {
        hashlib.blake2b(k.encode("utf8"), digest_size=8).hexdigest(): v
        for k, v in features.items()
    }


def fit_terms(rows, labels):
    """Learn only from dedicated, synthetic Codex controls, never from live replies."""
    import numpy as np
    from sklearn.feature_extraction import DictVectorizer
    from sklearn.feature_extraction.text import TfidfTransformer
    from sklearn.linear_model import LogisticRegression

    from .reply_style import _digest

    data = [r for r in rows if r["features"].get("control_terms")]
    if len(labels) < 3 or {r["configured_model"] for r in data} != set(labels):
        raise ValueError("incomplete vocabulary training data")
    vec = DictVectorizer()
    raw = vec.fit_transform([r["features"]["control_terms"] for r in data])
    keep = np.flatnonzero(raw.getnnz(axis=0) >= 2)
    tfidf = TfidfTransformer(sublinear_tf=True)
    x = tfidf.fit_transform(raw[:, keep])
    model = LogisticRegression(C=6, max_iter=500, random_state=42)
    model.fit(x, [labels.index(r["configured_model"]) for r in data])
    names = vec.get_feature_names_out()
    weights = {
        str(names[j]): [float(tfidf.idf_[i]), *model.coef_[:, i].tolist()]
        for i, j in enumerate(keep)
    }
    result = {"bias": model.intercept_.tolist(), "weights": weights}
    result["id"] = _digest(result)
    return result


def term_logits(model, counts):
    """Evaluate a fitted sublinear TF-IDF linear model without loading sklearn."""
    weights = model["weights"]
    scores = [0.0] * len(model["bias"])
    squares = 0.0
    for key, count in counts.items():
        row = weights.get(key)
        if row is None:
            continue
        if len(row) != len(scores) + 1:
            raise ValueError("invalid coefficient width")
        value = (1.0 + math.log(count)) * row[0]
        squares += value * value
        for i, coefficient in enumerate(row[1:]):
            scores[i] += coefficient * value
    if not squares:
        return None
    length = math.sqrt(squares)
    return [b + s / length for b, s in zip(model["bias"], scores, strict=True)]


def catalog_logits(catalog, counts, features):
    """Combine lexical and structural evidence in the frozen label order."""
    words = term_logits(catalog["terms"], counts)
    shape = catalog.get("shape")
    if not words or shape is None:
        return words
    structure = catalog_structure(catalog, features)
    return [
        word + bias + effect
        for word, bias, effect in zip(words, shape["bias"], structure, strict=True)
    ]


def catalog_structure(catalog, features):
    """The same centered structure terms in live scoring and score explanations."""
    shape = catalog["shape"]
    if shape["version"] != 1 or shape["labels"] != catalog["labels"]:
        raise ValueError("incompatible catalog structure")
    if not all(math.isfinite(v) for v in shape["center"]) or not all(
        math.isfinite(v) and v > 0 for v in shape["scale"]
    ):
        raise ValueError("invalid catalog normalization")
    behavior = features["behavior"]
    raw = [float(behavior.get(key, 0)) for key in shape["columns"]]
    raw.extend(
        (math.log1p(features["usable_tokens"]), float(features["language"] == "en"))
    )
    if not all(math.isfinite(v) and v >= 0 for v in raw):
        raise ValueError("invalid text features")
    normalized = [
        max(-3.0, min(3.0, (math.sqrt(value) - center) / scale))
        for value, center, scale in zip(
            raw, shape["center"], shape["scale"], strict=True
        )
    ]
    return [
        math.fsum(v * w for v, w in zip(normalized, weights, strict=True))
        for weights in shape["weights"]
    ]


def auxiliary_weight(catalog):
    """The secondary model must describe the same complete ordered catalog."""
    aux = catalog.get("auxiliary")
    if not isinstance(aux, dict) or type(aux.get("version")) is not int:
        return None
    if aux["version"] != 1 or aux.get("labels") != catalog.get("labels"):
        return None
    weight = aux.get("weight")
    if type(weight) in (int, float) and 0 <= weight <= 1:
        return weight
    return None


def auxiliary_logits(catalog, counts, features):
    """Keep the primary and alert scores usable if the optional model is damaged."""
    if auxiliary_weight(catalog) is None:
        return None
    aux = catalog["auxiliary"]
    try:
        scores = catalog_logits(aux, counts, features)
        if not scores or len(scores) != len(catalog["labels"]):
            return None
        if "boosted" in aux:
            from .reply_pair import boosted_scores

            extra = boosted_scores(aux["boosted"], features, counts)
            scores = [a + b for a, b in zip(scores, extra, strict=True)]
        if all(type(v) in (float, int) and math.isfinite(v) for v in scores):
            return scores
    except (
        TypeError,
        KeyError,
        AttributeError,
        ValueError,
        ArithmeticError,
        IndexError,
    ):
        pass
    return None


def attach_term_scores(features, text, artifact):
    """Keep model scores, never vocabulary, identifiers of terms, or the original text."""
    ensemble = (artifact or {}).get("ensemble", {})
    terms = ensemble.get("terms")
    if not terms or features.get("usable_tokens", 0) < 32:
        return
    counts = term_counts(text)
    # Store independent full-catalog and specialist scores, never input terms.
    catalog = ensemble.get("catalog")
    if isinstance(catalog, dict):
        try:
            extra = catalog_logits(catalog, counts, features)
            if (
                extra
                and len(extra) == len(catalog["labels"])
                and all(math.isfinite(v) for v in extra)
            ):
                features["catalog_evidence"] = {
                    "id": catalog["id"],
                    "values": extra,
                    "ranking": UNIFORM_RANKING,
                }
                auxiliary = auxiliary_logits(catalog, counts, features)
                if auxiliary is not None:
                    features["catalog_evidence"]["auxiliary"] = auxiliary
        except (
            TypeError,
            KeyError,
            IndexError,
            AttributeError,
            ArithmeticError,
            ValueError,
        ):
            pass
    # Independent historical warning detector, never a full-catalog input.
    values = term_logits(terms, counts)
    if values and all(math.isfinite(x) for x in values):
        features["style_evidence"] = {"id": terms["id"], "values": values}
        reranker = ensemble.get("reranker")
        if reranker and valid_reranker(reranker, artifact["labels"]):
            trio = term_logits(reranker["terms"], counts)
            if trio and all(math.isfinite(x) for x in trio):
                features["style_evidence"]["trio"] = trio
                if pair := reranker.get("pair"):
                    from .reply_pair import lexical_margin

                    try:
                        margin = lexical_margin(pair, counts)
                        if math.isfinite(margin):
                            features["style_evidence"]["pair"] = margin
                    except (
                        ValueError,
                        TypeError,
                        KeyError,
                        IndexError,
                        AttributeError,
                        ArithmeticError,
                    ):
                        pass
