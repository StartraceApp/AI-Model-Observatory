"""Offline novelty scores. Callers must keep fitting, inner and outer groups disjoint.

Inputs are grouped block scores, larger for less compatible blocks. Outputs are
conservative tail ranks, never posterior probabilities or positive known labels.
No model registration or online alert side effects.
"""

from dataclasses import dataclass

import numpy as np
from scipy.special import expit

from .model import tail_p


def _matrix(values, columns):
    x = np.asarray(values, dtype=float)
    if x.ndim != 2 or x.shape[1] != columns or not len(x) or not np.isfinite(x).all():
        raise ValueError("expected a nonempty finite score matrix")
    return x


def _parts(values, labels, groups, classes, columns):
    x = _matrix(values, columns)
    if len(labels) != len(x) or len(groups) != len(x) or set(labels) != set(classes):
        raise ValueError("expected aligned rows covering exactly the known classes")
    if len(set(zip(labels, groups, strict=True))) != len(x):
        raise ValueError("duplicate class within calibration group")
    return x, np.asarray(labels)


@dataclass(frozen=True)
class NoveltyRank:
    """Calibrate a direct score, or recalibrate maximum class compatibility.

    For the latter, supply columns in classes order. Inner per-class tails
    transform scores to compatibility. The outer per-class tails protect each
    known class under exchangeability even when the inner smoothing is imperfect.
    Use distinct groups across fit, inner, outer and evaluation. Within a stage
    multiple classes may share a group but one class contributes at most one block.
    """

    method: str
    inner: tuple
    outer: tuple

    @classmethod
    def fit(cls, classes, inner, outer, method="rank"):
        classes = tuple(classes)
        if (
            method not in ("direct", "rank", "smooth")
            or len(set(classes)) != len(classes)
            or len(classes) < 2
        ):
            raise ValueError("invalid method or known classes")
        columns = 1 if method == "direct" else len(classes)
        x, y = _parts(*inner, classes, columns)
        z, t = _parts(*outer, classes, columns)
        if set(inner[2]) & set(outer[2]):
            raise ValueError("inner and outer groups overlap")
        refs = (
            ()
            if method == "direct"
            else tuple(np.sort(x[y == k, i]) for i, k in enumerate(classes))
        )
        scores = cls(method, refs, ()).anomaly(z)
        return cls(method, refs, tuple(np.sort(scores[t == k]) for k in classes))

    def anomaly(self, values):
        x = _matrix(values, len(self.inner) or 1)
        if self.method == "direct":
            return x[:, 0]
        tails = []
        for i, reference in enumerate(self.inner):
            if self.method == "rank":
                tail = tail_p(reference, x[:, i])
            else:
                # Smooth only the *inner* empirical survival function to reduce
                # ties when few calibration blocks are available. The final
                # outer rank is exact, including all ties, without smoothing.
                width = max(
                    float(np.std(reference)) * len(reference) ** (-0.2) * 0.5, 1e-8
                )
                tail = np.array(
                    [expit((reference - v) / width).mean() for v in x[:, i]]
                )
            tails.append(tail)
        return 1 - np.max(tails, axis=0)

    @property
    def minimum_p(self):
        return max(1 / (len(ref) + 1) for ref in self.outer)

    def p_values(self, values):
        anomaly = self.anomaly(values)
        return np.max([tail_p(ref, anomaly) for ref in self.outer], axis=0)

    def flag(self, values, alpha):
        if not self.minimum_p <= alpha < 1:
            raise ValueError(
                "invalid or unattainable alpha for these calibration groups"
            )
        return self.p_values(values) <= alpha
