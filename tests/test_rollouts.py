"""Synthetic AMO rows only. No Codex profiles or real session files."""

import json
from datetime import UTC, datetime, timedelta

import pytest

from amo import rollouts
from amo.storage import Store, dump

FIELD = "thread/started.params.thread.daybreakProgramPropagationEnrolled"
EXP = "daybreak_program_propagation"


def stamp(n):
    return (datetime(2026, 1, 1, tzinfo=UTC) + timedelta(seconds=n)).isoformat()


def assignment(value, at=None):
    signal = {
        "kind": "assignment",
        "experiment": EXP,
        "value": "enrolled" if value else "not_enrolled",
        "source_field": FIELD,
    }
    if at is not None:
        signal["observed_at"] = stamp(at)
    return signal


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "临时 # DB")


def add(
    store,
    n,
    signals=(),
    *,
    source="live",
    client="codex",
    phase="final",
    audited=True,
    canonical=None,
    ctx=(),
    start=None,
    end=None,
    thread="private-thread",
    mixed=False,
):
    meta = {
        "client_version": "1.2",
        "configured_model": "configured",
        "reasoning_effort": "high",
        "rollout_audited": audited,
        "rollout_signals": list(signals),
        "mixed_configuration": mixed,
    }
    meta.update(ctx)
    r = {
        "timing": {"started_at": stamp(n if start is None else start)},
        "training_message": canonical or f"private-key-{n}",
        "training_thread": thread,
        "metadata": meta,
        "features": {"prompt": "private-feature"},
    }
    key = f"private-id-{n}"
    with store.db(True) as db:
        db.execute(
            "INSERT INTO replies(id,client,source,conversation_id,message_id,observed_at,updated_at,"
            "sequence,phase,profile,record,raw) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                key,
                client,
                source,
                thread,
                key,
                stamp(n if start is None else start),
                stamp(n if end is None else end),
                n,
                phase,
                "opaque",
                dump(r),
                "private-raw",
            ),
        )
    return key


def change(store, key, kind, evidence=None):
    with store.db(True) as db:
        db.execute(
            "INSERT INTO changes(reply_id,observed_at,kind,evidence) VALUES (?,?,?,?)",
            (key, stamp(5), kind, dump(evidence or {})),
        )


def test_audit_coverage_duplicates_absence_and_temporal_reordering(store):
    add(
        store,
        1,
        [assignment(True, 30)],
        canonical="turn-three",
        source="import",
        start=29,
        end=31,
    )
    add(
        store,
        2,
        [assignment(True, 10), assignment(True, 10)],
        canonical="turn-one",
        start=9,
        end=11,
    )
    add(
        store,
        3,
        [],
        canonical="turn-one",
        source="import",
        audited=False,
        start=9,
        end=11,
    )
    add(store, 4, [], start=14, end=15)
    add(store, 5, [assignment(False, 20)], start=19, end=21)
    add(store, 6, [assignment(False, 20)], start=22, end=23)
    add(store, 7, [assignment(False, 40)], audited=False, start=38, end=41)
    add(store, 8, [assignment(False, 40)], source="replay")
    add(store, 9, [assignment(False, 40)], source="controlled")
    add(store, 10, [assignment(False, 40)], client="chatgpt")
    add(store, 11, [assignment(False, 40)], phase="partial", start=42, end=44)
    result = rollouts.report(store)
    assert result["summary"] == {
        "observed_turns": 6,
        "explicit_turns": 4,
        "changes": 2,
        "first_seen": stamp(10),
        "coverage_start": stamp(9),
    }
    assert result["coverage"] == {"audited_turns": 5, "eligible_turns": 6}
    assert [s["time"] for s in result["signals"]] == [stamp(30), stamp(20), stamp(10)]
    assert [s["previous"] for s in result["signals"]] == [
        "not_enrolled",
        "enrolled",
        None,
    ]
    assert "private-" not in json.dumps(result)
    assert "incomplete_parser_coverage" in result["limits"]
    assert rollouts.report(store) == result


def test_never_infer_from_absence_unverified_or_configuration_changes(store):
    add(store, 1, [assignment(True, 1)])
    for n, ctx in enumerate(
        (
            {"reasoning_effort": "low"},
            {"configured_model": "b"},
            {"client_version": "new"},
            {"reasoning_effort": None},
        ),
        2,
    ):
        add(store, n, [assignment(False, n)], ctx=ctx)
    add(store, 6, [assignment(True, 6)], ctx={"reasoning_effort": None})
    add(store, 7, [assignment(False, 7)], thread="private-other")
    add(store, 8, [assignment(False, 8)], mixed=True)
    add(
        store,
        9,
        [
            assignment(False, 9)
            | {"source_field": "unverified.field", "value": "private-secret"}
        ],
    )
    add(store, 10, [])
    result = rollouts.report(store)
    assert result["summary"]["changes"] == 0
    assert result["summary"]["explicit_turns"] == 8
    assert "incomplete_context" in result["limits"]
    assert "private-secret" not in dump(result)
    assert all(s["kind"] == "assignment_observed" for s in result["signals"])


