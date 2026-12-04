"""Evidence channels, held-out calibration and open-set decisions."""

import math
import re
from dataclasses import dataclass, field

import numpy as np
from scipy.optimize import minimize_scalar
from scipy.special import log_softmax, softmax
from sklearn.feature_extraction import DictVectorizer
from sklearn.preprocessing import StandardScaler

from .features import STRUCTURES, TOOL_TYPES, _behavior, _timing

# Explicit feature schemas keep arbitrary labels, IDs, text and client metadata out of A/B.
BEHAVIOR = (
    set(_behavior("Hello.", "json"))
    | set(STRUCTURES)
    | {
        "python_invalid",
        "python_parsed",
        "json_valid",
        "python_FunctionDef",
        "python_ClassDef",
        "python_For",
        "python_If",
        "python_Try",
        "python_ListComp",
    }
)
TIMING = set(
    _timing(
        {
            "ttft_ms": 1,
            "total_ms": 2,
            "reasoning_ms": 1,
            "network_ms": 1,
            "intervals_ms": [1],
        },
        1,
    )
)
KINDS = (*TOOL_TYPES, "other")
TOOLS = {
    "tool_count",
    "tool_retries",
    "tool_failures",
    "tool_ms_mean",
    "tool_ms_sd",
    "tool_ms_max",
}
TOOLS.update("tool_" + kind for kind in KINDS)
TOOLS.update(f"sequence_{a}_{b}" for a in KINDS for b in KINDS)
META = (
    "reported_model",
    "model_slug",
    "selected_model",
    "requested_model_slug",
    "resolved_model_slug",
    "dom_model_slug",
    "configured_model",
    "default_model_slug",
    "reasoning_effort",
)


def _numeric(values, allowed):
    return {
        k: float(v)
        for k, v in values.items()
        if (
            k in allowed
            or (allowed is BEHAVIOR and re.fullmatch(r"shape_[dhwsp]{2,3}", k))
        )
        and isinstance(v, (int, float))
        and math.isfinite(v)
    }


def vector(row, scheme, encoder):
    f = row["features"]
    values = _numeric(f["behavior"], BEHAVIOR)
    if encoder and (f.get("encoder"), len(f.get("semantic") or [])) == encoder:
        values.update({f"embedding_{i}": float(x) for i, x in enumerate(f["semantic"])})
        if "prompt_similarity" in f:
            values["prompt_similarity"] = float(f["prompt_similarity"])
    if scheme in ("B", "C"):
        for source, allowed in (("timing", TIMING), ("tools", TOOLS)):
            for key, value in _numeric(f.get(source) or {}, allowed).items():
                values[key] = math.log1p(max(0, value))
                values["available_" + key] = 1.0
    if scheme == "C":
        metadata = row.get("metadata") or {}
        for key in META:
            value = metadata.get(key)
            if isinstance(value, str) and re.fullmatch(r"[\w .:/+()\-]{1,128}", value):
                values["meta_" + key] = value
    return values


def scores(estimator, x):
    if hasattr(estimator, "decision_function"):
        raw = np.asarray(estimator.decision_function(x))
        return np.column_stack((-raw, raw)) if raw.ndim == 1 else raw
    return np.log(np.maximum(estimator.predict_proba(x), 1e-12))


def fit_temperature(raw, y):
    def loss(log_t):
        return -float(
            log_softmax(raw / np.exp(log_t), axis=1)[np.arange(len(y)), y].mean()
        )

    return float(np.exp(minimize_scalar(loss, bounds=(-4, 5), method="bounded").x))


def tail_p(reference, value):
    """Smoothed upper-tail rank with conservative tie handling."""
    return (1 + len(reference) - np.searchsorted(reference, value, side="left")) / (
        len(reference) + 1
    )


def group_max(values, rows):
    maxima = {}
    for score, row in zip(values, rows, strict=True):
        key = row["_group"]
        maxima[key] = max(maxima.get(key, -math.inf), float(score))
    return np.sort(list(maxima.values()))


