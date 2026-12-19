"""A bounded content-only check for repeated drift, never proof of identity."""

import math

ASTRA = "gpt-6.2-astra"
SOL = "gpt-6.2-sol"
NEXT = "gpt-6.3-astra"
PAIR = (ASTRA, SOL)
TRIO = (*PAIR, NEXT)


def _samples(history, count):
    if len(history) < count:
        return None
    part = history[:count]
    current = part[0]
    version = current["score"]["version"]
    model = current["name"]
    key = current["style"]["id"]
    if model not in TRIO or not version or not key:
        return None
    scores, refs = [], []
    seen_vectors, seen_turns, seen_families = set(), set(), set()
    for i, item in enumerate(part):
        style = item["style"]
        score = item["score"]
        shares = score["shares"]
        if (
            model != item["name"]
            or current["basis"] != item["basis"]
            or version != score["version"]
            or key != style["id"]
            or not isinstance(shares, dict)
            or not all(k in shares for k in TRIO)
            or (scores and shares.keys() != scores[0].keys())
            or not all(type(v) in (int, float) and 0 <= v <= 1 for v in shares.values())
            or not math.isclose(math.fsum(shares.values()), 1.0, abs_tol=1e-6)
        ):
            return None
        vector = tuple(style["values"])
        if (
            not vector
            or not all(type(v) in (int, float) and math.isfinite(v) for v in vector)
            or vector in seen_vectors
        ):
            return None
        seen_vectors.add(vector)
        # Only the current, not-yet-persisted preview may lack a record.
        row = item.get("row")
        if row is not None:
            family, turn, rid = row["family"], row["turn"], row["id"]
            if (
                not family
                or not turn
                or not rid
                or family in seen_families
                or turn in seen_turns
                or rid in refs
            ):
                return None
            seen_families.add(family)
            seen_turns.add(turn)
            refs.append(rid)
        elif i:
            return None
        scores.append(shares)
    return scores, refs[::-1]


def _bounded_ratio(alt, expected):
    # One overconfident answer cannot dominate an entire window.
    return max(-2.5, min(2.5, math.log(max(alt, 1e-8) / max(expected, 1e-8))))


def _check(history, *, pair, cumulative=False):
    width = 10 if pair else 8
    sample = _samples(history, 12 if cumulative else width)
    if not sample:
        return None
    group, refs = sample
    current = history[0]
    name = current["name"]
    if pair:
        if name not in PAIR:
            return None
        candidate = SOL if name == ASTRA else ASTRA
    else:
        candidate = "gpt-6.2" if name == NEXT else NEXT
    if cumulative:
        # Require sustained family support before comparing relative sibling odds.
        mass = math.fsum(s[ASTRA] + s[SOL] for s in group)
        if mass < 0.40 * len(group) or math.fsum(s[NEXT] for s in group) > 0.28 * len(
            group
        ):
            return None
    evidence, levels, margins = [], [], []
    for s in group:
        # Compare the two generations before trying to separate siblings.
        # Their mean does not give 6.2 two votes against one vote for 6.3.
        family = (s[SOL] + s[ASTRA]) / 2
        if pair:
            alt, base = s[candidate], s[name]
            relevant = 2 * family >= 0.38 and max(s[ASTRA], s[SOL]) >= s[NEXT]
        elif name == NEXT:
            alt, base = family, s[NEXT]
            relevant = 2 * family >= 0.36
        else:
            alt, base = s[NEXT], family
            relevant = alt >= 0.30
        ratio = _bounded_ratio(alt, base)
        if cumulative:
            evidence.append(max(-1.25, min(1.25, ratio)))
        else:
            evidence.append(ratio if relevant else min(0.0, ratio))
        levels.append(alt)
        margins.append(alt - base)
    n = len(group)
    positives = sum(v > 0 for v in evidence)
    average = math.fsum(evidence) / n
    minimum = 0.44 if pair else 1.10
    if cumulative:
        minimum = 0.32
    if (
        evidence[0] <= 0
        or positives < (9 if cumulative else n - 1)
        or average < minimum
    ):
        return None
    return {
        "requested": name,
        "candidate": candidate,
        "basis": current["basis"],
        "classifier_version": current["score"]["version"],
        "support_n": positives,
        "reference_n": n,
        "min_share": min(levels),
        "min_margin": min(margins),
        "direction_rate": positives / n,
        "mean_evidence": average,
    }, refs


def trend(history):
    """Inspect consecutive, newest-first observations after the caller's receipt checks."""
    try:
        return (
            _check(history, pair=False)
            or _check(history, pair=True)
            or _check(history, pair=True, cumulative=True)
        )
    except (
        AttributeError,
        ArithmeticError,
        IndexError,
        KeyError,
        TypeError,
        ValueError,
    ):
        return None
