"""Offline fixed-prompt checks using packaged references and a temporary monitor."""

import json
from datetime import UTC, datetime, timedelta

import pytest

from amo import background, monitor_alerts, same_history, same_name, traceone
from amo import probe_queue as q
from amo.storage import Store, dump

MODEL = "gpt-6.3-astra"
OTHER = "gpt-6.2-sol"


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("AMO_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    store = Store(tmp_path / "db")
    with store.db(True) as db:
        background.configure(db, {"monitor_enabled": True})
    return store


def row(label=0, digit=0, *, outlier=False):
    k = len(same_name._profiles())
    tails, affinity = [0.5] * k, [0.0] * k
    if outlier:
        tails[0] = 0.01
        affinity[0], affinity[1] = -0.1, 0.1
    digits = [0.0] * 10
    digits[digit] = 1.0
    return [label, *tails, *affinity, *digits]


def observe(store, uid, rows, *, model=MODEL, version="v1"):
    with store.db(True) as db:
        job = {"model": model, "id": uid}
        return same_history.observe(store, db, job, version, rows)


def test_packaged_feature_no_raw_answer_in_storage_or_summary(store):
    rank = traceone._bank()[0]["legacy"]["rank"]
    numbers, brands = rank["refs"][rank["labels"].index(OTHER)][:2]
    pairs = list(zip(numbers, brands, strict=True))
    feature = same_name.feature(dump(pairs))
    k = len(same_name._profiles())
    assert len(feature) == 1 + 2 * k + 10
    assert list(same_name._profiles())[feature[0]] == OTHER
    assert all(type(v) in (int, float) for v in feature)
    assert sum(feature[1 + k : -10]) == pytest.approx(0)
    assert sum(feature[-10:]) == pytest.approx(1)
    for invalid in (None, "", "[" * 12000, "x" * 32001, dump(pairs[:-1])):
        assert same_name.feature(invalid) is None

    pairs[0] = (numbers[0], "PrivateBrandMarker")
    marked = same_name.feature(dump(pairs))
    result = observe(store, "first", [marked] * 5)
    assert result["status"] == "baseline"
    with store.db() as db:
        raw = db.execute(
            "SELECT state FROM cursors WHERE id GLOB ?", (same_history.PREFIX + "*",)
        ).fetchone()[0]
        assert "privatebrandmarker" not in raw.lower()
        assert json.loads(raw)["base"] == [marked] * 5
        assert same_history.summaries(db, "v1") == {MODEL: result}
        assert set(result) == {"status", "risk", "baseline", "recent", "baseline_at"}


def test_same_cluster_distribution_and_isolated_vote_require_separate_evidence():
    base = [row()] * 5
    stable = same_name.compare(base, base)
    assert stable["status"] == "stable" and stable["tail"] == 1
    shift = same_name.compare(base, [row(digit=1)] * 5)
    assert shift["status"] == "changed" and shift["risk"] == "distribution"
    assert shift["shifted"] == 0 and shift["tail"] == pytest.approx(2 / 252)
    assert same_name.compare(base, base[:4] + [row(1)])["status"] == "stable"
    single = same_name.compare(base, base[:4] + [row(1, outlier=True)])
    assert single["risk"] == "isolated" and single["shifted"] == 1


def test_early_signal_requires_distinct_consecutive_supported_answers(store):
    from amo import monitor_notify

    base = [row(digit=i) for i in range(5)]
    a, b = [row(1, digit=i, outlier=True) for i in (2, 3)]
    for invalid in (
        [a],
        [a, a],
        [a, None],
        [a, row(1)],
        [a, row(2, outlier=True)],
        [a, row()],
        [None, a, b],
        [a, b, a, b, a],
    ):
        assert not same_name.early_shift(base, invalid)
    for invalid_base in (base[:4], base[:4] + [None], base[:4] + [a], [row(-1)] * 5):
        assert not same_name.early_shift(invalid_base, [a, b])
    assert same_name.early_shift(base, [a, b])
    assert same_name.early_shift(base, [row(), a, b])
    assert same_name.compare(base, [a, b])["status"] == "insufficient"
    observe(store, "ref", base)
    observe(store, "x", [a])
    assert not monitor_alerts.list_alerts(store)
    assert observe(store, "y", [b])["risk"] == "early"
    (alert,) = monitor_alerts.list_alerts(store)
    assert alert["evidence"] == {"model": MODEL, "risk": "early"}
    assert "连续两份" in monitor_notify._body(alert["kind"], alert["evidence"])
    for i in range(3):
        final = observe(store, "rest" + str(i), [row()])
    assert final["status"] == "changed" and final["risk"] == "repeated"
    assert monitor_alerts.list_alerts(store) == [alert]
    observe(store, "normal", base)
    observe(store, "x2", [a])
    observe(store, "y2", [b])
    assert len(monitor_alerts.list_alerts(store)) == 2


def test_early_signal_does_not_cross_versions_or_ignore_disabled_drift(store):
    base = [row(digit=i) for i in range(5)]
    a, b = [row(1, digit=i, outlier=True) for i in (2, 3)]
    observe(store, "ref", base)
    observe(store, "x", [a])
    observe(store, "y", [b], version="v2")
    assert not monitor_alerts.list_alerts(store)
    with store.db(True) as db:
        background.configure(db, {"drift_enabled": False})
    observe(store, "ref-again", base)
    observe(store, "x-new", [a])
    observe(store, "y-new", [b])
    assert not monitor_alerts.list_alerts(store)


def test_four_valid_answers_still_require_five_attempts_on_each_side(store):
    four = [row()] * 4
    valid = four + [None]
    bad = four[:3] + [None, [0]]
    for a, b in ((four, valid), (valid, four), (bad, valid), (valid, bad)):
        assert same_name.compare(a, b)["status"] == "insufficient"
    assert observe(store, "bad", bad)["status"] == "insufficient"
    base = observe(store, "base", valid)
    assert base["status"] == "baseline" and base["baseline"] == 4
    assert observe(store, "again", valid)["status"] == "stable"


def test_partial_jobs_do_not_mix_with_fresh_checks_or_other_models(store, tmp_path):
    cli = tmp_path / "fixture"
    assert same_history.protocol(cli) is None
    cli.write_bytes(b"v1")
    version = same_history.protocol(cli)
    assert version
    first = observe(store, "a", [row(1)], version=version)
    assert first["collected"] == 1
    assert observe(store, "a", [row(1)], version=version) == first
    base = observe(store, "full", [row()] * 5, version=version)
    assert base["status"] == "baseline"
    for i in range(5):
        result = observe(store, str(i), [row()], version=version)
        if i < 4:
            assert result["collected"] == i + 1
    assert result["status"] == "stable"
    other = observe(store, "b", [row(1)] * 5, model=OTHER, version=version)
    assert other["status"] == "baseline"
    cli.write_bytes(b"updated")
    updated = same_history.protocol(cli)
    assert updated and updated != version
    with store.db() as db:
        assert same_history.summaries(db, version) == {MODEL: result, OTHER: other}
        assert same_history.summaries(db, updated) == {}
    assert observe(store, "c", [row(1)] * 5, version=updated)["status"] == "baseline"
    assert not monitor_alerts.list_alerts(store)


def test_expiry_and_monitor_restart_require_a_fresh_baseline(store, monkeypatch):
    with store.db(True) as db:
        background.configure(db, {"retention_days": 7})
    expired = (datetime.now(UTC) - timedelta(days=8)).isoformat()
    with monkeypatch.context() as patch:
        patch.setattr(same_history, "now", lambda: expired)
        assert observe(store, "old", [row()] * 5)["baseline_at"] == expired
    with store.db() as db:
        assert same_history.summaries(db, "v1") == {}
    assert observe(store, "fresh", [row(1)] * 5)["status"] == "baseline"
    with store.db(True) as db:
        background.configure(db, {"monitor_enabled": False})
        background.configure(db, {"monitor_enabled": True})
        assert same_history.summaries(db, "v1") == {}
    assert observe(store, "restart", [row()] * 5)["status"] == "baseline"
    assert not monitor_alerts.list_alerts(store)


def test_only_sustained_changes_notify_once_until_stable(store):
    base = [row()] * 5
    repeated = [row(1)] * 2 + base[:3]
    observe(store, "base", base)
    one = observe(store, "one", [row(1, outlier=True)] + base[:4])
    assert one["risk"] == "isolated" and not monitor_alerts.list_alerts(store)
    assert observe(store, "first", repeated)["risk"] == "repeated"
    observe(store, "invalid", [None] * 5)
    observe(store, "still", repeated)
    (alert,) = monitor_alerts.list_alerts(store)
    assert alert["kind"] == "same_name_change" and alert["source"] == "fixed_probe"
    assert alert["evidence"] == {"model": MODEL, "risk": "repeated"}
    assert alert["delivery_status"] == "pending"
    observe(store, "stable", base)
    observe(store, "second", [row(digit=1)] * 5)
    with store.db() as db:
        epoch = q.setting(db, "monitor_since")
    notices = monitor_alerts.pending_notifications(store, epoch)
    assert sorted(a["evidence"]["risk"] for a in notices) == [
        "distribution",
        "repeated",
    ]
    assert not monitor_alerts.pending_notifications(store, epoch)


def test_muted_change_is_auditable_and_not_replayed_on_unmute(store):
    with store.db(True) as db:
        background.configure(db, {"reminders_enabled": False})
        epoch = q.setting(db, "monitor_since")
    observe(store, "base", [row()] * 5)
    observe(store, "muted", [row(1)] * 5)
    (alert,) = monitor_alerts.list_alerts(store)
    assert alert["delivery_status"] == "muted"
    with store.db(True) as db:
        background.configure(db, {"reminders_enabled": True})
    observe(store, "same", [row(1)] * 5)
    assert not monitor_alerts.pending_notifications(store, epoch)
    assert monitor_alerts.list_alerts(store) == [alert]
