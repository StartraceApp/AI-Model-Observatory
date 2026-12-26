"""Isolated model notices. Only fabricated rows and a stubbed Windows sender."""

from contextlib import ExitStack
from datetime import UTC, datetime, timedelta

import pytest

from amo import monitor_alerts as alerts
from amo import monitor_catalog
from amo import monitor_notify as toast
from amo import monitor_signals as signals
from amo.monitor_policy import ReadOnlyIndex
from amo.storage import Store, dump

START = datetime(2026, 10, 1, tzinfo=UTC)
THREAD = "00000000-0000-0000-0000-000000000030"
TERMS = "0" * 64
KIND = "suspected_fingerprint_mismatch"


def voice(n):
    return {"id": TERMS, "values": [1.0, float(n), -0.2]}


def sample(n):
    return {
        "method": "style_ensemble",
        "pool": "controlled_reference",
        "version": "stable",
        "candidate_shares": {
            "alpha": 0.06,
            "beta": 0.73 + int(n) * 0.01,
            "gamma": 0.21 - int(n) * 0.01,
        },
    }


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    monkeypatch.setattr(alerts, "now", lambda: (START + timedelta(hours=1)).isoformat())
    store = Store(tmp_path / "isolated")
    with store.db(True) as db:
        db.executemany(
            "INSERT INTO settings VALUES (?,?)",
            [("monitor_enabled", "true"), ("monitor_since", dump(START.isoformat()))],
        )
    monkeypatch.setattr(signals, "_reference_path", lambda index: tmp_path / "fixture")
    monkeypatch.setattr(
        signals,
        "_snapshot_for_reply",
        lambda *_: (
            {},
            {
                "ensemble": {"terms": {"id": TERMS}},
                "artifact_sha256": "fake",
                "source_version": "stable",
                "labels": ["alpha", "beta", "gamma"],
            },
        ),
    )
    calls = []

    def match(index, key):
        # Scoring never owns a writer lock.
        assert not index.db.in_transaction
        calls.append(key)
        return sample(key)

    monkeypatch.setattr(signals, "match_stored", match)
    return store, calls


def seed(
    store,
    n,
    *,
    request="alpha",
    configured="alpha",
    reported=None,
    thread=THREAD,
    meta=None,
    phase="final",
    features=None,
    **record,
):
    start = START + timedelta(minutes=n)
    end = start + timedelta(seconds=15)
    chat = store.key("codex", "live", store.key(thread))
    r = {
        "phase": phase,
        "training_message": "turn-" + str(n),
        "family_id": "family-" + str(n),
        "timing": {"started_at": start.isoformat()},
        "metadata": {
            "configured_model": configured,
            "requested_model_slug": request,
            "background_main": True,
            "rollout_audited": True,
            "reasoning_effort": "medium",
            "client_version": "0.1",
        }
        | (meta or {}),
        "reported_model": reported,
        "features": {"usable_tokens": 160, "style_evidence": voice(n)}
        | (features or {}),
        "requested_models": [request] if request else [],
        "conflicts": [],
    } | record
    with store.db(True) as db:
        db.execute(
            """INSERT INTO replies(id,client,source,conversation_id,message_id,observed_at,updated_at,sequence,phase,profile,record,raw)
        VALUES(?,'codex','live',?,?,?,?,?,?,?,?,?)""",
            (
                str(n),
                chat,
                str(n),
                start.isoformat(),
                end.isoformat(),
                1,
                phase,
                "test",
                dump(r),
                "PRIVATE RAW",
            ),
        )
    return r


def test_backend_change_and_return_need_no_behavior_or_new_requests(isolated):
    from amo import background, probe_queue, reply_compare
    from amo.engine import without_monitor_footer
    from amo.reply_snapshot import format_snapshot

    store, calls = isolated
    with store.db(True) as db:
        signals.prime_trend(db, START.isoformat(), signals.BACKEND_CURSOR)
        background.configure(
            db,
            {
                "drift_enabled": False,
                "inference_enabled": False,
                "rollouts_enabled": False,
            },
        )
    a, b = "b" * 32, "7" * 32
    for n, value in enumerate((a, a, b, None, a, b), 1):
        seed(store, n, response_model="alpha", system_fingerprint=value)
    results = alerts.update_alerts(store, START)
    assert [v["kind"] for v in results] == [signals.BACKEND_CHANGE] * 3
    assert [v["evidence"]["returning"] for v in results] == [False, True, True]
    assert [v["evidence"]["from_fingerprint"] for v in results] == [a, b, a]
    assert [v["evidence"]["to_fingerprint"] for v in results] == [b, a, b]
    assert not calls and "PRIVATE" not in dump(results)
    assert not alerts.update_alerts(Store(store.root), START)
    assert len(alerts.pending_notifications(store, START)) == 3
    assert not alerts.pending_notifications(store, START)
    assert "之前见过" in toast._body(results[1]["kind"], results[1]["evidence"])
    assert b not in toast._body(results[0]["kind"], results[0]["evidence"])
    with store.db() as db:
        assert not probe_queue.jobs(db)
        assert probe_queue.options(db)["used"] == 0
    with ExitStack() as stack:
        index = ReadOnlyIndex(stack, store.root)
        previous = reply_compare.previous_warning(
            index, THREAD, "7", (START + timedelta(minutes=7)).isoformat()
        )
        assert previous == signals.BACKEND_CHANGE
        result = {
            "show_comparison": True,
            "detail_url": "http://127.0.0.1:18765/#reply/" + "c" * 32,
            "model_summary": {"source": "reported"},
            "configured_model": "alpha",
            "response_model": "alpha",
            "previous_warning": previous,
        }
        line = format_snapshot(result)
        assert "提示 上条后端指纹变化" in line and "⚠" not in line
        assert without_monitor_footer("text\n" + line, "c" * 32) == "text"
        assert "上条后端" not in format_snapshot(result | {"response_model": "beta"})
    with store.db(True) as db:
        db.execute("DELETE FROM replies WHERE id='5'")
    assert len(alerts.list_alerts(store)) == 1
    assert not alerts.update_alerts(store, START)


