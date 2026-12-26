"""Compare two matched sets of tasks under one unchanged declaration.

A fixed comparison, not a p-value for a selected time, indefinite monitoring
or a claim that weights changed. Exchangeability is needed under the null.
"""

from functools import lru_cache
from itertools import combinations
from math import comb

import numpy as np
from scipy.special import logsumexp

from experiments.conditional_shift import SIZE, _scores

WIDTH = 7


@lru_cache(maxsize=1)
def _contrasts():
    """One row for each possible first window; order zero is the observation."""
    n = WIDTH
    m = np.full((comb(2 * n, n), 2 * n), 1 / (2 * n) ** 0.5)
    for i, group in enumerate(combinations(range(2 * n), n)):
        m[i, list(group)] *= -1
    m.flags.writeable = False
    return m


def permutation_tail(reference, labels, previous, recent, declared):
    """Return one upper tail for all rival contrasts, counting ties against change.

    The inputs have shape (7 tasks, turns per task, 34 logits). Match the
    channel, client, turn structure and workload before comparing. Distinct
    tasks, not their replies or different candidates, are the sampling units.
    Model names do not enter the text scorer. The declaration selects a null.
    """
    if tuple(labels) != reference.labels or declared not in labels:
        raise ValueError("Unknown declaration or changed catalog")
    a, b = _scores(previous, 3), _scores(recent, 3)
    if a.shape != b.shape or a.shape[0] != WIDTH:
        raise ValueError("Expected two equal windows of seven complete tasks")
    k = labels.index(declared)
    scores = np.concatenate((a, b)).mean(axis=1)
    differences = scores - scores[:, k : k + 1]
    # Center, scale and clip on the combined observations. This calculation
    # is invariant to how entire tasks are assigned to windows.
    z = differences - differences.mean(axis=0)
    z /= np.maximum(differences.std(axis=0), 1e-8)
    z = z.clip(-3, 3)
    contrasts = _contrasts() @ z
    assert contrasts.shape[1] == SIZE
    statistic = logsumexp(2 * contrasts + reference.log_weight[k], axis=1)
    return float(np.mean(statistic >= statistic[0] - 1e-10))
