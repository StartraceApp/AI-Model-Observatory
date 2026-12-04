from datetime import UTC, datetime, timedelta

from amo.capability import append_score, reference
from amo.engine import ingest
from amo.schema import Event
from amo.storage import Store


def observation(index, stamp, model, message, phase="final", historical=False):
    return Event(
        event_id=str(index),
        sequence=index,
        client="chatgpt",
        source="replay",
        conversation_id="thread",
        message_id=message,
        phase=phase,
        observed_at=stamp,
        metadata={"model_slug": model, "historical_dom": historical},
        text="普通的测试文本。" * 24,
        timing={"ttft_ms": 123},
    )


def test_ties_and_history_do_not_create_false_switches(tmp_path):
    store = Store(tmp_path)
    t = datetime.now(UTC)
    ingest(store, observation(1, t, "alpha", "a"))
    ingest(store, observation(2, t, "beta", "b"))
    ingest(
        store, observation(3, t + timedelta(seconds=1), "other", "d", historical=True)
    )
    ingest(store, observation(4, t + timedelta(seconds=2), "alpha", "c"))
    with store.db() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM changes WHERE kind='reported_switch'"
            ).fetchone()[0]
            == 0
        )
    ingest(store, observation(5, t + timedelta(seconds=3), "beta", "e"))
    with store.db() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM changes WHERE kind='reported_switch'"
            ).fetchone()[0]
            == 1
        )


def test_promote_history_then_preserve_interruption_and_prefix(tmp_path):
    store = Store(tmp_path)
    t = datetime.now(UTC)
    ingest(store, observation(1, t, "alpha", "one", historical=True))
    live = ingest(
        store, observation(2, t + timedelta(seconds=1), "alpha", "one", "partial")
    )["record"]
    assert live["phase"] == "partial" and "64" in live["milestones"]
    assert live["observed_at"] == (t + timedelta(seconds=1)).isoformat()
    ingest(store, observation(3, t + timedelta(seconds=2), "alpha", "one", "cancelled"))
    backfill = observation(4, t + timedelta(seconds=3), "alpha", "one", historical=True)
    backfill.text = ""
    backfill.timing.ttft_ms = 987
    result = ingest(store, backfill)["record"]
    assert result["phase"] == "cancelled" and result["timing"]["ttft_ms"] == 123
    assert result["features"]["length_chars"] > 0
    complete = ingest(store, observation(5, t, "alpha", "two"))["record"]
    assert set(complete["prefix_features"]) == {"64", "128"}
    assert all(
        not f["timing"] and not f["tools"] and "semantic" not in f
        for f in complete["prefix_features"].values()
    )


def test_capability_groups_only_use_distinct_validation_seeds(tmp_path):
    store = Store(tmp_path)
    with store.db(True) as db:
        entries = []
        for i, split in enumerate(
            ["train", "acceptance", "validation", "validation", "validation"]
        ):
            entry = {
                "item_id": str(i),
                "split": split,
                "seed": int(i == 4),
                "dimension": "math",
                "difficulty": 2,
                "client": "local",
                "target": "fixture",
                "score": 1,
                "version": 1,
            }
            append_score(store, db, entry)
            entries.append(entry)
        assert "profile" not in entries[0] and "profile" not in entries[1]
        assert entries[3]["repeat"]
        assert len(reference(db, entries[2]["profile"])) == 2
