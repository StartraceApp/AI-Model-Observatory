import json
from datetime import UTC, datetime, timedelta

import pytest

from amo.rollout_markers import assemble_markers, report_markers
from amo.storage import Store, dump

A = "a" * 32
B = "b" * 32


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "hash samples")


def timestamp(n):
    return (datetime(2026, 1, 1, tzinfo=UTC) + timedelta(seconds=n)).isoformat()


def insert(
    store,
    n,
    tag,
    *,
    thread="not-for-output",
    canon=None,
    phase="final",
    start=None,
    end=None,
    source="live",
    client="codex",
    reported=None,
    delta=None,
    **metadata,
):
    meta = {
        "rollout_audited": True,
        "configured_model": "a",
        "client_version": "v1",
        "reasoning_effort": "x",
        "compaction_config_tag": tag,
    } | metadata
    row = {
        "metadata": meta,
        "training_thread": thread,
        "training_message": canon or f"message-{n}",
        "reported_model": reported,
        "timing": {"started_at": timestamp(n if start is None else start)},
    }
    stamp = timestamp(n if end is None else end)
    with store.db(True) as db:
        db.execute(
            "INSERT INTO replies(id,client,source,conversation_id,message_id,observed_at,updated_at,"
            "sequence,phase,profile,record,raw) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                str(n),
                client,
                source,
                thread,
                str(n),
                stamp,
                stamp,
                n,
                phase,
                "private",
                dump(row),
                "secret raw",
            ),
        )
        if delta:
            db.execute(
                "INSERT INTO changes(reply_id,observed_at,kind,evidence) VALUES(?,?,?,'{}')",
                (str(n), stamp, delta),
            )


def test_dedup_no_raw_source_isolation_order_and_counts(store):
    insert(store, 1, B, start=50, end=60)
    insert(store, 2, A, start=1, end=3, canon="early")
    insert(store, 3, A, start=4, end=6)
    insert(store, 4, A, start=1, end=3, canon="early", source="import")
    insert(store, 5, A, start=70, end=72, thread="private-second")
    insert(store, 6, A, start=20, end=32, source="replay")
    insert(store, 7, A, start=20, end=32, source="controlled")
    insert(store, 8, A, start=20, end=32, client="chatgpt")
    result = report_markers(store)
    assert result == {
        "audited_turns": 4,
        "present_turns": 4,
        "comparable_pairs": 2,
        "changes": 1,
        "items": [
            {
                "time": timestamp(60),
                "version": "v1",
                "configured": "a",
                "effort": "x",
                "previous": A[:12],
                "value": B[:12],
            }
        ],
    }
    text = json.dumps(result)
    assert not any(
        word in text for word in ("private", "secret raw", A, B, "not-for-output")
    )
    assert report_markers(store) == result
    with store.db() as db:
        db.execute("BEGIN")
        assert assemble_markers(db) == result
        assert db.in_transaction


@pytest.mark.parametrize(
    "tag,options",
    [
        (None, {}),
        ("invalid", {}),
        (A.upper(), {}),
        (A, {"rollout_audited": False}),
        (A, {"phase": "partial"}),
        (A, {"phase": "cancelled"}),
        (A, {"phase": "error"}),
        (A, {"compaction_config_mixed": True}),
        (A, {"mixed_configuration": True}),
        (A, {"reroute_count": 1}),
        (A, {"requested_model_slug": "a", "resolved_model_slug": "b"}),
        (A, {"delta": "reported_switch"}),
        (A, {"reasoning_effort": "low"}),
        (A, {"client_version": "v2"}),
        (A, {"configured_model": "other"}),
        (A, {"service_tier": "priority"}),
        (A, {"context_window": 32000}),
        (A, {"rollout_tool_context": B}),
        (A, {"rollout_tool_context_mixed": True}),
        (A, {"tool_environment": "restricted"}),
        (A, {"error_code": "error"}),
    ],
)
def test_intervening_barriers_prevent_comparison(store, tag, options):
    insert(store, 1, A)
    insert(store, 2, tag, **options)
    insert(store, 3, B)
    r = report_markers(store)
    assert r["comparable_pairs"] == r["changes"] == 0


def test_overlap_cluster_same_timestamp_break_both_boundaries(store):
    insert(store, 1, A, start=1, end=4)
    insert(store, 2, A, start=5, end=12)
    insert(store, 3, B, start=12, end=13)
    insert(store, 4, B, start=14, end=16)
    insert(store, 5, A, start=17, end=18)
    r = report_markers(store)
    assert r["comparable_pairs"] == r["changes"] == 1
    assert r["items"][0]["time"] == timestamp(18)


def test_conflicting_alias_is_barrier_missing_terminal_completion_is_not_fabricated(
    store,
):
    insert(store, 1, A)
    insert(store, 2, A, canon="two")
    insert(store, 3, B, canon="two", source="import")
    insert(store, 4, B)
    assert report_markers(store)["changes"] == 0
    insert(store, 5, B, canon="end", phase="partial")
    insert(store, 6, A, canon="end", source="import")
    r = report_markers(store)
    assert r["changes"] == r["comparable_pairs"] == 1
    assert r["audited_turns"] == 4


def test_counts_do_not_conflate_missing_unknown_and_zero(store):
    assert report_markers(store) == {
        "audited_turns": 0,
        "present_turns": 0,
        "comparable_pairs": 0,
        "changes": 0,
        "items": [],
    }
    insert(store, 1, None, rollout_audited=False)
    insert(store, 2, None)
    insert(store, 3, B, compaction_config_mixed=True)
    insert(store, 4, B, reported="a")
    insert(store, 5, A, reported="b")
    r = report_markers(store)
    assert (
        r["audited_turns"],
        r["present_turns"],
        r["changes"],
        r["comparable_pairs"],
    ) == (4, 3, 0, 0)
