"""Three-turn, catalog-wide comparison. Not an identity or routing receipt."""

import math

from .multiturn import distribution

VERSION = "bounded-history-js-v1"
N = 34
MAX_INFLUENCE = math.log(4)
# Nearest Jensen-Shannon divergence (natural logarithms). 95th of the 99
# complete, stable Codex development windows. Not a per-session guarantee.
SHIFT_CUTOFF = 0.4286609343065287


def _divergence(p, q):
    def part(a, b):
        return a * math.log(2 * a / (a + b)) if a else 0.0

    return 0.5 * math.fsum(part(p[k], q[k]) + part(q[k], p[k]) for k in p)


def evaluate(current, previous):
    """Return all shares and a separate shift statistic. No labels or text."""
    if len(previous) != 2 or len(current) != N:
        return None
    for row in (current, *previous):
        if row.keys() != current.keys() or any(
            type(v) not in (int, float) or not math.isfinite(v) or not 0 <= v <= 1
            for v in row.values()
        ):
            return None
        if not math.isclose(math.fsum(row.values()), 1.0, abs_tol=1e-7):
            return None

    def log_share(x):
        return math.log(max(x, 1e-12))

    history = {
        k: log_share(previous[0][k]) + log_share(previous[1][k]) for k in current
    }
    best = max(history.values())
    # A 4:1 edge now cannot be reversed even by two extreme past scores.
    # Clipping happens per candidate, not by dropping the whole distribution.
    updated = {
        k: log_share(v) - min(MAX_INFLUENCE, best - history[k])
        for k, v in current.items()
    }
    # If the current fingerprint still resembles either earlier reply,
    # a single anomalous predecessor must not trigger the signal.
    departure = min(_divergence(current, row) for row in previous)
    return distribution(updated), departure
