import copy
import json
from datetime import UTC, datetime, timedelta

from amo.drift import observe
from amo.drift.routing import HORIZON, REFERENCE, update


def sample(i, p=0.05, **changes):
    item = {
        "profile": "web:en:math",
        "condition": "matched",
        "stream": f"private-stream-{i}",
        "time": (datetime(2026, 1, 1, tzinfo=UTC) + timedelta(minutes=i)).isoformat(),
        "reported_model": "base",
        "inference": {
            "model_version": "fixed",
            "schemes": {
                "A": {
                    "scheme": "A",
                    "uses_metadata": False,
                    "calibration_scope": "full_response",
                    "status": "insufficient",
                    "reason": "ambiguous_candidates",
                    "probabilities": {"base": 1 - p, "other": p},
                }
            },
        },
    }
    return item | changes


def reference():
    state = None
    for i in range(REFERENCE):
        state, _, event = update(state, sample(i))
        assert event is None
    return state


def test_sustained_direction_recovery_and_no_repeated_alarms():
    state = reference()
    events = []
    for i in range(REFERENCE, REFERENCE + 13):
        before = copy.deepcopy(state)
        newer, _, event = update(state, sample(i, 0.8))
        assert state == before
        state = json.loads(json.dumps(newer))
        if event:
            events.append(event)
    assert len(events) == 1 and events[0]["kind"] == "suspected_routing_change"
    event = events[0]
    assert event["candidate"] == "other" and event["support_n"] >= 4
    assert event["estimated_at"] <= event["confirmed_at"]
    assert event["e_value"] >= event["threshold"]
    assert "private-stream" not in json.dumps(state)
    recovered = []
    for i in range(REFERENCE + 13, REFERENCE + 21):
        state, _, event = update(state, sample(i))
        if event:
            assert event["confirmed_at"] == event["recovered_at"] == sample(i)["time"]
            recovered.append(event["kind"])
    assert recovered == ["routing_recovered"]


def test_no_cross_condition_version_client_or_repeated_conversation():
    state = reference()
    for i in range(REFERENCE, REFERENCE + 12):
        candidate = sample(i, 0.95, stream="private-stream-0")
        state, result, event = update(state, candidate)
        assert result["reason"] == "repeat_conversation" and not event
    for kwargs in ({"profile": "codex"}, {"condition": "new-tool-environment"}):
        _, result, event = update(state, sample(100, 0.9, **kwargs))
        assert result["reference_n"] == 1 and not event
    version = sample(100, 0.9)
    version["inference"]["model_version"] = "new"
    _, result, _ = update(state, version)
    assert result["reference_n"] == 1
    _, result, _ = update(state, sample(-1, 0.95))
    assert result["reason"] == "out_of_order"


def test_invalid_or_unsupported_signals_do_not_enter_evidence():
    state = reference()
    for edit in (
        {"uses_metadata": True},
        {"scheme": "C"},
        {"status": "unknown"},
        {"probabilities": {"base": 0.1, "other": float("nan")}},
        {"calibration_scope": "full_response_transfer"},
    ):
        item = sample(100, 0.99)
        item["inference"]["schemes"]["A"].update(edit)
        after, result, event = update(state, item)
        assert result["status"] == "insufficient" and after == state and event is None
    for item in (
        sample(100, reported_model=None),
        sample(100, condition=None),
        sample(100, inference={}),
        sample(100, reported_model="unsupported"),
    ):
        assert update(state, item)[0] == state


def test_explicit_change_clears_continuity_and_spends_next_budget():
    state = reference()
    state, result, event = update(state, sample(40, explicit_switch=True))
    assert result["reason"] == "explicit_switch" and event is None
    state, result, _ = update(state, sample(41))
    assert result["reference_n"] == 1 and result["threshold"] == 120
    for i in range(42, 42 + REFERENCE + HORIZON):
        state, result, event = update(state, sample(i))
        assert event is None
    assert result["episode"] == 3 and result["threshold"] == 240


def test_combined_observer_separates_routing_from_timing_and_explicit_reports():
    state = None
    kinds = []
    for i in range(REFERENCE + 12):
        row = sample(i, 0.95 if i >= REFERENCE else 0.05, latency_ms=10_000_000)
        result = observe(state, row)
        state = result["state"]
        kinds.extend(e["kind"] for e in result["events"])
    assert kinds == ["suspected_routing_change"]
    assert result["routing"]["status"] == "suspected" and result["quarantine"]
    explicit = observe(
        state, sample(50, stream=f"private-stream-{REFERENCE}", reported_model="other")
    )
    assert [e["kind"] for e in explicit["events"]] == ["reported_switch"]
    assert explicit["routing"]["reason"] == "explicit_switch"


def test_one_bad_answer_ties_and_weak_alignment_are_insufficient():
    state = reference()
    for i in range(REFERENCE, REFERENCE + HORIZON):
        state, _, event = update(state, sample(i, 0.99 if i == REFERENCE else 0.05))
        assert not event
    state = None
    for i in range(REFERENCE + 10):
        state, result, event = update(state, sample(i, 0.5))
        assert not event
    assert result["reason"] == "weak_reference_alignment"


def test_first_step_bet_has_unit_mean_over_uniform_ranks_and_ties_reduce_it():
    import math

    from amo.drift.routing import TAILS, _advance

    direction = {"margins": list(range(REFERENCE)), "bets": [[] for _ in TAILS]}
    evidence = [_advance(direction, i - 0.5, 1)[1] for i in range(REFERENCE + 1)]
    assert math.isclose(sum(evidence) / len(evidence), 1)
    tied = {"margins": [1.0] * REFERENCE, "bets": [[] for _ in TAILS]}
    assert _advance(tied, 1.0, 1)[1] < 1


def test_offline_conditional_quantiles_use_anchor_and_match_task():
    from experiments.drift.sparse import Conditional

    def row(band, p):
        prediction = {
            "reason": "ambiguous_candidates",
            "probabilities": {"a": 1 - p, "b": p},
        }
        return {"a": ("family", "math", prediction, band)}

    reference = Conditional([row(6, 0.1), row(7, 0.9)])

    def score(band, task="math"):
        return reference.for_group("a", task, band)({"b": 0.0})["b"]

    assert score(6) > score(7)
    assert score(6, "code") == score(7, "code") == 0.5
