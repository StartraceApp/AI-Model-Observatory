"""Anytime rank evidence for sustained changes under a stable reported label.

Only full, metadata-free A scores enter the numerical test. Caller supplies
matched profile and condition identifiers, final replies in time order and
one stable classifier version. See docs/routing.md for the null assumptions.
"""

import hashlib
import json
import math
from datetime import UTC, datetime

REFERENCE = 24
HORIZON = 32
FAMILY_ALPHA = 0.05
MAX_COHORTS = 8
RECENT = 6
MIN_SUPPORT = 4
TAILS = (0.10, 0.25)


def _key(*parts):
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()[:24]


def _time(value):
    try:
        stamp = datetime.fromisoformat(value)
        if stamp.tzinfo:
            return stamp.astimezone(UTC).isoformat()
    except (ValueError, TypeError):
        pass
    return None


def _empty(reason):
    return {
        "status": "insufficient",
        "reason": reason,
        "candidate": None,
        "reference_n": 0,
        "support_n": 0,
        "e_value": None,
        "threshold": None,
    }


def _eligible(sample):
    inference = sample.get("inference") or {}
    scheme = (inference.get("schemes") or {}).get("A") or {}
    probs = scheme.get("probabilities") or {}
    anchor = sample.get("reported_model")
    if not anchor:
        return "missing_reported_model"
    if not all(sample.get(k) for k in ("profile", "condition", "stream")):
        return "missing_matching_context"
    if (
        not inference.get("model_version")
        or inference.get("provisional")
        or scheme.get("scheme") != "A"
        or scheme.get("uses_metadata") is not False
        or scheme.get("calibration_scope") != "full_response"
    ):
        return "need_calibrated_text_model"
    if scheme.get("status") == "unknown":
        return "outside_registered_profiles"
    if (
        scheme.get("status") != "known"
        and scheme.get("reason") != "ambiguous_candidates"
    ):
        return "insufficient_text_evidence"
    if not isinstance(probs, dict) or anchor not in probs or len(probs) < 2:
        return "unmatched_reported_label"
    if any(
        not isinstance(k, str)
        or not k
        or len(k) > 128
        or type(v) not in (float, int)
        or not 0 <= v <= 1
        for k, v in probs.items()
    ) or not math.isclose(sum(probs.values()), 1, abs_tol=1e-6):
        return "invalid_probabilities"
    return None


def _new(episode, alternatives):
    # Sum 1/(j*(j+1)) over all j is one. Split each episode's budget
    # among alternative directions before examining any of their scores.
    alpha = FAMILY_ALPHA / (episode * (episode + 1))
    return {
        "episode": episode,
        "threshold": len(alternatives) / alpha,
        "seen": [],
        "last_time": None,
        "reference_votes": 0,
        "recent": [],
        "times": [],
        "active": None,
        "directions": {
            name: {"margins": [], "bets": [[] for _ in TAILS]} for name in alternatives
        },
    }


def _advance(direction, margin, step):
    previous = direction["margins"]
    rank = 1 + sum(x >= margin for x in previous)
    n = len(previous) + 1
    bets = []
    for tail, prior in zip(TAILS, direction["bets"], strict=True):
        cutoff = max(1, int(n * tail))
        factor = 0.2 + (0.8 * n / cutoff if rank <= cutoff else 0.0)
        bets.append([v * factor for v in prior] + [factor])
    # Unstarted hypotheses keep unit capital. A uniform mixture over all
    # candidate onset positions avoids uncorrected maximization over starts.
    weights = [sum(v) / len(TAILS) for v in zip(*bets, strict=True)]
    evidence = (sum(weights) + HORIZON - step) / HORIZON
    best = max(range(len(weights)), key=weights.__getitem__)
    return {"margins": previous + [margin], "bets": bets}, evidence, best


def _winner(probs):
    best = max(probs, key=probs.get)
    return best if sum(v == probs[best] for v in probs.values()) == 1 else None


def update(state, sample, *, explicit_switch=False):
    """Return (JSON state, display evidence, optional event). Never mutate input."""
    return _update(state, sample, explicit_switch=explicit_switch)