@pytest.mark.parametrize(
    "change",
    [
        {"system_fingerprint": None},
        {"system_fingerprint": "bad id"},
        {"response_model": None},
        {"reported_models": ["b", "c"]},
        {"response_header_model": "beta"},
        {"request": None},
        {"request": "beta"},
        {"configured": "beta"},
        {"routing_conflict": True},
        {"fingerprint_conflict": True},
        {"training_message": "turn-1"},
        {"meta": {"mixed_configuration": True}},
        {"meta": {"error_code": "error"}},
        {"meta": {"reroute_count": 1}},
        {"meta": {"background_main": False}},
        {"meta": {"rollout_audited": False}},
        {"thread": "other"},
        {"phase": "partial"},
    ],
)
def test_backend_alert_rejects_ambiguous_comparisons(isolated, change):
    store, _ = isolated
    with store.db(True) as db:
        signals.prime_trend(db, START.isoformat(), signals.BACKEND_CURSOR)
    seed(store, 1, response_model="alpha", system_fingerprint="fp_old")
    seed(
        store,
        2,
        **({"response_model": "alpha", "system_fingerprint": "fp_new"} | change),
    )
    assert not any(
        item["kind"] == signals.BACKEND_CHANGE
        for item in alerts.update_alerts(store, START)
    )


def test_backend_alert_is_quiet_on_upgrade_and_receipt_restart(isolated, monkeypatch):
    from amo import background

    store, _ = isolated

    def observed(n):
        seed(store, n, response_header_model="alpha", system_fingerprint=f"fp_test{n}")

    def now(n):
        monkeypatch.setattr(
            alerts, "now", lambda: (START + timedelta(minutes=n)).isoformat()
        )
        monkeypatch.setattr(background, "now", alerts.now)

    def update(n):
        now(n)
        return [
            v
            for v in alerts.update_alerts(store, START)
            if v["kind"] == signals.BACKEND_CHANGE
        ]

    observed(1)
    observed(2)
    assert not update(3) and not update(4)
    observed(5)
    assert not update(6)
    observed(7)
    assert len(update(8)) == 1
    with store.db(True) as db:
        background.configure(db, {"receipts_enabled": False})
    observed(9)
    assert not update(10)
    with store.db(True) as db:
        background.configure(db, {"receipts_enabled": True})
    observed(11)
    assert not update(12)
    observed(13)
    assert len(update(14)) == 1


@pytest.mark.parametrize(
    ("case", "backed"),
    [("agree", True), ("one_channel", False), ("mixed_basis", None), ("reused", None)],
)
def test_detail_crosscheck_reads_the_same_three_turns_only(
    isolated, monkeypatch, case, backed
):
    from contextlib import closing

    from fastapi.testclient import TestClient

    from amo import multiturn, review_panel
    from amo.api import create_app
    from amo.fingerprint_trend import TRIO
    from amo.multiturn import distribution, profile

    store, _ = isolated
    target, leader = TRIO[2], TRIO[0]
    labels = [*TRIO, *(f"other-{i}" for i in range(31))]
    catalog = {
        "id": profile()["reference"],
        "labels": labels,
        "auxiliary": {"labels": labels, "version": 1, "weight": 0.4},
    }
    artifact = {
        "source_version": "stable",
        "labels": list(TRIO),
        "artifact_sha256": "three-turn-" + case,
        "ensemble": {"terms": {"id": TERMS}, "catalog": catalog},
    }
    for module in (multiturn, review_panel):
        monkeypatch.setattr(module, "_reference_path", lambda _: store.root)
        monkeypatch.setattr(module, "_load_snapshot", lambda _: ({}, artifact))
    monkeypatch.setattr(signals, "_snapshot_for_reply", lambda *_: ({}, artifact))

    def scores(index, key):
        p = 0.8 + int(key) * 0.01
        return sample(key) | {
            "candidate_shares": dict(zip(TRIO, [p, 0.01, 0.99 - p], strict=True)),
            "catalog_shares": distribution(dict.fromkeys(labels, 0) | {leader: 10.0}),
        }

    monkeypatch.setattr(signals, "match_stored", scores)
    monkeypatch.setattr("amo.reply_similarity.match_stored", scores)
    for n in range(1, 4):
        ev = {
            "id": catalog["id"],
            "ranking": "uniform-v1",
            "values": [9 + n] + [0] * 33,
            "auxiliary": [10 + n] + [0] * 33,
        }
        if case == "one_channel" and n == 2:
            ev["auxiliary"][0] = -1
        seed(
            store,
            n,
            request=target,
            configured=target,
            client="codex",
            phase="final",
            conflicts=[],
            inference={},
            response_model=None if case == "mixed_basis" and n == 2 else target,
            features={
                "catalog_evidence": ev,
                "style_evidence": voice(1 if case == "reused" else n),
            },
        )
    origin = "http://127.0.0.1:18765"
    with closing(TestClient(create_app(store, 18765), base_url=origin)) as client:
        client.headers["authorization"] = "Bearer " + store.pair(
            store.pairing(), origin
        )
        detail = client.get("/api/records/3").json()
    panel = detail["multi_check"]
    assert panel["consensus"] == leader and panel["review_suggested"]
    assert panel.get("review_backed") is backed
    assert len(detail["catalog_shares"]) == 34 and "scores" not in panel
    assert not alerts.list_alerts(store)


