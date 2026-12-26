"""Offline, 34-way substitution audit. Not a routing or identity signal.

Fit on development rows of unrounded text logits. Input names are sorted in
one fixed order. A request identifies the null to check, never a ranking prior.
There is no supplied alternative. Monitor all 33 rivals in parallel. Calibrate
each horizon on separate normal *paths*, taking the maximum across all looks.
A false-positive budget for one such path cannot be extrapolated indefinitely.
"""

from dataclasses import dataclass

import numpy as np
from scipy.special import logsumexp, softmax

SIZE = 34
VERSION = "declared-contrast-cusum-v1"


def _labels(values, n):
    a = np.asarray(values)
    if (
        a.shape != (n,)
        or a.dtype.kind not in "iu"
        or not n
        or np.any(a < 0)
        or np.any(a >= SIZE)
    ):
        raise ValueError("Invalid catalog index")
    return a


def _scores(x, dimensions):
    x = np.asarray(x, dtype=float)
    if (
        x.ndim != dimensions
        or x.shape[-1] != SIZE
        or not x.size
        or not np.isfinite(x).all()
    ):
        raise ValueError("Expected complete, finite 34-way logits")
    # A common offset contains no evidence about model identity.
    return x - x.mean(axis=-1, keepdims=True)


@dataclass(frozen=True)
class Reference:
    labels: tuple[str, ...]
    offset: np.ndarray
    scale: np.ndarray
    allowance: np.ndarray
    log_weight: np.ndarray

    def evidence(self, labels, scores, declared):
        """Return one immediate and one cumulative statistic per prefix.

        Scores have shape (streams, turns, candidates). The cumulative sum
        carries no state across streams. A caller must start a new stream
        after a request, client, configuration or score-version change.
        """
        if tuple(labels) != self.labels:
            raise ValueError("Catalog or order changed")
        x = _scores(scores, 3)
        a = _labels(declared, len(x))
        gap = x - np.take_along_axis(x, a[:, None, None], axis=-1)
        z = (gap - self.offset[a, None]) / self.scale[a, None]
        clipped = np.clip(z, -3.0, 3.0)
        # The first statistic gives more weight to normally close rivals.
        one = logsumexp(2 * clipped + self.log_weight[a, None], axis=-1)
        # Page's one-sided recurrence for each rival, then a single maximum.
        # In particular, never reset the sum at the simulated switch time.
        running = np.cumsum(clipped - self.allowance[a, None], axis=1)
        level = running - np.minimum(0, np.minimum.accumulate(running, axis=1))
        level = np.where(np.arange(SIZE) == a[:, None, None], -np.inf, level)
        return one, level.max(axis=-1)


def fit(labels, scores, truth, from_codex):
    """Estimate the expected errors of every declared model from controls."""
    names = tuple(labels)
    if (
        len(names) != SIZE
        or len(set(names)) != SIZE
        or not all(isinstance(v, str) and v.strip() for v in names)
        or sorted(names) != list(names)
    ):
        raise ValueError("Expected one sorted 34-model catalog")
    x = _scores(scores, 2)
    y = _labels(truth, len(x))
    channel = np.asarray(from_codex)
    if channel.shape != y.shape or channel.dtype.kind != "b":
        raise ValueError("Need one channel flag per reference")
    member = np.eye(SIZE)[y]
    local = member * channel[:, None]
    api = member - local
    if np.any(api.sum(axis=0) == 0):
        raise ValueError("Missing API control for a catalog model")
    # At small Codex sample sizes shrink toward the same class in the API
    # bank, rather than treating the two collection channels as exchangeable.
    count = local.sum(axis=0)
    w = (local + 18 * api / api.sum(axis=0)) / (count + 18)
    mean = w.T @ x
    offset = mean - mean.diagonal()[:, None]
    errors = x - mean[y]
    cov = ((errors * w.sum(axis=1, keepdims=True)).T @ errors) / SIZE
    diag = np.diag(cov)
    pooled = diag[:, None] + diag[None, :] - 2 * cov
    variance = np.empty((SIZE, SIZE))
    for i in range(SIZE):
        e = x - x[:, i : i + 1] - offset[i]
        variance[i] = w[:, i] @ (e * e)
    scale = np.sqrt((0.65 * variance + 0.35 * pooled).clip(0.04))
    separation = -(offset + offset.T)
    allowance = 0.5 * (separation / scale).clip(0.25, 3)
    distance = separation.clip(0) / np.sqrt((scale**2 + scale.T**2) / 2)
    own = np.eye(SIZE, dtype=bool)
    neighbors = softmax(np.where(own, -np.inf, -(distance**2)), axis=1)
    weight = 0.9 * neighbors + 0.1 * (~own) / (SIZE - 1)
    log_weight = np.log(np.where(own, 1.0, weight))
    log_weight[own] = -np.inf
    return Reference(names, offset, scale, allowance, log_weight)


def limits(normal_paths, declared, *, rate=0.05):
    """Estimate path-level limits with shrinkage for sparse null groups.

    An empirical operating point, without an exchangeability guarantee.
    This function must never receive switched paths or any evaluation row.
    """
    data = np.asarray(normal_paths, dtype=float)
    if (
        data.ndim != 2
        or not data.size
        or not np.isfinite(data).all()
        or not 0 < rate < 1
        or (len(data) + 1) * rate < 1
    ):
        raise ValueError("Invalid calibration paths or unattainable rate")
    ref = _labels(declared, len(data))
    peaks = data.max(axis=1)
    loc = np.full(SIZE, peaks.mean())
    scale = np.full(SIZE, peaks.std())
    for k in np.unique(ref):
        v = peaks[ref == k]
        f = len(v) / (len(v) + 12)
        loc[k] = f * v.mean() + (1 - f) * loc[k]
        scale[k] = np.sqrt(f * v.var() + (1 - f) * scale[k] ** 2)
    scale = scale.clip(0.001)
    standardized = (peaks - loc[ref]) / scale[ref]
    order = int(np.ceil((len(peaks) + 1) * (1 - rate))) - 1
    return loc + np.sort(standardized)[order] * scale
