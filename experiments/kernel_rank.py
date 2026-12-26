"""Offline sensitivity study of a 34-way text ranker.

Fit only on out-of-sample controls with frozen upstream scores. The three
solutions share training data. Agreement is a robustness check, not independent
evidence, and the returned scores are uncalibrated. No runtime hooks.
"""

from dataclasses import dataclass

import numpy as np
from scipy.linalg import cho_factor, cho_solve
from scipy.spatial.distance import cdist

from experiments.conditional_shift import SIZE, _labels, _scores


def _features(scores, lengths):
    z = _scores(scores, 2)
    n = np.asarray(lengths)
    if (
        n.shape != (len(z),)
        or n.dtype.kind not in "iuf"
        or not np.isfinite(n).all()
        or np.any(n < 0)
    ):
        raise ValueError("Invalid usable lengths")
    t = np.log(np.clip(n.astype(float), 32, 1536) / 160)[:, None]
    return np.column_stack((z, np.tanh(z), z * t, t, t**2))


@dataclass(frozen=True)
class KernelRank:
    labels: tuple[str, ...]
    anchors: np.ndarray
    gamma: float
    weights: np.ndarray

    def predict(self, labels, scores, lengths):
        """Change a winner only with support across all three penalties."""
        if tuple(labels) != self.labels:
            raise ValueError("Catalog or order changed")
        x = np.asarray(scores, dtype=float)
        features = _features(x, lengths)
        k = np.exp(-self.gamma * cdist(features, self.anchors, "sqeuclidean"))
        a, b, c = k @ self.weights
        proposed = x + 2 * np.arcsinh(10 * a)
        i = np.arange(len(x))
        old = x.argmax(axis=1)
        new = proposed.argmax(axis=1)
        accept = (
            (a[i, new] > a[i, old] + 0.1)
            & (b[i, new] > b[i, old] + 0.1)
            & (c[i, new] > c[i, old])
        )
        return np.where(accept[:, None], proposed, x)


def fit(labels, scores, lengths, truth):
    """Fit RBF ridge with two global penalties and one frequency correction."""
    names = tuple(labels)
    if (
        len(names) != SIZE
        or len(set(names)) != SIZE
        or not all(isinstance(v, str) and v.strip() for v in names)
        or list(names) != sorted(names)
    ):
        raise ValueError("Expected one sorted 34-model catalog")
    features = _features(scores, lengths)
    y = _labels(truth, len(features))
    target = np.eye(SIZE)[y]
    counts = target.sum(axis=0)
    if not counts.all():
        raise ValueError("Missing control for a catalog model")
    kernel = cdist(features, features, "sqeuclidean")
    scale = kernel.mean()
    if not np.isfinite(scale) or scale <= 0:
        raise ValueError("Degenerate control distances")
    gamma = 0.5 / scale
    np.exp(-gamma * kernel, out=kernel)
    solutions = []
    for penalty in (1.0, 0.1, counts[y] / counts.mean()):
        matrix = kernel.copy(order="F")
        matrix[np.diag_indices_from(matrix)] += penalty
        factor = cho_factor(matrix, overwrite_a=True)
        solutions.append(cho_solve(factor, target))
    return KernelRank(names, features, float(gamma), np.stack(solutions))
