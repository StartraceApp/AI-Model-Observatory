"""Explain the exact normalized catalog score, without a new model or any text.

Each group is removed in logit space with the remaining weights unchanged.
The average change over all orders (group Shapley value) adds to the same
share displayed in chat. There are at most five groups, i.e. 32 subsets.
"""

from __future__ import annotations

import json
import math
from functools import lru_cache
from pathlib import Path

from .model_inventory import (
    UNIFORM_RANKING,
    catalog_mix,
    primary_offset,
    without_primary_offset,
)
from .reply_ensemble import _share
from .reply_terms import catalog_structure


def _split_primary(catalog, features, primary):
    # The original response was discarded. Structure and both intercepts
    # remain exactly computable; what remains is the TF-IDF contribution.
    bias = primary_offset(catalog)
    if bias is None:
        return {"primary": primary}
    groups = {"prior": bias}
    if catalog.get("shape") is not None:
        groups["structure"] = catalog_structure(catalog, features)
    groups["wording"] = [
        value - math.fsum(factors)
        for value, *factors in zip(primary, *groups.values(), strict=True)
    ]
    return groups


def _effects(groups, index, share):
    size = len(groups)
    order = list(groups)
    subsets = {0: 1 / len(next(iter(groups.values())))}
    for bit, channel in enumerate(order):
        # Enumerate subsets with this bit as their highest set bit.
        for mask in range(1 << bit):
            included = [groups[k] for i, k in enumerate(order) if mask & (1 << i)]
            logits = [
                math.fsum(row) for row in zip(*included, groups[channel], strict=True)
            ]
            subsets[mask | (1 << bit)] = _share(logits, index)
    if not math.isclose(subsets[(1 << size) - 1], share, rel_tol=0, abs_tol=1e-12):
        raise ValueError("inconsistent score components")
    parts = []
    for i, key in enumerate(order):
        bit = 1 << i
        change = math.fsum(
            (subsets[mask | bit] - before)
            / (size * math.comb(size - 1, mask.bit_count()))
            for mask, before in subsets.items()
            if not mask & bit
        )
        parts.append({"key": key, "delta": change, "alone": subsets[bit]})
    return parts


def _score(catalog, evidence, features, shares, model):
    if evidence.get("ranking") != UNIFORM_RANKING:
        return None
    mix = catalog_mix(catalog, evidence)
    if mix is None:
        return None
    combined, aux_weight, reader_weight = mix
    labels = catalog["labels"]
    if len(labels) < 2 or set(shares) != set(labels) or model not in shares:
        return None
    # Check the entire displayed distribution, including past catalog versions.
    if not all(
        type(shares[k]) in (float, int)
        and 0 <= shares[k] <= 1
        and math.isclose(shares[k], _share(combined, j), rel_tol=0, abs_tol=1e-12)
        for j, k in enumerate(labels)
    ):
        return None
    index = labels.index(model)
    target = shares[model]
    primary = evidence["values"]
    factor = (1 - aux_weight) * (1 - reader_weight)
    groups = {
        k: [factor * x for x in values]
        for k, values in _split_primary(catalog, features, primary).items()
    }
    result = {
        "classes": len(labels),
        "rank": 1 + sum(v > target for v in shares.values()),
        "baseline": 1 / len(labels),
        "share": target,
        "primary_share": _share(primary, index),
    }
    if aux_weight:
        extra = evidence["auxiliary"]
        # The tree and lexical scores were stored together; neither can
        # truthfully be attributed to just one word or punctuation mark.
        groups["auxiliary"] = [(1 - reader_weight) * aux_weight * x for x in extra]
        result.update(auxiliary_share=_share(extra, index), auxiliary_weight=aux_weight)
    if reader_weight:
        groups["reader"] = [reader_weight * x for x in evidence["reader"]["values"]]
    result["parts"] = _effects(groups, index, target)
    # A leave-one-out calculation differs from the mean effect over all orders.
    if "prior" in groups and (trial := without_primary_offset(catalog, evidence)):
        result["without_bias"] = {
            "share": trial[model],
            "rank": 1 + sum(v > trial[model] for v in trial.values()),
        }
    return result, combined, factor


@lru_cache(maxsize=1)
def _ranges():
    filename = Path(__file__).with_name("catalog_traits.json")
    return json.loads(filename.read_bytes())


def _comparisons(catalog, features, model, combined, factor):
    """Vary one primary structure coordinate; leave both text channels frozen."""
    from .reply_explanation import TRAITS

    try:
        profiles = _ranges()
        if profiles["catalog"] != catalog["id"] or profiles["version"] != 1:
            return 0, []
        data = profiles["profiles"][model][features["language"]]
        n = data["samples"]
        if type(n) is not int or n < 4:
            return 0, []
        observed = features["behavior"]
        idx = catalog["labels"].index(model)
        before = catalog_structure(catalog, features)
        rows = []
        for key in TRAITS:
            if key not in data["traits"] or key not in catalog["shape"]["columns"]:
                continue
            value = observed.get(key)
            low, median, high = data["traits"][key]
            if (
                not all(
                    type(x) in (int, float) and 0 <= x <= 1e7
                    for x in (value, low, median, high)
                )
                or not low <= median <= high
                or low == value == high
            ):
                continue
            trial = features | {"behavior": observed | {key: median}}
            after = catalog_structure(catalog, trial)
            logits = [
                v + factor * (b - a)
                for v, a, b in zip(combined, before, after, strict=True)
            ]
            rows.append(
                {
                    "key": key,
                    "value": value,
                    "low": low,
                    "median": median,
                    "high": high,
                    "similar": (
                        low <= value <= high
                        or math.isclose(low, value, rel_tol=1e-10, abs_tol=1e-12)
                        or math.isclose(high, value, rel_tol=1e-10, abs_tol=1e-12)
                    ),
                    "at_median": _share(logits, idx),
                }
            )
        return n, rows
    except (
        OSError,
        ValueError,
        KeyError,
        IndexError,
        TypeError,
        ArithmeticError,
        AttributeError,
        RecursionError,
    ):
        # Optional descriptive ranges must never disable the score itself.
        return 0, []


def explain_catalog(index, record, requested, evidence):
    from .reply_similarity import _reference_path, _snapshot_for_reply

    try:
        shares = record["catalog_shares"]
        summary = record["behavior_summary"]
        if (
            not isinstance(evidence, dict)
            or summary.get("source") != "inferred"
            or summary.get("candidate_count") != len(shares)
        ):
            return None
        model = requested or summary["models"][0]["name"]
        if model not in shares:
            return None
        features = record["features"]
        path = _reference_path(index)
        if path is None:
            return None
        _, artifact = _snapshot_for_reply(path, features)
        catalog = artifact["ensemble"]["catalog"]
        checked = _score(catalog, evidence, features, shares, model)
        if checked is None:
            return None
        score, combined, factor = checked
        n, traits = _comparisons(catalog, features, model, combined, factor)
        return {
            "scope": "catalog",
            "model": model,
            "language": features.get("language"),
            "samples": n,
            "score": score,
            "traits": traits,
        }
    except (
        OSError,
        ValueError,
        KeyError,
        IndexError,
        TypeError,
        ArithmeticError,
        AttributeError,
        RecursionError,
    ):
        return None