def test_single_authoritative_mismatch_is_not_a_second_switch(isolated):
    store, _ = isolated
    seed(store, 1, reported="alpha")
    seed(store, 2, reported="beta")
    with store.db(True) as db:
        db.execute(
            "INSERT INTO changes(reply_id,observed_at,kind,evidence) VALUES ('2',?,'reported_switch',?)",
            (START.isoformat(), dump({"from": "alpha", "to": "beta"})),
        )
    (row,) = alerts.update_alerts(store, START)
    assert row["kind"] == "reported_mismatch" and row["source"] == "codex_event"
    assert (
        row["evidence"]["reported"] == "beta"
        and row["evidence"]["requested"] == "alpha"
    )
    assert not alerts.update_alerts(Store(store.root), START)
    with store.db(True) as db:
        db.execute("DELETE FROM replies WHERE id='2'")
    assert not alerts.list_alerts(store)


@pytest.mark.parametrize(
    ("args", "kind", "basis", "name"),
    [
        (
            {"request": None, "meta": {"model_slug": "beta"}, "reported": "beta"},
            "reported_mismatch",
            "configured",
            "reported",
        ),
        (
            {"request": None, "response_header_model": "beta", "reported": "beta"},
            "reported_mismatch",
            "configured",
            "reported",
        ),
        (
            {"response_model": "beta", "reported": "beta"},
            "reported_mismatch",
            "requested",
            "reported",
        ),
        (
            {"request": None, "response_model": "beta"},
            "response_mismatch",
            "configured",
            "response_model",
        ),
        (
            {"request": "alpha", "configured": "beta", "response_model": "beta"},
            "response_mismatch",
            "requested",
            "response_model",
        ),
    ],
)
def test_configuration_fallback_and_body_provenance(isolated, args, kind, basis, name):
    store, _ = isolated
    seed(store, 1, **args)
    (alert,) = alerts.update_alerts(store, START)
    evidence = alert["evidence"]
    assert alert["kind"] == kind and evidence["basis"] == basis
    assert evidence["requested"] == "alpha" and evidence[name] == "beta"
    assert ("reported" in evidence) == (name == "reported")
    assert not alerts.update_alerts(store, START)


@pytest.mark.parametrize(
    "args",
    [
        {"reported": "beta", "response_model": "gamma"},
        {"reported": "beta", "meta": {"model_slug": "other"}},
        {"response_model": "beta", "routing_conflict": True},
        {"reported": "beta", "routing_conflict": True},
        {"response_model": "beta", "requested_models": ["alpha", "gamma"]},
        {"response_model": "alpha", "configured": "beta"},
        {"request": None, "configured": "beta", "response_model": "beta"},
        {"response_model": "ghp_PRIVATE"},
    ],
)
def test_no_body_alert_on_conflict_or_matching_request(isolated, args):
    store, _ = isolated
    seed(store, 1, **args)
    assert not alerts.update_alerts(store, START)


@pytest.mark.parametrize(
    "bad",
    [
        {"reported_models": ["beta", "gamma"]},
        {"requested_models": ["alpha", "other"]},
        {"conflicts": ["conflict"]},
        {"meta": {"mixed_configuration": True}},
        {"meta": {"background_main": False}},
        {"meta": {"rollout_audited": False}},
        {"meta": {"assisted": True}},
        {"request": "sk-private"},
        {"phase": "partial"},
        {"request": None},
        {"request": "BETA"},
    ],
)
def test_ambiguous_or_untrusted_mismatch_cannot_warn(isolated, bad):
    store, _ = isolated
    seed(store, 1, reported="beta", **bad)
    assert not alerts.update_alerts(store, START)


