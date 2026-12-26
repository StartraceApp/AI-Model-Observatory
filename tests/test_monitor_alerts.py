import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest

from amo import monitor_alerts as alerts
from amo.rollout_behavior import STRUCTURE
from amo.storage import Store, dump

END = datetime(2026, 12, 7, tzinfo=UTC)
SINCE = END - timedelta(days=7)
NOW = END + timedelta(hours=2)
BASE = {
    "background_main": True,
    "rollout_audited": True,
    "configured_model": "config",
    "reasoning_effort": "high",
    "client_version": "v.1",
}


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(alerts, "now", lambda: NOW.isoformat())
    store = Store(tmp_path / "isolated")
    with store.db(True) as db:
        db.executemany(
            "INSERT INTO settings VALUES (?,?)",
            [("monitor_enabled", "true"), ("monitor_since", dump(SINCE.isoformat()))],
        )
    return store


def add(
    store,
    key,
    at,
    *,
    model=None,
    metadata=None,
    client="codex",
    source="live",
    phase="final",
    features=None,
    turn=None,
    thread="thread",
    profile="profile",
    start=None,
):
    r = {
        "training_message": turn or "turn-" + key,
        "training_thread": thread,
        "reported_model": model,
        "timing": {"started_at": (start or at).isoformat()},
        "metadata": BASE | (metadata or {}),
        "features": features or {},
    }
    with store.db(True) as db:
        db.execute(
            """INSERT INTO replies(id,client,source,conversation_id,message_id,observed_at,updated_at,sequence,phase,profile,record,raw)
                 VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                key,
                client,
                source,
                thread,
                key,
                at.isoformat(),
                at.isoformat(),
                1,
                phase,
                profile,
                dump(r),
                "PRIVATE-RAW",
            ),
        )


def event(store, key, kind, detail):
    with store.db(True) as db:
        db.execute(
            "INSERT INTO changes(reply_id,observed_at,kind,evidence) SELECT id,updated_at,?,? FROM replies WHERE id=?",
            (kind, dump(detail), key),
        )


def test_explicit_supported_future_only_and_one_per_rerouted_turn(store):
    rer = {
        "reroute_count": 1,
        "requested_model_slug": "alpha",
        "resolved_model_slug": "beta",
    }
    for key, extra in (
        ("past", {"start": SINCE - timedelta(seconds=1)}),
        ("web", {"client": "chatgpt"}),
        ("imp", {"source": "import"}),
        ("mock", {"source": "replay"}),
        ("controlled", {"source": "controlled"}),
        ("partial", {"phase": "partial"}),
        ("leg", {"metadata": rer | {"background_main": False}}),
        ("child", {"metadata": rer | {"rollout_audited": False}}),
    ):
        add(store, key, SINCE, **({"metadata": rer} | extra))
    add(store, "a", END, model="alpha", thread="known")
    add(
        store,
        "b",
        END + timedelta(seconds=2),
        model="beta",
        metadata=rer,
        thread="known",
    )
    event(store, "b", "reported_switch", {"from": "alpha", "to": "beta"})
    add(store, "c", END + timedelta(seconds=3), model="gamma", thread="known")
    event(store, "c", "reported_switch", {"from": "beta", "to": "gamma"})
    add(
        store,
        "ignored",
        END,
        metadata={
            "rollout_signals": [{"value": "PRIVATE"}],
            "compaction_config_tag": "a" * 32,
        },
    )
    batch = alerts.update_alerts(store, SINCE)
    assert [v["kind"] for v in batch] == ["reported_switch", "reported_reroute"]
    assert batch[0]["evidence"]["to_model"] == "gamma"
    assert batch[1]["evidence"]["reroute_count"] == 1
    assert alerts.update_alerts(store, SINCE) == []
    assert alerts.list_alerts(store) == batch and "PRIVATE" not in dump(batch)
    with store.db(True) as db:
        db.execute("DELETE FROM replies WHERE id='b'")
    assert alerts.list_alerts(store) == [] and alerts.update_alerts(store, SINCE) == []


def test_reported_switch_requires_the_immediate_previous_live_turn_to_be_trusted(store):
    add(store, "earlier-background", END, model="alpha")
    add(
        store,
        "ordinary-live",
        END + timedelta(seconds=1),
        model="alpha",
        metadata={"background_main": False},
    )
    add(store, "later-background", END + timedelta(seconds=2), model="beta")
    event(store, "later-background", "reported_switch", {"from": "alpha", "to": "beta"})
    assert alerts.update_alerts(store, SINCE) == []
    assert alerts.list_alerts(store) == []


@pytest.mark.parametrize(
    "boundary",
    [
        "missing",
        "conflict",
        "prior_conflict",
        "quarantine",
        "mixed",
        "error",
        "branch",
        "alias_case",
        "overlap",
        "epoch",
        "duplicate",
        "tied",
        "prior_tie",
        "prior_body",
        "body",
        "valid",
    ],
)
def test_a_switch_needs_two_adjacent_independent_reports(store, boundary):
    from amo.engine import refresh_thread

    before = "gpt-6.2-astra"
    after = before.upper() if boundary == "alias_case" else "gpt-6.2-sol"
    add(
        store,
        "a",
        END,
        model=before,
        start=SINCE - timedelta(minutes=1) if boundary == "epoch" else None,
    )
    if boundary == "missing":
        add(store, "gap", END + timedelta(seconds=1))
    at = END + timedelta(seconds=2)
    add(
        store,
        "b",
        at,
        model=after,
        turn="turn-a" if boundary == "duplicate" else None,
        start=END if boundary == "overlap" else None,
    )
    if boundary in ("tied", "prior_tie"):
        add(store, "tie", at if boundary == "tied" else END)
    with store.db(True) as db:
        if boundary == "quarantine":
            db.execute("UPDATE replies SET review='quarantined' WHERE id='a'")
        fields = {
            "conflict": ("b", "$.routing_conflict", True),
            "prior_conflict": ("a", "$.routing_conflict", True),
            "mixed": ("b", "$.metadata.mixed_configuration", True),
            "error": ("a", "$.metadata.error_code", "failed"),
            "branch": ("a", "$.metadata.branched_history", True),
            "prior_body": ("a", "$.response_model", after),
            "body": ("b", "$.response_model", before),
        }
        if boundary in fields:
            key, path, value = fields[boundary]
            db.execute(
                "UPDATE replies SET record=json_set(record,?,?) WHERE id=?",
                (path, value, key),
            )
        refresh_thread(db, "thread")
    batch = alerts.update_alerts(store, SINCE)
    assert [x["kind"] for x in batch] == (
        ["reported_switch"] if boundary == "valid" else []
    )
    assert alerts.update_alerts(store, SINCE) == []


def test_classifier_requires_actual_supported_alert_and_frozen_reference(store):
    add(
        store,
        "ref",
        SINCE - timedelta(days=1),
        thread="reference",
        metadata={"background_main": False},
    )
    payload = {
        "kind": "suspected_routing_change",
        "candidate": "B",
        "status": "suspected",
        "scheme": "A",
        "classifier_version": "frozen",
        "support_n": 5,
        "reference_n": 24,
        "e_value": 161.5,
        "threshold": 80.0,
    }
    add(store, "s", END, model="A")
    event(store, "s", "drift", payload | {"private": "PRIVATE"})
    add(store, "other", END, model="A")
    event(store, "other", "drift", payload | {"e_value": 2})
    add(store, "missing", END)
    event(store, "missing", "drift", payload)
    new = alerts.update_alerts(store, SINCE.isoformat())
    assert (
        len(new) == 1
        and new[0]["kind"] == "suspected_routing_change"
        and "PRIVATE" not in dump(new)
    )
    with store.db(True) as db:
        db.execute("DELETE FROM replies WHERE id='ref'")
    assert not alerts.list_alerts(store) and not alerts.update_alerts(store, SINCE)


def test_outbox_survives_restart_expires_retries_and_ignores_stale_owner(
    store, monkeypatch
):
    add(store, "r", END, metadata={"reroute_count": 2})
    (row,) = alerts.update_alerts(store, SINCE)
    uid = row["id"]
    restarted = Store(store.root)
    with ThreadPoolExecutor(max_workers=2) as pool:
        attempts = list(
            pool.map(lambda _: alerts.pending_notifications(restarted, SINCE), range(2))
        )
    claims = [x for group in attempts for x in group]
    assert len(claims) == 1 and claims[0]["id"] == uid
    first = claims[0]["delivery_token"]
    when = NOW + timedelta(minutes=3)
    monkeypatch.setattr(alerts, "now", lambda: when.isoformat())
    (second,) = alerts.pending_notifications(store, SINCE)
    assert not alerts.mark_delivery(store, uid, True, token=first)
    assert alerts.mark_delivery(
        store, uid, False, "private-error-message", token=second["delivery_token"]
    )
    assert not alerts.pending_notifications(store, SINCE)
    when += timedelta(hours=1)
    (third,) = alerts.pending_notifications(store, SINCE)
    assert alerts.mark_delivery(store, uid, True, token=third["delivery_token"])
    assert not alerts.pending_notifications(store, SINCE)
    assert alerts.list_alerts(store)[0]["delivery_status"] == "delivered"


def test_mute_persists_keeps_evidence_and_never_replays_old_alerts(store, monkeypatch):
    from amo.background import configure

    with store.db() as db:
        original = store.settings(db)
        assert original["reminders_enabled"] is True
    for key in ("queued", "leased", "retry"):
        add(store, key, END, metadata={"reroute_count": 1})
    assert len(alerts.update_alerts(store, SINCE)) == 3
    leased, retry = alerts.pending_notifications(store, SINCE, limit=2)
    assert alerts.mark_delivery(
        store, retry["id"], False, token=retry["delivery_token"]
    )
    with store.db(True) as db:
        configure(db, {"reminders_enabled": False})
    assert not alerts.mark_delivery(
        store, leased["id"], True, token=leased["delivery_token"]
    )
    store = Store(store.root)
    with store.db() as db:
        assert store.settings(db) == original | {"reminders_enabled": False}
    add(store, "quiet", END + timedelta(minutes=1), metadata={"reroute_count": 1})
    assert len(alerts.update_alerts(store, SINCE)) == 1
    rows = alerts.list_alerts(store)
    assert len(rows) == 4 and {row["delivery_status"] for row in rows} == {"muted"}
    assert not alerts.pending_notifications(store, SINCE)
    resume = (END + timedelta(seconds=90)).isoformat()
    monkeypatch.setattr("amo.background.now", lambda: resume)
    with store.db(True) as db:
        configure(db, {"reminders_enabled": True})
        assert store.settings(db) == original
    assert not alerts.update_alerts(store, SINCE)
    assert not alerts.pending_notifications(store, SINCE)
    add(store, "late", END + timedelta(seconds=75), metadata={"reroute_count": 1})
    (late,) = alerts.update_alerts(store, SINCE)
    assert late["delivery_status"] == "muted"
    add(store, "new", END + timedelta(minutes=2), metadata={"reroute_count": 1})
    (new,) = alerts.update_alerts(store, SINCE)
    (pending,) = alerts.pending_notifications(store, SINCE)
    assert pending["id"] == new["id"]


def test_desktop_mute_keeps_reply_hints_and_never_redelivers(store, monkeypatch):
    from contextlib import ExitStack
    from uuid import uuid4

    from amo.background import configure
    from amo.monitor_policy import ReadOnlyIndex
    from amo.reply_compare import previous_warning

    thread = str(uuid4())
    cid = store.key("codex", "live", store.key(thread))

    def warning():
        with ExitStack() as stack:
            index = ReadOnlyIndex(stack, store.root)
            return previous_warning(index, thread, "current", NOW.isoformat())

    add(store, "leased", END, metadata={"reroute_count": 1}, thread=cid)
    alerts.update_alerts(store, SINCE)
    (leased,) = alerts.pending_notifications(store, SINCE)
    with store.db(True) as db:
        configure(db, {"desktop_reminders": False})
    assert not alerts.mark_delivery(
        store, leased["id"], True, token=leased["delivery_token"]
    )
    assert warning() == "reported_reroute"
    add(
        store,
        "quiet",
        END + timedelta(seconds=10),
        metadata={"reroute_count": 1},
        thread=cid,
    )
    alerts.update_alerts(store, SINCE)
    assert not alerts.pending_notifications(store, SINCE)
    assert warning() == "reported_reroute"

    resume = (END + timedelta(seconds=30)).isoformat()
    monkeypatch.setattr("amo.background.now", lambda: resume)
    with store.db(True) as db:
        configure(db, {"desktop_reminders": True})
    add(
        store,
        "late",
        END + timedelta(seconds=20),
        metadata={"reroute_count": 1},
        thread=cid,
    )
    alerts.update_alerts(store, SINCE)
    assert not alerts.pending_notifications(store, SINCE)
    assert warning() == "reported_reroute"
    add(
        store,
        "next",
        END + timedelta(seconds=40),
        metadata={"reroute_count": 1},
        thread=cid,
    )
    (fresh,) = alerts.update_alerts(store, SINCE)
    (pending,) = alerts.pending_notifications(store, SINCE)
    assert fresh["id"] == pending["id"]
    assert len(alerts.list_alerts(store)) == 4


def test_reply_mute_retains_desktop_queue_and_mute_preferences(store, monkeypatch):
    from contextlib import ExitStack

    from amo.background import configure
    from amo.monitor_policy import ReadOnlyIndex
    from amo.reply_compare import catalog_hint

    def hints():
        with ExitStack() as stack:
            return catalog_hint(ReadOnlyIndex(stack, store.root), NOW.isoformat())

    def publish(name, seconds):
        with store.db(True) as db:
            return alerts._save(
                store,
                db,
                "gray_catalog_added",
                name,
                (END + timedelta(seconds=seconds)).isoformat(),
                "model_catalog",
                {"model": name},
                [],
                None,
                SINCE,
            )

    with store.db(True) as db:
        configure(db, {"reply_reminders": False})
    first = publish("earlier", 1)
    assert not hints()
    monkeypatch.setattr(
        "amo.background.now", lambda: (END + timedelta(seconds=15)).isoformat()
    )
    with store.db(True) as db:
        configure(db, {"reply_reminders": True})
    late = publish("late", 10)
    assert not hints()
    assert [row["id"] for row in alerts.pending_notifications(store, SINCE)] == [
        first["id"],
        late["id"],
    ]
    with store.db(True) as db:
        configure(db, {"desktop_reminders": False})
        configure(db, {"reminders_enabled": False})
    publish("silent", 20)
    assert not hints()
    monkeypatch.setattr(
        "amo.background.now", lambda: (END + timedelta(seconds=30)).isoformat()
    )
    with store.db(True) as db:
        configure(db, {"reminders_enabled": True})
        flags = store.settings(db)
        assert not flags["desktop_reminders"] and flags["reply_reminders"]
    publish("latest", 40)
    assert not alerts.pending_notifications(store, SINCE)
    assert hints() == ["新灰测 latest"]
    assert len(alerts.list_alerts(store)) == 4


def _panel(store, *, untrusted=False):
    for w in (0, 1):
        for i in range(18):
            at = END - timedelta(weeks=2 - w) + timedelta(hours=i + 1)
            key = f"{w}-{i}"
            structure = {s: float(1 + 10 * w) for s in STRUCTURE}
            add(
                store,
                key,
                at,
                thread="private-thread-" + key,
                source="live" if w else "import",
                metadata={
                    "background_main": w == 1 and not (untrusted and i == 0),
                    "rollout_tool_context": "0" * 32,
                    "service_tier": "standard",
                },
                features={
                    "version": "1",
                    "task": "task",
                    "language": "en",
                    "input_chars": 100,
                    "usable_tokens": 80,
                    "behavior": structure,
                },
            )


def test_weekly_without_reported_or_classifier_and_deleted_support(store):
    _panel(store)
    (row,) = alerts.update_alerts(store, SINCE)
    assert row["kind"] == "difference_observed"
    assert (
        row["evidence"]["flagged_groups"] == 1
        and row["evidence"]["groups"][0]["used_per_week"] == 18
    )
    assert not alerts.update_alerts(store, SINCE)
    assert "private-thread" not in json.dumps(row)
    with store.db(True) as db:
        db.execute("DELETE FROM replies WHERE id='0-3'")
    assert not alerts.list_alerts(store) and not alerts.update_alerts(store, SINCE)


def test_untrusted_recent_group_does_not_trigger(store):
    _panel(store, untrusted=True)
    assert not alerts.update_alerts(store, SINCE) and not alerts.list_alerts(store)


def test_paused_module_suppresses_generation_and_dispatch(store):
    add(store, "r", END, metadata={"reroute_count": 1})
    with store.db(True) as db:
        db.execute("INSERT INTO settings VALUES ('rollouts_enabled','false')")
    assert not alerts.update_alerts(store, SINCE)
    with store.db(True) as db:
        db.execute("UPDATE settings SET value='true' WHERE name='rollouts_enabled'")
    assert alerts.update_alerts(store, SINCE)
    with store.db(True) as db:
        db.execute("UPDATE settings SET value='false' WHERE name='rollouts_enabled'")
    assert not alerts.pending_notifications(store, SINCE)


@pytest.mark.parametrize(
    "setting,value",
    [
        ("monitor_enabled", False),
        ("capture_enabled", False),
        ("codex_enabled", False),
        ("features_enabled", False),
        ("save_raw", True),
        ("store_vectors", True),
        ("monitor_since", (SINCE + timedelta(seconds=1)).isoformat()),
    ],
)
def test_changed_monitor_policy_and_old_epoch_fail_closed(store, setting, value):
    add(store, "item", END, metadata={"reroute_count": 1})
    assert len(alerts.update_alerts(store, SINCE)) == 1
    (claimed,) = alerts.pending_notifications(store, SINCE)
    with store.db(True) as db:
        db.execute(
            "INSERT OR REPLACE INTO settings VALUES (?,?)", (setting, dump(value))
        )
    add(store, "later", END + timedelta(seconds=1), metadata={"reroute_count": 1})
    assert alerts.update_alerts(store, SINCE) == []
    assert alerts.pending_notifications(store, SINCE) == []
    assert not alerts.mark_delivery(
        store, claimed["id"], True, token=claimed["delivery_token"]
    )


def test_pause_drift_while_explicit_reporting_continues(store):
    _panel(store)
    add(store, "explicit", END, metadata={"reroute_count": 1})
    with store.db(True) as db:
        db.execute("INSERT INTO settings VALUES ('drift_enabled','false')")
    assert [r["kind"] for r in alerts.update_alerts(store, SINCE)] == [
        "reported_reroute"
    ]
    with store.db(True) as db:
        db.execute("UPDATE settings SET value='true' WHERE name='drift_enabled'")
    assert [r["kind"] for r in alerts.update_alerts(store, SINCE)] == [
        "difference_observed"
    ]
    with store.db(True) as db:
        db.execute("UPDATE settings SET value='false' WHERE name='drift_enabled'")
    assert [r["kind"] for r in alerts.pending_notifications(store, SINCE)] == [
        "reported_reroute"
    ]
