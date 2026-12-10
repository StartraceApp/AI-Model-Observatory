"""Versioned, JSON-serializable drift state for one matched population.

Call observe exactly once per completed response, in acquisition order.
The caller owns stratification, transactional persistence and event deduplication.
"""

import copy
import hashlib
import json
import math
from datetime import datetime

from .routing import update as update_routing

CHANNELS = (
    "reply_mismatch",
    "behavior_drift",
    "capability_drop",
    "performance",
    "reasoning_usage_drop",
)
_AUX = ("latency_ms", "capability", "reasoning_tokens")
_MIN_BASE = 20


def _number(value):
    return type(value) in (float, int) and math.isfinite(value) and abs(value) < 1e100


def _hash(value):
    return hashlib.sha256(str(value).encode()).hexdigest()[:24]


def _row(sample):
    # Feature names may include lexical material. Use opaque keys in saved state.
    row = {
        "f" + _hash(k): float(v)
        for k, v in sample.get("features", {}).items()
        if _number(v)
    }
    for k in _AUX:
        v = sample.get(k)
        if _number(v) and v >= 0 and (k != "capability" or v <= 1):
            row[k] = float(v) if k == "capability" else math.log1p(v)
    return row


def _fit(reference):
    stats = {}
    for k, (count, mean, m2) in reference.items():
        if count < _MIN_BASE:
            continue
        # A constant baseline can still change (e.g. a perfect binary score).
        floor = 0.05 if k in _AUX else max(1e-6, abs(mean) * 0.01)
        stats[k] = [mean, max(floor, math.sqrt(max(0.0, m2) / (count - 1)))]
    return stats


def _standardize(row, stats):
    return {
        k: max(-50.0, min(50.0, (row[k] - mean) / sd))
        for k, (mean, sd) in stats.items()
        if k in row
    }


def _rms(values):
    return math.sqrt(sum(x * x for x in values) / len(values))


def _scores(window):
    """Scores, first contributing index, and evidence size. Higher indicates deviation."""
    current = window[-1]
    result = {}
    text = [v for k, v in current.items() if k.startswith("f")]
    if text:
        result["reply_mismatch"] = (_rms(text), len(window) - 1, 1)
    for width in (8, 32):
        segment = window[-width:]
        n = len(segment)
        if n < 4:
            continue

        def keep(name, value, n=n):
            if name not in result or result[name][0] < value:
                result[name] = (value, len(window) - n, n)

        common = set.intersection(*(set(r) for r in segment))
        avg = [sum(r[k] for r in segment) / n for k in common if k.startswith("f")]
        if avg:
            keep("behavior_drift", _rms(avg) * math.sqrt(n))
        for key, name, sign in (
            ("latency_ms", "performance", 1),
            ("capability", "capability_drop", -1),
            ("reasoning_tokens", "reasoning_usage_drop", -1),
        ):
            if key in common:
                keep(name, max(0.0, sign * sum(r[key] for r in segment) / math.sqrt(n)))
    return result


def _onset(window, channel, first):
    """Locate the strongest suffix of the triggering window. This is retrospective."""
    if channel == "reply_mismatch":
        return first
    segment = window[first:]
    if channel == "behavior_drift":
        keys = [
            k
            for k in set.intersection(*(set(row) for row in segment))
            if k.startswith("f")
        ]

        def strength(offset):
            tail = segment[offset:]
            return _rms([sum(r[k] for r in tail) / math.sqrt(len(tail)) for k in keys])
    else:
        key, sign = {
            "performance": ("latency_ms", 1),
            "capability_drop": ("capability", -1),
            "reasoning_usage_drop": ("reasoning_tokens", -1),
        }[channel]

        def strength(offset):
            tail = segment[offset:]
            return sign * sum(r[key] for r in tail) / math.sqrt(len(tail))

    return first + max(range(len(segment)), key=strength)


def _base(reference, freeze, n_reference=0):
    digest = hashlib.sha256(json.dumps(reference, sort_keys=True).encode()).hexdigest()[
        :16
    ]
    return {
        "version": 1,
        "baseline": digest,
        "frozen": freeze,
        "reference": reference,
        "reference_count": n_reference,
        "stats": _fit(reference),
        "threshold": None,
        "channels": [],
        "horizon": 32,
        "seen": 0,
        "window": [],
        "ids": [],
        "times": [],
        "active": {},
        "last_models": {},
    }


def review(state, samples, freeze=True):
    """Explicit approval action. Return a new snapshot requiring fresh calibration."""
    reference = dict((state or {}).get("reference", {}))
    n_reference = (state or {}).get("reference_count", 0)
    for sample in samples:
        row = _row(sample)
        n_reference += int(bool(row))
        for key, value in row.items():
            n, mean, m2 = reference.get(key, (0, 0.0, 0.0))
            updated = mean + (value - mean) / (n + 1)
            reference[key] = [n + 1, updated, m2 + (value - mean) * (value - updated)]
    result = _base(reference, freeze, n_reference)
    if state and "routing" in state:
        result["routing"] = state["routing"]
    return result