def test_gray_needs_model_specific_marker_and_is_once_per_model(isolated, monkeypatch):
    store, _ = isolated
    monkeypatch.setattr(
        monitor_catalog,
        "snapshot",
        lambda: {"beta": ("gray_catalog_added", "release_stage")},
    )
    monkeypatch.setattr(alerts, "now", lambda: START.isoformat())
    assert not alerts.update_alerts(store, START)
    monkeypatch.setattr(alerts, "now", lambda: (START + timedelta(hours=1)).isoformat())
    seed(store, 1, request="beta", configured="beta", reported="beta")
    seed(store, 2, request="beta", configured="beta")
    seed(store, 3, request=None, configured="novel-canary")
    seed(store, 4, meta={"rollout_signals": [{"value": "PRIVATE"}]})
    rows = alerts.update_alerts(store, START)
    assert len(rows) == 2 and all(r["kind"] == "gray_model_observed" for r in rows)
    assert {r["evidence"]["model"]: r["evidence"]["basis"] for r in rows} == {
        "beta": "reported",
        "novel-canary": "configured",
    }
    assert not alerts.update_alerts(Store(store.root), START)
    assert "PRIVATE" not in dump(rows)


def test_preview_and_completed_streak_share_threshold_and_cache(isolated):
    store, calls = isolated
    seed(store, 1)
    seed(store, 2)
    assert not alerts.update_alerts(store, START)
    with ExitStack() as stack:
        index = ReadOnlyIndex(stack, store.root)
        preview = signals.preview_warning(
            index,
            THREAD,
            "3",
            "alpha",
            {"name": "beta", "version": "stable", "share": 0.76, "margin": 0.58},
            {"usable_tokens": 160, "style_evidence": voice(3)},
            started_at=(START + timedelta(minutes=3)).isoformat(),
        )
        assert preview and preview["candidate"] == "beta"
        assert not alerts.list_alerts(store)
    seed(store, 3)
    (notice,) = alerts.update_alerts(store, START)
    assert notice["kind"] == KIND and notice["evidence"]["min_share"] == pytest.approx(
        0.74
    )
    assert notice["evidence"]["support_n"] == 3
    seed(store, 4)
    assert not alerts.update_alerts(store, START)
    assert sorted(calls) == ["1", "2", "3", "4"]
    assert "PRIVATE" not in dump(notice)
    with store.db(True) as db:
        db.execute("DELETE FROM replies WHERE id='2'")
    assert not alerts.list_alerts(store)


@pytest.mark.parametrize(
    "bad",
    [
        {"features": {"usable_tokens": 95}},
        {"features": {"style_evidence": None}},
        {"features": {"style_evidence": {"id": "b" * 64, "values": [0.3, 0.4, 0.5]}}},
        {"features": {"style_evidence": voice(1)}},
        {"meta": {"assisted": True}},
        {"meta": {"error_code": "failed"}},
        {"meta": {"mixed_configuration": True}},
        {"meta": {"branched_history": True}},
        {"phase": "cancelled"},
        {"reported": "alpha"},
        {"reported_models": ["alpha", "beta"]},
        {"response_model": "alpha"},
        {"requested_models": ["alpha", "gamma"]},
        {"request": None},  # Configuration alone must not bridge two observed requests.
        {"configured": "other"},
        {"family_id": "family-1"},
        {"thread": "different"},
        {"meta": {"rollout_audited": False}},
    ],
)
def test_missing_or_conflicted_turn_breaks_streak(isolated, bad):
    store, _ = isolated
    seed(store, 1)
    seed(store, 2, **bad)
    seed(store, 3)
    assert not alerts.update_alerts(store, START)


@pytest.mark.parametrize("request_name", [None, "alpha"])
def test_three_fresh_turns_after_source_change_still_warn(isolated, request_name):
    store, _ = isolated
    seed(store, 1, request="alpha" if request_name is None else None)
    for n in (2, 3):
        seed(store, n, request=request_name)
    assert not alerts.update_alerts(store, START)
    seed(store, 4, request=request_name)
    (alert,) = alerts.update_alerts(store, START)
    assert alert["kind"] == KIND
    assert alert["evidence"]["basis"] == ("requested" if request_name else "configured")


def test_weak_or_different_prediction_breaks_streak(isolated, monkeypatch):
    store, _ = isolated
    for i in range(1, 5):
        seed(store, i)

    def weak(_, key):
        return (
            sample(2)
            | {"candidate_shares": {"alpha": 0.12, "beta": 0.68, "gamma": 0.20}}
            if key == "2"
            else sample(key)
        )

    monkeypatch.setattr(signals, "match_stored", weak)
    assert not alerts.update_alerts(store, START)
    seed(store, 5)
    assert [r["kind"] for r in alerts.update_alerts(store, START)] == [KIND]


def test_short_score_vector_cannot_use_structure_fallback(isolated):
    store, calls = isolated
    for n in range(1, 4):
        seed(store, n, features={"style_evidence": {"id": TERMS, "values": [n, 2]}})
    assert not alerts.update_alerts(store, START) and not calls


def test_deletion_during_scoring_suppresses_outdated_evidence(isolated, monkeypatch):
    store, _ = isolated
    for n in range(1, 4):
        seed(store, n)

    def deleting(index, key):
        if key == "3":
            with store.db(True) as db:
                db.execute("DELETE FROM replies WHERE id='1'")
        return sample(key)

    monkeypatch.setattr(signals, "match_stored", deleting)
    assert not alerts.update_alerts(store, START)
    assert not alerts.list_alerts(store)


