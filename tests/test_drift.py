import json
import random

import pytest

from amo.drift import calibrate, observe, review


def clean(n=480):
    rng = random.Random(61)
    return [
        {
            "features": {"style": rng.gauss(0, 1)},
            "latency_ms": rng.uniform(90, 110),
            "capability": 1,
            "reasoning_tokens": 100,
        }
        for _ in range(n)
    ]


def test_cold_start_and_snapshot():
    state = calibrate(clean(24), horizon=8)
    assert state["threshold"] is None
    out = observe(state, {"features": {"style": 100}})
    assert out["status"] == "insufficient" and not out["events"]
    assert state["seen"] == 0
    current = calibrate(clean(), horizon=8)
    assert current["threshold"] is not None and current["calibration"]["blocks"] == 40
    new = review(current, clean(1))
    assert new["baseline"] != current["baseline"] and new["threshold"] is None
    assert current["threshold"] is not None


def test_metadata_and_unknown_are_distinct_without_content():
    state = None
    for stream, model in (("x", "one"), ("y", "two"), ("x", "two")):
        out = observe(
            state,
            {
                "stream": stream,
                "reported_model": model,
                "text": "private sentence",
                "features": {"private sentence": 0.5},
                "approved": True,
            },
        )
        state = out["state"]
        assert "private sentence" not in json.dumps(out)
    assert [e["kind"] for e in out["events"]] == ["reported_switch"]
    assert out["quarantine"] and state["reference_count"] == 2
    assert observe(state, {"unknown": True})["events"][0]["kind"] == "unknown_profile"


def _feed(state, rows):
    events = []
    for row in rows:
        result = observe(state, row)
        state = result["state"]
        events += result["events"]
    return state, events


def test_calibrated_multiple_channels_network_only_and_recovery():
    state = calibrate(clean(), horizon=8)
    noisy = [{"latency_ms": 50000, "features": {"style": 0}}] * 8
    new, events = _feed(state, noisy)
    assert [e["kind"] for e in events] == ["performance"]
    _, events = _feed(new, [{"latency_ms": 95}] * 8)
    assert any(
        e["kind"] == "recovered" and e["channel"] == "performance" for e in events
    )
    sample = {
        "features": {"style": 25},
        "capability": 0,
        "reasoning_tokens": 2,
        "approved": True,
    }
    new, events = _feed(state, [sample] * 8)
    assert {
        "reply_mismatch",
        "behavior_drift",
        "capability_drop",
        "suspected_budget_change",
    } <= {e["kind"] for e in events}
    assert state["reference"] == new["reference"]
    assert state["seen"] == 0
    _, limited = _feed(state, [{"capability": 0}] * 8)
    assert [e["kind"] for e in limited] == ["capability_drop"]


def test_null_is_missing():
    state = calibrate(clean(), horizon=8)
    out = observe(
        state,
        {"capability": None, "latency_ms": None, "features": {"style": float("nan")}},
    )
    assert out["score"] is None and out["status"] == "insufficient"
    json.dumps(out, allow_nan=False)


def test_finite_monitoring_budget_stops_statistical_alerts():
    state = calibrate(clean(), target_fpr=0.1, horizon=8, planned_blocks=2)
    assert state["calibration"]["block_target"] == 0.05
    state, _ = _feed(state, [{"features": {"style": 0}}] * 16)
    out = observe(state, {"features": {"style": 1000}})
    assert out["budget_expired"] and out["threshold"] is None
    assert out["status"] == "insufficient" and not out["events"]


def test_study_is_causal_and_has_no_network_leak():
    import numpy as np

    from amo.drift.study import _fit_threshold, statistics

    rng = np.random.default_rng(3)
    reference = rng.normal(size=(60, 3))
    x = rng.normal(size=(3, 20, 3))
    scores = statistics(x, reference, 3)
    x[:, 11:] += 100
    later = statistics(x, reference, 3)
    assert len(scores) == 9
    for name in scores:
        np.testing.assert_allclose(scores[name][:, :11], later[name][:, :11], atol=1e-9)
    with pytest.raises(ValueError):
        _fit_threshold(np.ones((2, 3)), 0.05)