def calibrate(rows, target_fpr=0.05, horizon=32, seed=42, *, planned_blocks=None):
    """Chronological split conformal threshold on maxima over complete null blocks.

    The simultaneous finite-horizon interpretation requires exchangeable null
    blocks and a fixed fitted baseline. No random shuffling or test labels.
    """
    if not 0 < target_fpr < 1 or type(horizon) is not int or not 8 <= horizon <= 4096:
        raise ValueError("invalid target_fpr or horizon")
    if planned_blocks is not None and (
        type(planned_blocks) is not int or planned_blocks < 1
    ):
        raise ValueError("planned_blocks must be a positive integer")
    block_target = target_fpr / (planned_blocks or 1)
    rows = list(rows)
    cut = max(_MIN_BASE, len(rows) // 3)
    state = review(None, rows[:cut])
    stats = state["stats"]
    blocks = []
    for start in range(cut, len(rows) - horizon + 1, horizon):
        window = []
        peaks = {}
        for sample in rows[start : start + horizon]:
            window.append(_standardize(_row(sample), stats))
            window = window[-32:]
            for name, (score, _, _) in _scores(window).items():
                peaks[name] = max(peaks.get(name, 0.0), score)
        blocks.append(peaks)
    available = sorted(set.intersection(*(set(b) for b in blocks))) if blocks else []
    rank = math.ceil((len(blocks) + 1) * (1 - block_target))
    threshold = None
    if available and rank <= len(blocks):
        # Include even intermittently observed channels in calibration maxima.
        # Selecting channels after seeing the scores must never lower the threshold.
        threshold = sorted(max(b.values()) for b in blocks)[rank - 1]
    state.update(
        threshold=threshold,
        channels=available,
        horizon=horizon,
        calibration={
            "target_fpr": target_fpr,
            "block_target": block_target,
            "planned_blocks": planned_blocks,
            "blocks": len(blocks),
            "rank": rank,
            "seed": seed,
        },
    )
    return state


def observe(state, sample):
    state = copy.copy(state) if state else _base({}, False)
    events = []
    # Keep identifiers opaque; a service can join the indexed sequence to times.
    state["seen"] += 1
    index = state["seen"]
    try:
        instant = datetime.fromisoformat(sample.get("time")).isoformat()
    except (ValueError, TypeError):
        instant = None

    def event(kind, **evidence):
        events.append(
            dict(
                kind=kind,
                index=index,
                confirmed_at=instant,
                baseline=state["baseline"],
                **evidence,
            )
        )

    stream = _hash(sample.get("stream", ""))
    model = sample.get("reported_model")
    if model:
        models = dict(state["last_models"])
        code = _hash(model)
        if stream in models and models[stream] != code:
            event("reported_switch", before=models[stream], after=code)
        models[stream] = code
        state["last_models"] = dict(list(models.items())[-256:])
    if sample.get("unknown") is True:
        event("unknown_profile")
    route_state, routing, route_event = update_routing(
        state.get("routing"),
        sample,
        explicit_switch=any(e["kind"] == "reported_switch" for e in events),
    )
    if route_event:
        events.append({**route_event, "index": index, "baseline": state["baseline"]})
    if (index - 1) % state["horizon"] == 0:
        state["window"], state["ids"], state["times"] = [], [], []
    z = _standardize(_row(sample), state["stats"])
    state["window"] = (state["window"] + [z])[-32:]
    state["ids"] = (state["ids"] + [_hash(sample.get("id", index))])[-32:]
    state["times"] = (state.get("times", []) + [instant])[-32:]
    scores = _scores(state["window"])
    budget = state.get("calibration", {}).get("planned_blocks")
    expired = budget is not None and index > budget * state["horizon"]
    threshold = None if expired else state["threshold"]
    enabled = {
        k: v
        for k, v in scores.items()
        if k in state["channels"] and threshold is not None
    }
    triggered = {k for k, (value, _, _) in enabled.items() if value > threshold}
    active = copy.deepcopy(state["active"])
    for key, (value, first, n) in enabled.items():
        if key in triggered:
            if key not in active:
                active[key] = {"opened": index, "normal": 0}
                onset = _onset(state["window"], key, first)
                event(
                    key,
                    score=value,
                    threshold=threshold,
                    n=n,
                    estimated_onset=index - len(state["window"]) + onset + 1,
                    estimated_at=state["times"][onset],
                    window_start=index - len(state["window"]) + first + 1,
                    window_started_at=state["times"][first],
                    first_id=state["ids"][first],
                )
            active[key]["normal"] = 0
        elif key in active:
            active[key]["normal"] += 1
            if active[key]["normal"] >= 2:
                event("recovered", channel=key, opened=active.pop(key)["opened"])
    joint = {"capability_drop", "reasoning_usage_drop"}
    if joint <= triggered and not state.get("joint"):
        event("suspected_budget_change", channels=sorted(joint))
    state["joint"] = joint <= triggered
    state["active"] = active
    quarantine = bool(
        active
        or routing["status"] == "suspected"
        or any(e["kind"] not in {"recovered", "routing_recovered"} for e in events)
    )
    status = "alert" if quarantine else ("normal" if enabled else "insufficient")
    if sample.get("approved") is True and not state["frozen"] and not quarantine:
        models = state["last_models"]
        state = review(state, [sample], freeze=False)
        state.update(seen=index, last_models=models)
    state["routing"] = route_state
    return {
        "state": state,
        "routing": routing,
        "events": events,
        "status": status,
        "quarantine": quarantine,
        "threshold": threshold,
        "budget_expired": expired,
        "calibrated_channels": state["channels"],
        "score": max(
            (scores[k][0] for k in ("reply_mismatch", "behavior_drift") if k in scores),
            default=None,
        ),
        "scores": {k: v[0] for k, v in scores.items()},
    }