@dataclass
class Attribution:
    scheme: str
    encoder: tuple | None
    labels: list[str]
    alpha: float
    min_tokens: int
    prefix_calibrations: dict = field(default_factory=dict)

    def fit_features(self, rows, y):
        self.support = {
            (r["features"]["language"], r["features"]["task"]) for r in rows
        }
        self.columns = DictVectorizer(sparse=False)
        matrix = self.columns.fit_transform(
            vector(row, self.scheme, self.encoder) for row in rows
        )
        self.scaler = StandardScaler().fit(matrix)
        x = np.clip(self.scaler.transform(matrix), -8, 8)
        self.centers = np.vstack(
            [x[y == j].mean(axis=0) for j in range(len(self.labels))]
        )
        return x

    def transform(self, rows):
        matrix = self.columns.transform(
            vector(row, self.scheme, self.encoder) for row in rows
        )
        return np.clip(self.scaler.transform(matrix), -8, 8)

    def distances(self, x):
        return np.min(
            [np.linalg.norm(x - center, axis=1) for center in self.centers], axis=0
        )

    def calibrate(self, rows, y):
        x = self.transform(rows)
        raw = scores(self.estimator, x)
        # Rank scores use unscaled logits, independent of temperature fitting.
        return (
            fit_temperature(raw, y),
            group_max(self.distances(x), rows),
            group_max(raw.max(axis=1) - raw[np.arange(len(y)), y], rows),
        )

    def reference(self, prefix):
        return self.prefix_calibrations.get(prefix, self.full_calibration)

    def decide(self, row, raw, probabilities, distance):
        f = row["features"]
        prefix = row.get("prefix_tokens")
        _, distance_ref, margin_ref = self.reference(prefix)
        p = float(tail_p(distance_ref, distance))
        members = tail_p(margin_ref, raw.max() - raw) > self.alpha
        candidates = [self.labels[i] for i in np.flatnonzero(members)]
        result = {
            "status": "insufficient",
            "label": None,
            "probabilities": {},
            "probability_scope": "conditional_on_registered_classes",
            "scheme": self.scheme,
            "algorithm": self.algorithm,
            "uses_metadata": self.scheme == "C",
            "calibration_scope": (
                "matching_prefix"
                if prefix in self.prefix_calibrations
                else "full_response_transfer"
                if prefix
                else "full_response"
            ),
        }
        if f.get("usable_tokens", 0) < self.min_tokens:
            return {**result, "reason": "short_response"}
        if (
            self.encoder
            and (f.get("encoder"), len(f.get("semantic") or [])) != self.encoder
        ):
            return {**result, "reason": "encoder_mismatch"}
        if (f.get("language"), f.get("task")) not in self.support:
            return {**result, "reason": "unsupported_language_or_task"}
        if len(distance_ref) + 1 < 1 / self.alpha:
            return {**result, "reason": "too_few_calibration_groups"}
        result.update(
            probabilities=dict(zip(self.labels, probabilities.tolist(), strict=True)),
            known_compatibility_p=p,
            nearest_profile_distance=float(distance),
            alpha_per_gate=self.alpha,
            candidates=candidates,
            calibration_groups=len(distance_ref),
        )
        if p <= self.alpha:
            return {
                **result,
                "status": "unknown",
                "reason": "outside_registered_profiles",
            }
        if len(candidates) != 1:
            return {**result, "reason": "ambiguous_candidates"}
        return {
            **result,
            "status": "known",
            "label": candidates[0],
            "reason": "unique_supported_candidate",
        }

    def predict_one(self, row):
        x = self.transform([row])
        raw = scores(self.estimator, x)[0]
        temperature, _, _ = self.reference(row.get("prefix_tokens"))
        return self.decide(row, raw, softmax(raw / temperature), self.distances(x)[0])
