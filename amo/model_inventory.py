"""Public catalog metadata and record-local, version-bound scores."""

import math
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, field_validator

from .schema import safe_name

# Catalog identity binds coefficients. The ranking marker separately binds
# their interpretation, so existing scores can still be replayed as shown.
UNIFORM_RANKING = "uniform-v1"


class _Model(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore", hide_input_in_errors=True)

    id: str
    api: bool
    codex: Literal["list", "hide"] | None
    kind: Literal["text", "special", "internal", "search"]
    base: str
    canonical: str | None
    samples: int
    state: Literal["ready", "low", "alias", "unsupported", "unverified", "unavailable"]

    @field_validator("id", "base", "canonical")
    @classmethod
    def valid_name(cls, value):
        if value is not None and safe_name(value) != value:
            raise ValueError("Invalid model name")
        return value


def _catalog(root):
    from .reply_similarity import _load_snapshot

    try:
        _, artifact = _load_snapshot(root / "references" / "reply-controls-v1.json")
        catalog = artifact["ensemble"]["catalog"]
        if isinstance(catalog, dict) and re.fullmatch("[a-fA-F0-9]{64}", catalog["id"]):
            return catalog
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        IndexError,
        OverflowError,
        RecursionError,
    ):
        pass
    return {}


def inventory(root):
    models = _catalog(root).get("models")
    public = []
    if isinstance(models, list):
        for row in models:
            try:
                public.append(_Model.model_validate(row).model_dump())
            except ValueError:
                continue
    return {"models": public}


def catalog_shares(root, evidence):
    return _shares(_catalog(root), evidence) if isinstance(evidence, dict) else None


def primary_offset(catalog):
    """Intercepts added by catalog_logits, in the exact catalog column order."""
    n = len(catalog["labels"])
    bias = catalog.get("terms", {}).get("bias")
    if not isinstance(bias, list) or len(bias) != n:
        return None
    shape = catalog.get("shape")
    if shape is not None:
        if shape.get("labels") != catalog["labels"]:
            return None
        bias = [b + c for b, c in zip(bias, shape["bias"], strict=True)]
    return bias


def without_primary_offset(catalog, evidence):
    """Diagnostic only. Keep all labels, auxiliary scores and optional READER."""
    try:
        if evidence.get("ranking") != UNIFORM_RANKING:
            return None
        bias = primary_offset(catalog)
        if not bias or not all(type(v) in (float, int) for v in evidence["values"]):
            return None
        values = [v - b for v, b in zip(evidence["values"], bias, strict=True)]
        return _shares(catalog, evidence | {"values": values})
    except (AttributeError, ArithmeticError, KeyError, TypeError, ValueError):
        return None


def catalog_mix(catalog, evidence):
    """Validate and combine each active channel once, before normalization."""
    if not isinstance(evidence, dict) or not isinstance(catalog, dict):
        return None
    if "ranking" in evidence and evidence["ranking"] != UNIFORM_RANKING:
        return None
    key = catalog.get("id")
    if (
        not isinstance(key, str)
        or not re.fullmatch("[a-fA-F0-9]{64}", key)
        or key != evidence.get("id")
    ):
        return None
    labels = catalog.get("labels")
    values = evidence.get("values")
    if (
        not isinstance(labels, list)
        or not labels
        or not isinstance(values, list)
        or len(values) != len(labels)
        or any(not isinstance(k, str) or safe_name(k) != k for k in labels)
        or len(set(labels)) != len(labels)
    ):
        return None
    try:
        if not all(type(x) in (int, float) and math.isfinite(x) for x in values):
            return None
        auxiliary = reader = 0.0
        if "auxiliary" in catalog:
            from .reply_terms import auxiliary_weight

            weight = auxiliary_weight(catalog)
            second = evidence.get("auxiliary")
            if (
                weight is not None
                and isinstance(second, list)
                and len(second) == len(values)
                and all(type(x) in (int, float) and math.isfinite(x) for x in second)
            ):
                auxiliary = weight
                values = [
                    (1 - weight) * a + weight * b
                    for a, b in zip(values, second, strict=True)
                ]
        if "reader" in evidence and evidence.get("ranking") == UNIFORM_RANKING:
            from .reader_runtime import READER_WEIGHT, blend

            mixed = blend(values, evidence["reader"])
            if mixed is not values:
                reader = READER_WEIGHT
                values = mixed
        return values, auxiliary, reader
    except OverflowError:
        return None


def _shares(catalog, evidence):
    mixed = catalog_mix(catalog, evidence)
    if mixed is None:
        return None
    values = mixed[0]
    labels = catalog["labels"]
    try:
        peak = max(values)
        weights = [math.exp(x - peak) for x in values]
    except OverflowError:
        return None
    total = math.fsum(weights)
    return {k: w / total for k, w in zip(labels, weights, strict=True)}


def catalog_ranking(artifact, features, reference):
    """All new replies use one distribution across the full catalog."""
    ensemble = artifact.get("ensemble") or {}
    catalog = ensemble.get("catalog")
    shares = _shares(catalog, features.get("catalog_evidence"))
    if not shares or len(shares) < 2:
        return None
    if features["catalog_evidence"].get("ranking") == UNIFORM_RANKING:
        return shares
    # Only unversioned, archived records used the old subset adjustments.
    if "auxiliary" not in catalog:
        blend = catalog.get("specialist_weight", 0.5)
        if type(blend) not in (int, float) or not 0 <= blend <= 1:
            return None
        _legacy_blend(artifact, features, reference, shares, blend)
    if pair := catalog.get("pair"):
        from .reply_pair import refine_catalog

        refine_catalog(shares, pair, features["catalog_evidence"])
    return shares


def _legacy_blend(artifact, features, reference, shares, blend):
    """Only archived versions receive a second pass restricted to a subset."""
    ensemble = artifact["ensemble"]
    # Only blend a matching, full specialist distribution. Never use the
    # structure-only fallback, metadata, a personal classifier or an alias.
    small = (reference or {}).get("candidate_shares")
    style = features.get("style_evidence")
    terms = ensemble.get("terms") or {}
    if (
        isinstance(small, dict)
        and len(small) >= 2
        and small.keys() < shares.keys()
        and small.keys() == set(artifact["labels"])
        and isinstance(style, dict)
        and terms.get("id")
        and style.get("id") == terms["id"]
        and isinstance(style.get("values"), list)
        and len(style["values"]) == len(small)
        and all(type(x) in (float, int) and math.isfinite(x) for x in style["values"])
        and all(type(x) in (float, int) and 0 <= x <= 1 for x in small.values())
        and math.isclose(math.fsum(small.values()), 1, abs_tol=1e-9)
    ):
        mass = math.fsum(shares[name] for name in small)
        for name, score in small.items():
            shares[name] = (1 - blend) * shares[name] + blend * mass * score