def test_pause_blocks_collection_and_leasing(isolated):
    store, calls = isolated
    for n in range(1, 4):
        seed(store, n)
    with store.db(True) as db:
        db.execute("INSERT INTO settings VALUES ('inference_enabled','false')")
    assert not alerts.update_alerts(store, START) and not calls
    with store.db(True) as db:
        db.execute("UPDATE settings SET value='true' WHERE name='inference_enabled'")
    assert len(alerts.update_alerts(store, START)) == 1
    with store.db(True) as db:
        db.execute("INSERT INTO settings VALUES ('drift_enabled','false')")
    assert not alerts.pending_notifications(store, START)
    seed(store, 4, reported="beta")
    assert [r["kind"] for r in alerts.update_alerts(store, START)] == [
        "reported_mismatch"
    ]
    with store.db(True) as db:
        db.execute("INSERT INTO settings VALUES ('rollouts_enabled','false')")
    assert not alerts.pending_notifications(store, START)


@pytest.mark.parametrize(
    "kind,expected",
    [
        ("reported_mismatch", "服务端报告"),
        ("response_mismatch", "响应体标识"),
        (KIND, "推测"),
        ("fingerprint_trend", "缺少最终回报"),
        ("reported_fingerprint_trend", "无法据此判断实际路由"),
        ("gray_model_observed", "灰测"),
        ("gray_catalog_added", "灰测"),
        ("gray_catalog_released", "正式"),
    ],
)
def test_windows_only_receives_typed_evidence(tmp_path, monkeypatch, kind, expected):
    monkeypatch.setattr(toast, "_windows", lambda: True)
    xml = []

    def fake(mode, doc, tag):
        xml.append(doc.decode())
        return "submitted"

    monkeypatch.setattr(toast, "_native", fake)
    alert = {
        "kind": kind,
        "id": "PRIVATE",
        "title": "PRIVATE",
        "evidence": {
            "text": "PRIVATE",
            "model": "sk-private-secret",
            "requested": "alpha",
            "candidate": "https://invalid/PRIVATE",
            "reported": "ghp_PRIVATE",
            "support_n": 3,
        },
    }
    assert toast.notify(alert, tmp_path)["delivered"]
    assert expected in xml[0] and "PRIVATE" not in xml[0] and "sk-private" not in xml[0]


TARGET = "gpt-6.3-astra"
SHARES = {
    TARGET: 0.03,
    "gpt-6.2-sol": 0.50,
    "gpt-6.2-astra": 0.31,
    "gpt-6.1-terra": 0.09,
    "gpt-5.6-luna": 0.07,
}


def trend_features(n):
    return {
        "usable_tokens": 32,
        "style_evidence": {"id": TERMS, "values": [n, 2, 3, 4, 5]},
    }


def trend_turn(store, n, **changes):
    args = {"configured": TARGET, "request": TARGET, "features": trend_features(n)}
    seed(store, n, **(args | changes))


@pytest.fixture
def trend_store(isolated, monkeypatch):
    store, _ = isolated
    monkeypatch.setattr(
        signals,
        "_snapshot_for_reply",
        lambda *_: (
            {},
            {
                "ensemble": {"terms": {"id": TERMS}},
                "artifact_sha256": "test",
                "source_version": "stable",
                "labels": list(SHARES),
            },
        ),
    )
    monkeypatch.setattr(
        signals,
        "match_stored",
        lambda *_: sample(1) | {"candidate_shares": SHARES},
    )
    return store