def test_overlapping_intervals_and_same_time_conflicts_are_unordered(store):
    add(store, 1, [assignment(True)], start=1, end=10)
    add(store, 2, [assignment(False)], start=5, end=20)
    add(store, 3, [assignment(False, 30), assignment(True, 30)], start=29, end=31)
    add(store, 4, [assignment(False)], start=40, end=42)
    add(store, 5, [assignment(True, 50)], start=48, end=51)
    result = rollouts.report(store)
    changes = [s for s in result["signals"] if s["kind"] == "assignment_change"]
    assert len(changes) == 1 and changes[0]["time"] == stamp(50)
    assert "ambiguous_order" in result["limits"]
    assert result["summary"]["first_seen"] == stamp(1)


def test_behavior_is_from_recorded_change_events_and_deduped_across_sources(store):
    a = add(store, 1, canonical="same", audited=False)
    b = add(store, 2, canonical="same", source="import", audited=False)
    c = add(store, 3)
    ignored = add(store, 4, phase="error")
    for key in (a, b, c, ignored):
        for _ in range(2):
            change(store, key, "drift", {"kind": "suspected_routing_change"})
    change(store, a, "reported_switch")
    change(store, b, "reported_switch")
    change(store, c, "drift", {"kind": "behavior_drift"})
    result = rollouts.report(store)
    assert result["behavior"] == {"suspected": 2, "reported_switches": 1}
    assert result["signals"] == [] and result["summary"]["first_seen"] is None


def test_explicit_rollout_projection_and_list_cap_is_independent_of_totals(
    store, monkeypatch
):
    # Isolated hypothetical collector, solely to test the rollout event branch.
    monkeypatch.setattr(
        rollouts, "valid_rollout_signal", lambda s: s.get("source_field") == "mock"
    )
    monkeypatch.setattr(rollouts, "MAX_SIGNALS", 2)
    for i in range(1, 5):
        signal = {
            "kind": "rollout",
            "experiment": "mock",
            "value": str(i),
            "source_field": "mock",
        }
        add(store, i, [signal, signal])
    add(store, 5, [signal])
    result = rollouts.report(store)
    assert len(result["signals"]) == 2 and result["signals"][0]["value"] == "4"
    assert all(s["kind"] == "explicit_rollout" for s in result["signals"])
    assert (
        result["summary"]["changes"] == 0 and result["summary"]["explicit_turns"] == 5
    )
    assert "signal_list_truncated" in result["limits"]


def test_empty_legacy_audit_marker_and_mixed_aliases(store):
    assert rollouts.report(store)["summary"] == {
        "observed_turns": 0,
        "explicit_turns": 0,
        "changes": 0,
        "first_seen": None,
        "coverage_start": None,
    }
    add(store, 1, [assignment(False, 1)], audited=1)
    add(store, 2, [assignment(True, 2)], canonical="mixed")
    add(
        store,
        3,
        [assignment(False, 3)],
        canonical="mixed",
        source="import",
        ctx={"configured_model": "other"},
    )
    add(store, 4, [assignment(False, 4)])
    result = rollouts.report(store)
    assert result["summary"]["changes"] == 0
    assert result["coverage"]["audited_turns"] == 2
    assert "incomplete_context" in result["limits"]


def test_undated_duplicate_import_does_not_replay_old_assignment(store):
    add(store, 1, [assignment(True, 10)], canonical="one", start=40, end=50)
    add(
        store, 2, [assignment(True)], canonical="one", source="import", start=45, end=50
    )
    add(store, 3, [assignment(False, 30)], start=30, end=31)
    r = rollouts.report(store)
    assert [s["time"] for s in r["signals"]] == [stamp(30), stamp(10)]
    assert r["summary"]["changes"] == 0  # Old snapshot predates the retaining turn.


@pytest.mark.parametrize(
    "middle",
    [
        {"ctx": {"configured_model": "other"}},
        {"ctx": {"reasoning_effort": "higher"}},
        {"ctx": {"context_window": 64000}},
        {"ctx": {"rollout_tool_context": "0" * 32}},
        {"ctx": {"rollout_tool_context_mixed": True}},
        {"mixed": True},
        {"phase": "partial"},
        {"phase": "cancelled"},
        {"audited": False},
    ],
)
def test_never_bridge_a_context_excursion_even_without_an_intermediate_signal(
    store, middle
):
    add(store, 1, [assignment(True, 1)])
    add(store, 2, [], **middle)
    add(store, 3, [assignment(False, 3)])
    add(store, 4, [assignment(True, 4)])
    r = rollouts.report(store)
    changes = [s for s in r["signals"] if s["kind"] == "assignment_change"]
    assert [s["time"] for s in changes] == [stamp(4)]


def test_unordered_turns_block_comparison_even_with_distinct_notification_times(store):
    add(store, 1, [assignment(True, 5)], start=3, end=9)
    add(store, 2, [assignment(False, 8)], start=5, end=15)
    assert rollouts.report(store)["summary"]["changes"] == 0


def test_genuinely_unknown_time_preserves_explicit_observation_without_a_transition(
    store,
):
    key = add(store, 1, [assignment(True)])
    add(store, 2, [assignment(False, 2)])
    with store.db(True) as db:
        db.execute(
            "UPDATE replies SET observed_at='unknown',updated_at='unknown',record=json_remove(record,'$.timing') WHERE id=?",
            (key,),
        )
    result = rollouts.report(store)
    assert (
        result["summary"]["explicit_turns"] == 2 and result["summary"]["changes"] == 0
    )
    assert result["signals"][-1]["time"] is None