def _update(state, sample, *, explicit_switch=False, margin_transform=None):
    """Offline experiments may transform margins using a fixed reference."""
    state = dict(state or {"version": 1, "episodes": 0, "cohorts": {}})
    cohorts = dict(state["cohorts"])
    state["cohorts"] = cohorts
    if explicit_switch or sample.get("explicit_switch"):
        # A known transition invalidates continuity across the boundary.
        cohorts.clear()
        return state, _empty("explicit_switch"), None
    reason = _eligible(sample)
    if reason:
        return state, _empty(reason), None
    inference = sample["inference"]
    anchor = sample["reported_model"]
    probs = inference["schemes"]["A"]["probabilities"]
    alternatives = sorted(set(probs) - {anchor})
    key = _key(
        sample["profile"],
        sample["condition"],
        anchor,
        inference["model_version"],
        alternatives,
    )
    current = cohorts.get(key)
    stamp = _time(sample.get("time"))
    stream = _key(sample["stream"])
    if current and (
        stream in current["seen"]
        or (stamp and current.get("last_time") and stamp <= current["last_time"])
    ):
        reason = "repeat_conversation" if stream in current["seen"] else "out_of_order"
        result = {**current["result"], "reason": reason, "counted": False}
        return state, result, None
    if current is None or (
        not current["active"] and len(current["times"]) >= REFERENCE + HORIZON
    ):
        state["episodes"] += 1
        current = _new(state["episodes"], alternatives)
    c = dict(current)
    cohorts.pop(key, None)
    cohorts[key] = c
    if len(cohorts) > MAX_COHORTS:
        del cohorts[next(iter(cohorts))]
    c["last_time"] = stamp or c["last_time"]
    c["seen"] = (c["seen"] + [stream])[-128:]
    winner = _winner(probs)
    margins = {name: probs[name] - probs[anchor] for name in alternatives}
    if margin_transform is not None:
        margins = margin_transform(margins)
    c["recent"] = (c["recent"] + [winner])[-RECENT:]
    n = len(c["times"])
    if not c["active"]:
        c["times"] = [*c["times"], stamp]
    result = {
        **_empty("collecting_reference"),
        "reference_n": min(n + 1, REFERENCE),
        "threshold": c["threshold"],
        "episode": c["episode"],
        "cohort": key,
        "counted": True,
        "scheme": "A",
        "classifier_version": inference["model_version"],
        "observed_n": max(0, n + 1 - REFERENCE),
    }
    if n < REFERENCE:
        c["reference_votes"] += int(winner == anchor)
        c["directions"] = {
            name: {**d, "margins": d["margins"] + [margins[name]]}
            for name, d in c["directions"].items()
        }
        if n + 1 == REFERENCE:
            c["recent"] = []
        c["result"] = result
        return state, result, None
    if c["reference_votes"] <= REFERENCE // 2:
        result["reason"] = "weak_reference_alignment"
        c["result"] = result
        return state, result, None
    if c["active"]:
        result = {
            **c["result"],
            "counted": True,
            "reason": "persistent_shift",
            "support_n": c["recent"].count(c["active"]),
            "observed_n": c["result"]["observed_n"] + 1,
        }
        c["result"] = result
        if (
            len(c["recent"]) == RECENT
            and c["recent"].count(anchor) >= MIN_SUPPORT
            and c["active"] not in c["recent"]
        ):
            result.update(
                status="recovered",
                reason="reference_support_returned",
                recovered_at=stamp,
            )
            del cohorts[key]
            return (
                state,
                result,
                {**result, "kind": "routing_recovered", "confirmed_at": stamp},
            )
        return state, result, None
    step = n + 1 - REFERENCE
    directions = {}
    scores = []
    for name, direction in c["directions"].items():
        updated, evidence, onset = _advance(direction, margins[name], step)
        directions[name] = updated
        support = c["recent"].count(name)
        scores.append((evidence, support, name, onset))
    c["directions"] = directions
    qualifying = [
        s
        for s in scores
        if s[0] >= c["threshold"] and s[1] >= MIN_SUPPORT and s[2] == winner
    ]
    evidence, support, candidate, onset = max(qualifying or scores)
    result.update(
        status="monitoring",
        reason="below_evidence_threshold",
        e_value=evidence,
        support_n=support,
        reference_support=c["reference_votes"],
    )
    event = None
    if evidence >= c["threshold"]:
        result["reason"] = "awaiting_persistent_support"
        if support >= MIN_SUPPORT and winner == candidate:
            c["active"] = candidate
            result.update(
                status="suspected",
                reason="persistent_shift",
                candidate=candidate,
                estimated_at=c["times"][REFERENCE + onset],
                estimated_step=onset + 1,
                confirmed_at=stamp,
                confirmed_step=step,
            )
            event = {"kind": "suspected_routing_change", **result}
    c["result"] = result
    return state, result, event