def test_trend_preview_alert_and_delivery_do_not_schedule_a_probe(
    trend_store, monkeypatch
):
    from amo import probe_queue, reply_compare, reply_similarity
    from amo.engine import without_monitor_footer
    from amo.reply_snapshot import format_snapshot

    store = trend_store
    monkeypatch.setattr(alerts, "now", lambda: START.isoformat())
    monkeypatch.setattr(probe_queue, "now", lambda: START.isoformat())
    with store.db(True) as db:
        probe_queue.configure(db, enabled=True, auto=True, limit=1)
        probe_queue.prime(db)
    assert not alerts.update_alerts(store, START)
    monkeypatch.setattr(alerts, "now", lambda: (START + timedelta(hours=1)).isoformat())
    monkeypatch.setattr(probe_queue, "now", alerts.now)
    for n in range(1, 8):
        trend_turn(store, n)
    assert not alerts.update_alerts(store, START)
    monkeypatch.setattr(
        reply_similarity,
        "add_text_evidence",
        lambda root, features, clean: features.update(trend_features(8)),
    )
    result = {
        "state": "active",
        "started_at": (START + timedelta(minutes=8)).isoformat(),
        "configured_model": TARGET,
        "requested_models": [TARGET],
        "historical_match": sample(1) | {"candidate_shares": SHARES},
        "show_comparison": True,
        "model_summary": {"source": "unknown"},
        "detail_url": "http://127.0.0.1:18765/#reply/" + "c" * 32,
    }
    with ExitStack() as stack:
        index = ReadOnlyIndex(stack, store.root)
        assert (
            reply_compare.preview(index, THREAD, "8", result, "example")
            == "fingerprint_trend"
        )
        for key in (
            "reported_model",
            "response_model",
            "response_header_model",
            "routing_conflict",
            "assisted",
            "mixed_configuration",
            "fingerprint_conflict",
        ):
            assert not reply_compare.preview(
                index, THREAD, "8", result | {key: TARGET}, "example"
            )
    line = format_snapshot(result | {"fingerprint_trend": True})
    assert "提示 多轮指纹偏离，建议核对" in line and "⚠" not in line
    assert without_monitor_footer("text\n" + line, "c" * 32) == "text"
    assert not alerts.list_alerts(store)
    trend_turn(store, 8)
    (alert,) = alerts.update_alerts(store, START)
    assert alert["kind"] == "fingerprint_trend"
    assert alert["evidence"]["candidate"] == "gpt-6.2"
    assert alert["evidence"]["reference_n"] == 8
    assert "PRIVATE" not in dump(alert)
    probe_queue.discover(store, START.isoformat())
    with store.db() as db:
        assert probe_queue.options(db)["auto"]
        assert not probe_queue.jobs(db)
        assert (
            db.execute("SELECT count(*) FROM monitor_alert_dependencies").fetchone()[0]
            == 8
        )
    (item,) = alerts.pending_notifications(store, START)
    assert item["id"] == alert["id"]
    assert alerts.mark_delivery(store, alert["id"], True, token=item["delivery_token"])
    with ExitStack() as stack:
        index = ReadOnlyIndex(stack, store.root)
        at = (START + timedelta(minutes=9)).isoformat()
        previous = reply_compare.previous_warning(index, THREAD, "9", at)
        assert previous == "fingerprint_trend"
        line = format_snapshot(result | {"previous_warning": previous})
        assert "上轮检测到多轮指纹偏离" in line
        assert without_monitor_footer("text\n" + line, "c" * 32) == "text"
    for n in range(9, 24):
        trend_turn(store, n)
    assert not alerts.update_alerts(Store(store.root), START)
    assert not alerts.pending_notifications(store, START)
    trend_turn(store, 24, reported=TARGET)
    for n in range(25, 34):
        trend_turn(store, n)
    (again,) = alerts.update_alerts(store, START)
    assert again["kind"] == "fingerprint_trend"
    assert again["id"] != alert["id"]


def test_trend_upgrade_cannot_replay_old_anchors(trend_store, monkeypatch):
    store = trend_store
    for n in range(1, 11):
        trend_turn(store, n)
    assert not alerts.update_alerts(store, START)
    assert not alerts.pending_notifications(store, START)
    monkeypatch.setattr(alerts, "now", lambda: (START + timedelta(hours=2)).isoformat())
    trend_turn(store, 61)
    (fresh,) = alerts.update_alerts(Store(store.root), START)
    assert fresh["kind"] == "fingerprint_trend"
    assert fresh["time"] == (START + timedelta(minutes=61, seconds=15)).isoformat()


@pytest.mark.parametrize(
    "bad",
    [
        {"family_id": "family-3"},
        {"training_message": "turn-3"},
        {"features": trend_features(3)},
        {"features": trend_features(5) | {"usable_tokens": 31}},
        {"meta": {"assisted": True}},
        {"meta": {"rollout_audited": False}},
        {"reported": TARGET},
        {"response_model": TARGET},
        {"response_header_model": TARGET},
        {"fingerprint_conflict": True},
        {"routing_conflict": True},
        {"requested_models": [TARGET, "other"]},
        {"request": None},
        {"request": "gpt-6.2-sol", "configured": "gpt-6.2-sol"},
        {"phase": "cancelled"},
        {
            "timing": {
                "started_at": (START + timedelta(minutes=4, seconds=10)).isoformat()
            }
        },
    ],
)
def test_trend_cannot_skip_a_break(trend_store, bad):
    with trend_store.db(True) as db:
        signals.prime_trend(db, START.isoformat())
    for n in range(1, 10):
        trend_turn(trend_store, n, **(bad if n == 5 else {}))
    assert not alerts.update_alerts(trend_store, START)


@pytest.mark.parametrize(
    "change",
    [
        {"version": "other"},
        {"pool": "public_reference"},
        {"method": "structure_only"},
        {"candidate_shares": SHARES | {TARGET: 0.12}},
        {"candidate_shares": SHARES | {"extra": 0}},
    ],
)
def test_trend_rejects_incompatible_scoring(trend_store, monkeypatch, change):
    with trend_store.db(True) as db:
        signals.prime_trend(db, START.isoformat())
    match = sample(1) | {"candidate_shares": SHARES}
    monkeypatch.setattr(
        signals, "match_stored", lambda _, key: match | change if key == "5" else match
    )
    for n in range(1, 10):
        trend_turn(trend_store, n)
    assert not alerts.update_alerts(trend_store, START)


def test_sustained_strong_run_is_not_also_a_trend(trend_store, monkeypatch):
    with trend_store.db(True) as db:
        signals.prime_trend(db, START.isoformat())
    shares = SHARES | {"gpt-6.2-astra": 0.01, "gpt-6.2-sol": 0.80}
    monkeypatch.setattr(
        signals, "match_stored", lambda *_: sample(1) | {"candidate_shares": shares}
    )
    for n in range(1, 15):
        trend_turn(trend_store, n, features=trend_features(n) | {"usable_tokens": 96})
    (strong,) = alerts.update_alerts(trend_store, START)
    assert strong["kind"] == KIND and strong["evidence"]["support_n"] == 3


