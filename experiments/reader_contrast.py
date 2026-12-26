"""Offline single-reply ranker. Uses one static catalog and no routing metadata.

Each training cell contains replies to the same synthetic prompt and turn.
Subtracting its mean one-hot vector removes any target component shared by
all its respondents. At inference the only inputs are frozen text logits
and the mean of the local reader's hidden states. No other reply is needed.
"""

from dataclasses import dataclass

import numpy as np
from scipy.linalg import cho_factor, cho_solve

from amo.reader import HIDDEN
from experiments.conditional_shift import SIZE, _labels, _scores


def _input(scores, hidden):
    x = _scores(scores, 2)
    h = np.asarray(hidden, dtype=float)
    if h.shape != (len(x), HIDDEN) or not np.isfinite(h).all():
        raise ValueError("Invalid reader means")
    return np.column_stack((h, x))


def _project(data, center, scale):
    standardized = (data - center) / scale

    def unit(a):
        return a / np.linalg.norm(a, axis=1, keepdims=True).clip(1e-12)

    return np.column_stack(
        (unit(standardized[:, :HIDDEN]), unit(standardized[:, HIDDEN:]))
    )


def _targets(truth, cells):
    groups = np.asarray(cells)
    if groups.shape != truth.shape or groups.dtype.kind not in "iUu":
        raise ValueError("Missing synthetic prompt and turn IDs")
    if groups.dtype.kind == "U" and (np.char.strip(groups) == "").any():
        raise ValueError("Empty group ID")
    _, indices, n = np.unique(groups, return_inverse=True, return_counts=True)
    indices = indices.ravel()
    sums = np.zeros((len(n), SIZE))
    np.add.at(sums, (indices, truth), 1)
    if sums.max() > 1 or not sums.sum(axis=0).all() or n.max() < 2:
        raise ValueError("Need distinct, matched controls covering the catalog")
    return np.eye(SIZE)[truth] - sums[indices] / n[indices, None]


def _confirm(x, correction):
    """Require a reversal larger than the old lead and a fixed minimum gap."""
    y = x + correction
    i = np.arange(len(x))
    first = x.argmax(axis=1)
    proposed = y.argmax(axis=1)
    gain = y[i, proposed] - y[i, first]
    old = x[i, first] - x[i, proposed]
    return np.where(((gain > np.log(1.5)) & (gain > old))[:, None], y, x)


@dataclass(frozen=True)
class ReaderContrast:
    labels: tuple[str, ...]
    center: np.ndarray
    scale: np.ndarray
    weights: np.ndarray

    def __post_init__(self):
        if (
            not all(isinstance(m, str) and m.strip() for m in self.labels)
            or len(set(self.labels)) != SIZE
            or tuple(sorted(set(self.labels))) != self.labels
        ):
            raise ValueError("Expected a sorted 34-model catalog")
        d = HIDDEN + SIZE
        if (
            self.center.shape != (d,)
            or self.scale.shape != (d,)
            or self.weights.shape != (d, SIZE)
            or not (self.scale > 0).all()
            or not all(
                np.isfinite(m).all() for m in (self.center, self.scale, self.weights)
            )
        ):
            raise ValueError("Invalid reader parameters")

    def predict(self, labels, scores, hidden):
        if tuple(labels) != self.labels:
            raise ValueError("Catalog or order changed")
        x = np.asarray(scores, dtype=float)
        features = _project(_input(x, hidden), self.center, self.scale)
        raw = features @ self.weights
        z = _scores(raw, 2) / raw.std(axis=1, keepdims=True).clip(1e-8)
        return _confirm(x, 0.5 * z)


def fit(labels, scores, hidden, truth, cells):
    """Fit only on out-of-sample base scores paired with frozen reader means."""
    data = _input(scores, hidden)
    targets = _targets(_labels(truth, len(data)), cells)
    center, scale = data.mean(axis=0), data.std(axis=0).clip(1e-6)
    x = _project(data, center, scale)
    matrix = x @ x.T
    normalizer = matrix.diagonal().mean()
    if not np.isfinite(normalizer) or normalizer <= 0:
        raise ValueError("Degenerate training set")
    matrix /= normalizer
    matrix[np.diag_indices_from(matrix)] += 0.35
    beta = cho_solve(cho_factor(matrix), targets)
    return ReaderContrast(tuple(labels), center, scale, (x.T @ beta) / normalizer)
