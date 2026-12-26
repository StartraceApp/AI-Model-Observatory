"""Compare fixed-prompt sessions without a target name, receipt or stored text.

One observation is a whole TraceOne Low response. The 48 choices in a response
are dependent. Never permute individual choices or count them as 48 trials.
"""

import math
from collections import Counter
from functools import lru_cache
from itertools import combinations

from . import traceone

REVISION = "same-name-v1/" + traceone.REVISION
WINDOW = 5


@lru_cache(maxsize=1)
def _profiles():
    data, ext, _ = traceone._bank()
    rank = data["expanded"]["rank"]
    groups = {
        name: [rank["refs"][idx][1] for idx in indices]
        for name, indices in zip(rank["routes"], rank["groups"], strict=True)
    }
    groups[ext["route"]] = ext["refs"]
    return {
        name: (refs, [Counter(c) for c in zip(*refs, strict=True)])
        for name, refs in groups.items()
    }


def _support(brands, refs, columns):
    # Compare the query to each reference leaving that observation out of the
    # augmented set. With unit smoothing, its own count cancels. Ties included.
    def product(row):
        return math.prod(
            c[v] + (v == b) for c, v, b in zip(columns, row, brands, strict=True)
        )

    score = product(brands)
    tail = 1 + sum(product(row) <= score for row in refs)
    return tail / (len(refs) + 1)


def feature(text):
    """Only keep reference similarities, an inferred cluster and digit counts."""
    if not isinstance(text, str) or not 0 < len(text) <= 32000:
        return None
    data, extra, _ = traceone._bank()
    try:
        points, partial = traceone._parse(text, data)
    except (RecursionError, ValueError):
        return None
    if not points or partial:
        return None
    numbers, brands = points[0][:2]
    label = traceone._identify(points, False, data, extra)
    profiles = _profiles()
    idx = list(profiles).index(label) if label in profiles else -1
    tails, affinities = [], []
    for refs, columns in profiles.values():
        tails.append(_support(brands, refs, columns))
        affinities.append(
            sum(c[b] for c, b in zip(columns, brands, strict=True))
            / (len(refs) * len(brands))
        )
    # Remove the common ease of a brand list. Digit frequencies retain a second
    # source of variation even when both sessions get the same class label.
    center = sum(affinities) / len(affinities)
    counts = Counter(n % 10 for n in numbers if n)
    digits = [counts[i] / counts.total() for i in range(10)]
    return [idx, *tails, *(x - center for x in affinities), *digits]


def permutation(left, right):
    """Exact upper tail of the two-sample energy distance, including ties."""
    rows = left + right
    n, m = len(left), len(right)
    edges = [
        (i, j, math.dist(rows[i], rows[j]))
        for i, j in combinations(range(len(rows)), 2)
    ]

    def energy(indices):
        a = set(indices)
        return 2 * math.fsum(
            d / (n * m) if (i in a) != (j in a) else -d / (n * n if i in a else m * m)
            for i, j, d in edges
        )

    observed = energy(range(n))
    count = sum(
        energy(indices) >= observed - 1e-12 for indices in combinations(range(n + m), n)
    )
    return count / math.comb(n + m, n)


def _valid(x, k):
    return (
        isinstance(x, list)
        and len(x) == 1 + 2 * k + 10
        and type(x[0]) is int
        and -1 <= x[0] < k
        and all(type(t) in (float, int) and -1 <= t <= 1 for t in x[1:])
    )


def _outlier(row, old, alt, k):
    return (
        0 <= row[1 + old] <= 0.05
        and row[1 + alt] > 0.05
        and row[1 + k + alt] > row[1 + k + old]
    )


def early_shift(baseline, recent):
    """A strict subset of the repeated-shift rule for a valid completed block.

    Each unit is a separate fixed-prompt answer. Require a unanimous
    baseline and two distinct adjacent outliers for the same alternative.
    No request label, text rank or additional calls. Never run the full
    distribution test on partial windows.
    """
    if len(baseline) != WINDOW or not 2 <= len(recent) < WINDOW:
        return False
    k = len(_profiles())
    if not all(_valid(x, k) for x in (*baseline, *recent)):
        return False
    old, alt = baseline[0][0], recent[-1][0]
    return (
        old >= 0
        and alt >= 0
        and old != alt
        and all(x[0] == old for x in baseline)
        and recent[-2] != recent[-1]
        and all(x[0] == alt and _outlier(x, old, alt, k) for x in recent[-2:])
    )


def compare(baseline, recent):
    """Single pre-specified 5 vs 5 comparison. No post-hoc window selection."""
    k = len(_profiles())
    a = [x for x in baseline if _valid(x, k)]
    b = [x for x in recent if _valid(x, k)]
    out = {"baseline": len(a), "recent": len(b), "risk": None, "status": "insufficient"}
    if len(baseline) != WINDOW or len(recent) != WINDOW or min(len(a), len(b)) < 4:
        return out
    # A distribution test can detect changes even inside a single cluster.
    tail = permutation([x[1 + k :] for x in a], [x[1 + k :] for x in b])
    votes = Counter(x[0] for x in a)
    old, count = votes.most_common(1)[0]
    shifts = Counter()
    isolated = False
    if old >= 0 and count >= 4:
        for row in b:
            alt = row[0]
            if alt < 0 or alt in votes:
                continue
            shifts[alt] += 1
            # Only flag one outlier with unanimous prior identity, extreme
            # incompatibility under that identity, support under the new one,
            # and higher observed agreement with its reference distribution.
            if count == len(a) and _outlier(row, old, alt, k):
                isolated = True
    repeated = max(shifts.values(), default=0)
    # The permutation tail belongs to the energy test only. The supplementary
    # sparse-mixture rules need an empirical false alarm measurement.
    risk = None
    if repeated >= 2:
        risk = "repeated"
    elif tail <= 0.025:
        risk = "distribution"
    elif isolated:
        risk = "isolated"
    return out | {
        "status": "changed" if risk else "stable",
        "risk": risk,
        "tail": tail,
        "shifted": repeated,
    }