def test_reported_trend_has_its_own_activation_and_no_probe(trend_store, monkeypatch):
    from amo import probe_queue, reply_compare
    from amo.engine import without_monitor_footer
    from amo.reply_snapshot import format_snapshot

    store = trend_store
    monkeypatch.setattr(probe_queue, "now", lambda: START.isoformat())
    with store.db(True) as db:
        signals.prime_trend(db, START.isoformat())
        probe_queue.configure(db, enabled=True, auto=True, limit=1)
        probe_queue.prime(db)
    for n in range(1, 11):
        trend_turn(store, n, response_model=TARGET)
    assert not alerts.update_alerts(store, START)
    assert not alerts.pending_notifications(store, START)
    monkeypatch.setattr(alerts, "now", lambda: (START + timedelta(hours=2)).isoformat())
    monkeypatch.setattr(probe_queue, "now", alerts.now)
    trend_turn(store, 61, response_model=TARGET)
    (alert,) = alerts.update_alerts(Store(store.root), START)
    assert alert["kind"] == "reported_fingerprint_trend"
    assert alert["title"] == "回报与多轮指纹有差异"
    assert alert["evidence"]["basis"] == "response_body"
    assert alert["evidence"]["requested"] == TARGET
    assert alert["evidence"]["candidate"] == "gpt-6.2"
    assert "PRIVATE" not in dump(alert)
    (item,) = alerts.pending_notifications(store, START)
    assert item["id"] == alert["id"]
    assert alerts.mark_delivery(store, item["id"], True, token=item["delivery_token"])
    probe_queue.discover(store, START.isoformat())
    with store.db() as db:
        assert probe_queue.options(db)["auto"] and not probe_queue.jobs(db)
    with ExitStack() as stack:
        index = ReadOnlyIndex(stack, store.root)
        at = (START + timedelta(minutes=62)).isoformat()
        previous = reply_compare.previous_warning(index, THREAD, "62", at)
        assert previous == "reported_fingerprint_trend"
        data = {
            "state": "active",
            "show_comparison": True,
            "previous_warning": previous,
            "model_summary": {"source": "unknown"},
            "configured_model": TARGET,
            "detail_url": "http://127.0.0.1:18765/#reply/" + "d" * 32,
        }
        line = format_snapshot(data)
        assert "提示 上轮回报与多轮指纹有差异，建议核对" in line and "⚠" not in line
        assert without_monitor_footer("text\n" + line, "d" * 32) == "text"
        conflict = format_snapshot(data | {"response_model": "other"})
        assert "⚠ 响应标识不符" in conflict and "多轮指纹" not in conflict
    for n in range(62, 77):
        trend_turn(store, n, response_model=TARGET)
    assert not alerts.update_alerts(store, START)
    assert not alerts.pending_notifications(store, START)


@pytest.mark.parametrize(
    "bad",
    [
        {"response_model": None},
        {"response_model": None, "reported": TARGET, "response_header_model": TARGET},
        {"reported": "other"},
        {"response_header_model": "other"},
        {"meta": {"model_slug": "other"}},
        {"routing_conflict": True},
        {"meta": {"assisted": True}},
        {"family_id": "family-3"},
        {"meta": {"mixed_configuration": True}},
        {"configured": "other"},
        {"requested_models": [TARGET, "other"]},
    ],
)
def test_reported_trend_requires_unambiguous_matching_final_bodies(trend_store, bad):
    with trend_store.db(True) as db:
        signals.prime_trend(db, START.isoformat())
        signals.prime_reported_trend(db, START.isoformat())
    for n in range(1, 10):
        fields = {"response_model": TARGET} | (bad if n == 5 else {})
        trend_turn(trend_store, n, **fields)
    assert not alerts.update_alerts(trend_store, START)


@pytest.mark.parametrize(
    "last,expected",
    [
        (
            {
                "response_model": TARGET,
                "reported": TARGET,
                "response_header_model": TARGET,
            },
            "reported_fingerprint_trend",
        ),
        ({"response_model": "gpt-6.2-sol"}, "response_mismatch"),
    ],
)
def test_final_body_controls_reported_trend_kind(trend_store, last, expected):
    with trend_store.db(True) as db:
        signals.prime_reported_trend(db, START.isoformat())
    for n in range(1, 8):
        trend_turn(trend_store, n, response_model=TARGET, reported=TARGET)
    trend_turn(trend_store, 8, **last)
    (notice,) = alerts.update_alerts(trend_store, START)
    assert notice["kind"] == expected


