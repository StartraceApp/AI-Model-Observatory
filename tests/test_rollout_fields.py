import json

import pytest

from amo.rollout_fields import (
    EXPERIMENT,
    SOURCE_FIELD,
    extract_rollout,
    valid_rollout_signal,
)

FIELD = "daybreakProgramPropagationEnrolled"


def notification(value):
    return {
        "thread": {
            FIELD: value,
            "id": "PRIVATE-ID",
            "cwd": "PRIVATE-PATH",
            "preview": "PRIVATE-TEXT",
            "turns": [{"text": "unrelated"}],
        }
    }


@pytest.mark.parametrize("wire,result", [(True, "enrolled"), (False, "not_enrolled")])
def test_official_notification_and_data_minimization(wire, result):
    (signal,) = extract_rollout(
        "thread/started", notification(wire), "2026-01-09T20:30:04.123+08:00"
    )
    assert signal == {
        "kind": "assignment",
        "experiment": EXPERIMENT,
        "value": result,
        "source_field": SOURCE_FIELD,
        "observed_at": "2026-01-09T12:30:04.123000+00:00",
    }
    assert valid_rollout_signal(signal) and "PRIVATE" not in json.dumps(signal)


@pytest.mark.parametrize("value", [0, 1, None, "false", "control", [], {"value": True}])
def test_wrong_types_never_generate_control(value):
    assert extract_rollout("thread/started", notification(value)) == []


def test_allowlist_not_recursive_and_no_feature_inference():
    for outer in [
        "event_msg",
        "response_item",
        "session_meta",
        "turn_context",
        "thread/start",
        "thread/read",
        "rawResponseItem/completed",
        "experiment_assignment",
        "rollout_stage",
        "features/list",
        None,
    ]:
        assert extract_rollout(outer, notification(True)) == []
    for payload in [
        {"params": notification(True)},
        {"data": notification(True)},
        {"thread": {"id": "id"}},
        {"thread": {"daybreakEnabled": True}},
        {"thread": {"config": {"features": {FIELD: True}}}},
        {"thread": {"turns": [notification(True)]}},
        {"thread": {"preview": json.dumps(notification(True))}},
        {"thread": {"daybreak_program_propagation_enrolled": True}},
        {"thread": {"modelMetadataOverrides": {"cohort": "control"}}},
        {"thread": []},
        None,
    ]:
        assert extract_rollout("thread/started", payload) == []


def test_preserve_missing_time_refuse_invalid_known_time():
    (signal,) = extract_rollout("thread/started", notification(False))
    assert signal["observed_at"] is None and valid_rollout_signal(signal)
    signal.pop("observed_at")
    assert valid_rollout_signal(signal)
    for invalid in (
        "2026-01-01",
        "2026-01-01T00:00:00",
        "2026-01-01T00:00:00-00:00",
        "2026-01-01T99:00:00Z",
        "0001-01-01T00:00:00+20:00",
        "PRIVATE",
        1,
        True,
        [],
    ):
        assert extract_rollout("thread/started", notification(True), invalid) == []
        assert not valid_rollout_signal(dict(signal, observed_at=invalid))


def test_import_validation_rejects_fabricated_evidence_and_extra_fields():
    (signal,) = extract_rollout(
        "thread/started", notification(True), "2026-01-09T12:30:04Z"
    )
    for key in ("kind", "source_field", "value", "experiment"):
        assert not valid_rollout_signal(dict(signal, **{key: "PRIVATE"}))
        assert not valid_rollout_signal({k: v for k, v in signal.items() if k != key})
    assert not valid_rollout_signal(dict(signal, account="PRIVATE"))
    assert not valid_rollout_signal(json.dumps(signal))
    assert not valid_rollout_signal(dict(signal, value=True))