def test_reported_trend_yields_to_a_stronger_alert(trend_store):
    with trend_store.db(True) as db:
        signals.prime_reported_trend(db, START.isoformat())
    for n in range(1, 9):
        trend_turn(trend_store, n, response_model=TARGET, reported=TARGET)
    payload = {
        "kind": "suspected_routing_change",
        "candidate": "gpt-6.2-sol",
        "status": "suspected",
        "scheme": "A",
        "classifier_version": "frozen",
        "support_n": 5,
        "reference_n": 24,
        "e_value": 161.5,
        "threshold": 80.0,
    }
    with trend_store.db(True) as db:
        db.execute(
            "INSERT INTO changes(reply_id,observed_at,kind,evidence) VALUES ('8',?,'drift',?)",
            (START.isoformat(), dump(payload)),
        )
    (alert,) = alerts.update_alerts(trend_store, START)
    assert alert["kind"] == "suspected_routing_change"
    assert not alerts.update_alerts(trend_store, START)


def test_catalog_baseline_changes_and_explicit_release_only(isolated, tmp_path):
    store, _ = isolated
    cache = tmp_path / "codex" / "models_cache.json"
    cache.parent.mkdir(exist_ok=True)

    def change(models):
        cache.write_text(dump({"models": models}), encoding="utf8")
        return alerts.update_alerts(store, START)

    alpha = {"slug": "alpha", "is_gray_test": True, "other": "PRIVATE"}
    beta = {"slug": "beta", "release_stage": "canary"}
    seed(store, 1)
    assert not change([alpha])
    assert not alerts.update_alerts(Store(store.root), START)
    (added,) = change([alpha, beta])
    assert added["kind"] == "gray_catalog_added"
    assert added["evidence"] == {"model": "beta", "basis": "release_stage"}
    assert not alerts.update_alerts(Store(store.root), START)
    cache.rename(cache.with_suffix(".previous"))
    assert not alerts.update_alerts(store, START)
    cache.write_text("{", encoding="utf8")
    assert not alerts.update_alerts(store, START)
    for rows in (
        [],
        [alpha],
        [alpha, {"slug": "beta"}],
        [alpha, {"slug": "beta", "is_gray_test": False}],
        [alpha, {"slug": "beta", "availability_nux": "rolling out"}],
        [alpha, beta | {"is_gray_test": True, "release_stage": "stable"}],
        [alpha, beta, {"slug": "beta", "release_stage": "stable"}],
        [alpha, beta],
    ):
        assert not change(rows)
    (released,) = change(
        [alpha, {"slug": "beta", "release_stage": "general_availability"}]
    )
    assert released["kind"] == "gray_catalog_released"
    assert released["evidence"] == {"model": "beta", "basis": "release_stage"}
    (again,) = change([alpha, beta])
    assert again["id"] != added["id"] and again["kind"] == added["kind"]
    assert "PRIVATE" not in dump(alerts.list_alerts(store))
    with store.db() as db:
        assert (
            db.execute("SELECT count(*) FROM monitor_alert_dependencies").fetchone()[0]
            == 0
        )
        raw = db.execute(
            "SELECT state FROM cursors WHERE id=?", (monitor_catalog.CURSOR,)
        ).fetchone()[0]
        assert "PRIVATE" not in raw and "alpha" not in raw and "beta" not in raw


def test_catalog_is_quiet_after_pause_and_never_scans_while_disabled(
    isolated, monkeypatch
):
    from amo.background import configure

    store, _ = isolated
    monkeypatch.setattr(
        monitor_catalog,
        "snapshot",
        lambda: {"alpha": ("gray_catalog_added", "display_name")},
    )
    assert not alerts.update_alerts(store, START)
    with store.db(True) as db:
        configure(db, {"rollouts_enabled": False})
    monkeypatch.setattr(monitor_catalog, "snapshot", lambda: pytest.fail("disabled"))
    assert not alerts.update_alerts(store, START)
    with store.db(True) as db:
        configure(db, {"rollouts_enabled": True})
    monkeypatch.setattr(
        monitor_catalog,
        "snapshot",
        lambda: {"alpha": ("gray_catalog_released", "release_stage")},
    )
    assert not alerts.update_alerts(store, START)
    monkeypatch.setattr(
        monitor_catalog,
        "snapshot",
        lambda: {"alpha": ("gray_catalog_added", "display_name")},
    )
    (row,) = alerts.update_alerts(store, START)
    assert row["kind"] == "gray_catalog_added"
    assert alerts.pending_notifications(store, START)[0]["id"] == row["id"]


def test_usage_follows_catalog_registration_and_never_backdates(isolated, monkeypatch):
    store, _ = isolated
    monkeypatch.setattr(
        alerts, "now", lambda: (START + timedelta(minutes=2)).isoformat()
    )
    monkeypatch.setattr(monitor_catalog, "snapshot", dict)
    seed(store, 1)
    assert not alerts.update_alerts(store, START)
    monkeypatch.setattr(
        monitor_catalog,
        "snapshot",
        lambda: {"alpha": ("gray_catalog_added", "display_name")},
    )
    (row,) = alerts.update_alerts(store, START)
    assert row["kind"] == "gray_catalog_added"
    assert not alerts.update_alerts(store, START)
    monkeypatch.setattr(
        alerts, "now", lambda: (START + timedelta(minutes=4)).isoformat()
    )
    seed(store, 3)
    (usage,) = alerts.update_alerts(store, START)
    assert usage["kind"] == "gray_model_observed"
    assert not alerts.update_alerts(store, START)
