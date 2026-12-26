"""Separate screening, spending and alerting. No external CLI or private input."""

from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from amo import (
    background,
    dubias,
    monitor_alerts,
    monitor_notify,
    probes,
    reply_compare,
)
from amo import probe_queue as q
from amo import probe_screen as sc
from amo import probe_transport as transport
from amo import screen_jobs as jobs
from amo.monitor_policy import ReadOnlyIndex
from amo.storage import Store, dump, now

THREAD = "00000000-0000-0000-0000-000000000071"
A = "gpt-6.2-astra"
B = "gpt-6.2-sol"
C = "gpt-6.3-astra"


def controls():
    names = sc.reference()[0]
    return {
        "id": sc.REFERENCE,
        "labels": names,
        "auxiliary": {"version": 1, "labels": names, "weight": 0.5},
    }


def vector(model, z):
    names, offsets, scales, _ = sc.reference()
    k = names.index(model)
    return [
        0.0 if j == k else b + z * s
        for j, (b, s) in enumerate(zip(offsets[k], scales[k], strict=True))
    ]


def enable(p, **updates):
    p.configure(
        **(
            {
                "enabled": True,
                "auto": True,
                "limit": 1,
                "digital": True,
                "tokenizer": True,
                "traceone": True,
                "screening": True,
            }
            | updates
        )
    )


@pytest.fixture
def p(tmp_path, monkeypatch):
    monkeypatch.setenv("AMO_HOME", str(tmp_path / "mon"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "empty"))
    monkeypatch.setattr(
        transport, "_run", lambda *a, **kw: pytest.fail("external call")
    )
    monkeypatch.setattr(transport, "executable", lambda **kw: "mock")
    monkeypatch.setattr(jobs, "_catalog", lambda root: controls())
    monkeypatch.setattr(
        probes, "_trace_bank", lambda: {"models": [A, B, C], "prompt": "unused"}
    )
    store = Store(tmp_path / "mon")
    with store.db(True) as db:
        background.configure(
            db,
            {
                "monitor_enabled": True,
                "rollouts_enabled": False,
                "receipts_enabled": True,
                "drift_enabled": True,
                "inference_enabled": True,
                "reminders_enabled": True,
                "desktop_reminders": True,
                "reply_reminders": True,
            },
        )
    worker = probes.Probes(store)
    enable(worker)
    return worker


def add(
    p, n=1, z=4.0, *, model=A, body=True, meta=None, feature=None, stamp=None, **record
):
    store = p.store
    stamp = stamp or now()
    row_id = f"{n:032x}"
    chat = store.key("codex", "live", store.key(THREAD))
    logits = vector(model, z)
    ev = {
        "id": sc.REFERENCE,
        "values": logits,
        "auxiliary": list(logits),
        "ranking": sc.UNIFORM_RANKING,
    }
    r = {
        "training_message": "turn" + str(n),
        "family_id": "family" + str(n),
        "timing": {"started_at": stamp},
        "metadata": {
            "background_main": True,
            "rollout_audited": True,
            "configured_model": model,
            "requested_model_slug": model,
        }
        | (meta or {}),
        "requested_models": [model],
        "response_model": model if body else None,
        "features": {"usable_tokens": 90, "catalog_evidence": ev} | (feature or {}),
    } | record
    with store.db(True) as db:
        db.execute(
            """INSERT INTO replies(id,client,source,conversation_id,message_id,observed_at,updated_at,sequence,phase,profile,record,raw)
        VALUES(?,'codex','live',?,?,?,?,?,'final','test',?,?)""",
            (row_id, chat, row_id, stamp, stamp, n, dump(r), "NEVER SEND"),
        )
    return row_id


def process(p):
    with p.store.db() as db:
        epoch = q.setting(db, "monitor_since")
    monitor_alerts.update_alerts(p.store, epoch)
    q.discover(p.store, epoch)
    return epoch


def state(p):
    with p.store.db() as db:
        return q.jobs(db), q.options(db)


def offline(
    p,
    monkeypatch,
    model=B,
    share=0.95,
    stable=True,
    valid=3,
    protocol="test",
    callback=None,
    fail=False,
    expected=A,
    shared=False,
    token_family=None,
):
    prompts = []

    @contextmanager
    def fake(request):
        assert request == expected

        def send(prompt):
            assert prompt == f"synthetic-{len(prompts)}"
            prompts.append(prompt)
            if callback:
                callback(len(prompts))
            if fail:
                raise transport.ProbeError("interrupted")
            return "DISCARD", 12, 14

        send.protocol = protocol
        yield send

    monkeypatch.setattr(transport, "subscription", fake)

    def fake_tokenizer(call, model, *, max_calls):
        assert model == expected and max_calls == 12
        call("synthetic-3")
        return {
            "status": "ok",
            "kind": "exact",
            "family": token_family,
            "baseline_delta": 0,
            "share": 1,
            "calls": 1,
        }

    data = {
        "status": "ok" if valid == 3 else "insufficient",
        "valid": valid,
        "counts": [300] * valid,
        "ranking": [
            {"model": model, "share": share},
            {"model": C if model != C else A, "share": 1 - share},
        ],
    }
    monkeypatch.setattr(
        probes,
        "_detector",
        lambda: SimpleNamespace(
            info=dubias.info,
            analyze=lambda a, b: data,
            probe_tokenizer=fake_tokenizer,
            challenges=lambda: [{"prompt": f"synthetic-{i}"} for i in range(3)],
            stable_lead=lambda a, b, r: stable,
        ),
    )
    job = p._next()
    assert job and job["automatic"]
    assert job["reason"] == ("new_fingerprint" if shared else q.SCREEN)
    assert job["maximum"] == (q.CAP if shared else 3)
    assert job["run_digital"] and job["run_tokenizer"] == bool(token_family)
    assert not job.get("trace_consent")
    p.execute(job)
    return prompts


@pytest.mark.parametrize("prior_auto", [False, True])
@pytest.mark.parametrize("old", [False, True])
@pytest.mark.parametrize("mixed", [False, True])
def test_same_tick_screen_grant(p, monkeypatch, prior_auto, old, mixed):
    enable(p, auto=prior_auto, screening=False)
    stamp = now()
    monkeypatch.setattr(q, "now", lambda: stamp)
    first = {"n": 1, "z": 1.35} if mixed else {}
    if old:
        add(p, stamp=stamp, **first)
    enable(p, screening=True)
    if not old:
        add(p, stamp=stamp, **first)
    if mixed:
        # Advance the discovery clock as well as the second reply.
        stamp = (datetime.fromisoformat(stamp) + timedelta(microseconds=1)).isoformat()
        add(p, n=2, z=1.4, stamp=stamp)
    with p.store.db() as db:
        epoch = q.setting(db, "monitor_since")
    q.discover(p.store, epoch)
    job = p._next()
    if old:
        assert job is None
    else:
        assert job and job["reason"] == q.SCREEN
        assert len(job["_screen_refs"]) == (2 if mixed else 1)


def test_full_ranking_calibration_and_malformed_frames():
    names, _, _, weights = sc.reference()
    assert len(set(names)) == 34
    import math

    for name, wt in zip(names, weights, strict=True):
        assert sum(math.isfinite(v) for v in wt) == 33
        assert math.isclose(sum(math.exp(v) for v in wt), 1.0)
        assert not sc.signal(names, name, [vector(name, 0)])
        assert sc.signal(names, name, [vector(name, 4)]) == "sudden"
    v = vector(A, 1.35)
    assert sc.signal(names, A, [v]) is None
    assert sc.signal(names, A, [v, vector(A, 1.4)]) == "repeated"
    for bad in [v[:-1], v + [0], [0] * 34, v[:-1] + [True], v[:-1] + [float("nan")]]:
        assert not sc.signal(names, A, [bad])
    assert not sc.signal(names[::-1], A, [v])
    assert not sc.signal(names, "unknown", [v])
    ev = {
        "id": sc.REFERENCE,
        "values": v,
        "auxiliary": v,
        "ranking": sc.UNIFORM_RANKING,
    }
    assert sc.logits(controls(), ev | {"reader": {"bad": True}}, 32) == v
    for attr in [
        {"id": "a" * 64},
        {"ranking": None},
        {"auxiliary": v[:-1]},
        {"values": v[::-1][:-1]},
    ]:
        assert sc.logits(controls(), ev | attr, 32) is None


@pytest.mark.parametrize("body", [True, False])
def test_confirmed_before_alert_is_one_group_only(p, monkeypatch, body):
    rid = add(p, body=body)
    epoch = process(p)
    process(p)
    queued, flags = state(p)
    assert len(queued) == 1 and queued[0]["status"] == "queued" and flags["used"] == 0
    assert not monitor_alerts.list_alerts(p.store)
    with p.store.db(True) as db:
        assert not q.reserve(db, queued[0], automatic=False)
    assert len(offline(p, monkeypatch)) == 3
    rows, flags = state(p)
    assert flags["remaining"] == 0 and rows[0]["screen_result"] == "mismatch"
    assert not rows[0].get("daily_check") and "DISCARD" not in dump(rows)
    assert "NEVER SEND" not in dump(rows)
    add(p, 2)
    process(p)
    assert not p._next() and len(state(p)[0]) == 1
    found = monitor_alerts.list_alerts(p.store)
    assert [a["kind"] for a in found] == [jobs.MISMATCH]
    assert found[0]["evidence"] == {"requested": A, "current_lead": B}
    assert B in monitor_notify._body(jobs.MISMATCH, found[0]["evidence"])
    assert len(monitor_alerts.pending_notifications(p.store, epoch)) == 1
    assert not monitor_alerts.pending_notifications(p.store, epoch)
    with ExitStack() as stack:
        index = ReadOnlyIndex(stack, p.store.root)
        assert (
            reply_compare.previous_warning(index, THREAD, f"{2:032x}", now())
            == jobs.MISMATCH
        )
        assert not reply_compare.preview(
            index, THREAD, rid, {"requested_models": [A]}, "test"
        )
    with p.store.db() as db:
        assert (
            db.execute(
                "SELECT anchor FROM monitor_alert_receipts WHERE id=?",
                (found[0]["id"],),
            ).fetchone()[0]
            == rid
        )
        assert not set(monitor_alerts.TEXT_WARNINGS) & set(
            monitor_alerts._allowed(p.store, db, epoch)
        )


@pytest.mark.parametrize(
    ("kwargs", "result"),
    [
        ({"model": A}, "matched"),
        ({"model": "gpt-6-astra"}, "inconclusive"),
        ({"stable": False}, "inconclusive"),
        ({"share": 0.5}, "inconclusive"),
        ({"model": "gpt-unknown"}, "inconclusive"),
        ({"protocol": None}, "inconclusive"),
        ({"valid": 2}, "inconclusive"),
    ],
)
def test_incomplete_or_ambiguous_are_quiet(p, monkeypatch, kwargs, result):
    add(p)
    process(p)
    assert len(offline(p, monkeypatch, **kwargs)) == 3
    assert state(p)[0][0]["screen_result"] == result
    assert not monitor_alerts.list_alerts(p.store)


@pytest.mark.parametrize(
    "bad",
    [
        {"meta": {"background_main": False}},
        {"meta": {"assisted": True}},
        {"meta": {"branched_history": True}},
        {"meta": {"rollout_tool_context_mixed": True}},
        {"meta": {"mixed_configuration": True}},
        {"meta": {"reroute_count": 1}},
        {"meta": {"requested_model_slug": None}, "requested_models": []},
        {"meta": {"error_code": "unavailable"}},
        {"routing_conflict": True},
        {"response_model": B},
        {"reported_models": [A, B]},
        {"feature": {"usable_tokens": 31}},
        {"feature": {"catalog_evidence": {}}},
        {"model": "gpt-6-astra"},
    ],
)
def test_untrusted_incompatible_or_pooled_never_spends(p, bad):
    add(p, **bad)
    process(p)
    assert not p._next() and not state(p)[0]


def test_adjacent_repetition_and_provenance(p):
    first = add(p, z=1.35)
    process(p)
    assert not state(p)[0]
    add(p, 2, z=1.4)
    process(p)
    queue, _ = state(p)
    assert queue[0]["screen_method"] == "repeated"
    with p.store.db(True) as db:
        q.forget_reply(db, first)
    assert not p._next() and not state(p)[0]


def test_break_in_sequence_prevents_accumulation(p):
    add(p, z=1.35)
    add(p, 2, z=0, meta={"assisted": True})
    add(p, 3, z=1.4)
    process(p)
    assert not state(p)[0]


@pytest.mark.parametrize("missing", ["body", "request", "receipt", "branch"])
def test_assisted_main_requires_independent_receipt(p, missing):
    meta = {
        "assisted": True,
        "receipt_audited": missing != "receipt",
        "branched_history": missing == "branch",
    }
    add(
        p,
        meta=meta,
        body=missing != "body",
        requested_models=[] if missing == "request" else [A],
    )
    process(p)
    assert state(p)[0] == []


def test_assisted_main_final_isolated_from_solo_history(p, monkeypatch):
    add(p, z=1.35)
    meta = {"assisted": True, "receipt_audited": True}
    add(p, 2, z=1.4, meta=meta)
    process(p)
    assert not state(p)[0]
    add(p, 3, z=1.45, meta=meta)
    process(p)
    jobs_, _ = state(p)
    assert len(jobs_[0]["_screen_refs"]) == 2
    assert len(offline(p, monkeypatch, model=A)) == 3
    assert not monitor_alerts.list_alerts(p.store)


def test_superseded_text_probe_is_never_sent(p):
    enable(p, screening=False)
    with p.store.db(True) as db:
        q.create_job(db, "pending", A, "fingerprint_mismatch")
    enable(p)
    assert not p._next() and state(p)[0][0]["status"] == "cancelled"
    old = (datetime.now(UTC) - timedelta(days=2)).isoformat()
    with p.store.db(True) as db:
        q.create_job(db, "stale", A, q.SCREEN, at=old)
    rid = add(p)
    process(p)
    chosen = p._next()
    assert chosen["reply_id"] == rid and chosen["maximum"] == 3


def test_duplicate_turn_cannot_be_replayed_for_cold_trigger(p):
    add(p, z=0)
    add(p, 2, training_message="turn1")
    process(p)
    assert not state(p)[0]


@pytest.mark.parametrize("strong_first", [False, True])
def test_same_tick_duplicate_never_queues_either_copy(p, strong_first):
    stamp = now()
    add(p, z=4 if strong_first else 0, stamp=stamp)
    add(p, 2, z=0 if strong_first else 4, stamp=stamp, training_message="turn1")
    process(p)
    jobs_, options = state(p)
    assert not jobs_ and not options["used"]


def test_duplicate_inserted_after_screen_cancels_before_reservation(p):
    add(p)
    process(p)
    assert state(p)[0][0]["status"] == "queued"
    add(p, 2, z=0, training_message="turn1")
    assert not p._next()
    jobs_, options = state(p)
    assert jobs_[0]["status"] == "cancelled" and not options["used"]


def test_distinct_turn_at_same_time_can_trigger_on_its_own(p):
    stamp = now()
    add(p, z=0, stamp=stamp)
    second = add(p, 2, stamp=stamp)
    process(p)
    queued = state(p)[0]
    assert len(queued) == 1 and queued[0]["reply_id"] == second
    assert list(queued[0]["_screen_refs"]) == [second]


@pytest.mark.parametrize("field", ["import", "thread", "not_final", "before"])
def test_unrelated_copy_does_not_block_a_real_turn(p, field):
    add(p)
    duplicate = add(p, 2, z=0, training_message="turn1")
    with p.store.db(True) as db:
        if field == "import":
            db.execute("UPDATE replies SET source='import' WHERE id=?", (duplicate,))
        elif field == "thread":
            db.execute(
                "UPDATE replies SET conversation_id='other' WHERE id=?", (duplicate,)
            )
        elif field == "not_final":
            db.execute("UPDATE replies SET phase='partial' WHERE id=?", (duplicate,))
        else:
            db.execute(
                "UPDATE replies SET observed_at=?,updated_at=? WHERE id=?",
                ("2020-01-01T00:00:00+00:00", "2020-01-01T00:00:00+00:00", duplicate),
            )
    process(p)
    assert p._next()["reason"] == q.SCREEN


def test_duplicate_arriving_between_calls_stops_spending(p, monkeypatch):
    add(p)
    process(p)

    def duplicate(n):
        assert n == 1
        add(p, 2, z=0, training_message="turn1")

    assert len(offline(p, monkeypatch, callback=duplicate)) == 1
    rows, opts = state(p)
    # An in-flight policy veto records a failed group and retains its charge.
    assert rows[0]["status"] == "failed" and rows[0]["error"] == "policy"
    assert rows[0]["calls"] == 1 and opts["used"] == 1 and not p._next()
    assert not monitor_alerts.list_alerts(p.store)


def test_no_backlog_when_budget_spent_or_clock_rolls_over(p, monkeypatch):
    add(p, z=0)
    add(p, 2)
    process(p)
    offline(p, monkeypatch, model=A)
    add(p, 3, z=3.9)
    process(p)
    process(p)
    with p.store.db() as db:
        assert jobs.activity(db) == {"checked": 1, "queued": 1, "limit": 1}
    assert len(state(p)[0]) == 1
    assert p.snapshot()["config"]["screen_activity"] == {
        "checked": 3,
        "limited": 1,
        "busy": 0,
        "unsupported": 0,
    }
    monkeypatch.setattr(q, "today", lambda: "2099-01-01")
    with p.store.db() as db:
        assert jobs.activity(db) == {}
    assert not p._next()
    assert state(p)[1]["remaining"] == 1
    assert not monitor_alerts.list_alerts(p.store)


def test_explicit_different_server_identifier_is_not_delayed(p):
    add(p, response_model=B)
    epoch = process(p)
    assert [row["kind"] for row in monitor_alerts.list_alerts(p.store)] == [
        "response_mismatch"
    ]
    assert len(monitor_alerts.pending_notifications(p.store, epoch)) == 1
    assert not p._next()


def test_active_policy_no_backfill_and_expiry(p, monkeypatch):
    enable(p, screening=False)
    add(p)
    enable(p)
    process(p)
    assert not state(p)[0]
    add(p, 2)
    process(p)
    later = (datetime.now(UTC) + timedelta(minutes=31)).isoformat()
    monkeypatch.setattr(jobs, "now", lambda: later)
    assert not p._next()
    assert state(p)[0][0]["status"] == "cancelled" and not state(p)[1]["used"]


def test_direct_evidence_precedes_screen(p):
    add(p)
    add(p, 2, system_fingerprint="fp_secondary")
    process(p)
    assert p._next()["reason"] == "new_fingerprint"
    assert [j["status"] for j in state(p)[0] if j["reason"] == q.SCREEN] == [
        "cancelled"
    ]


@pytest.mark.parametrize("shared", [False, True])
def test_matching_receipt_does_not_mask_behavioral_change(p, monkeypatch, shared):
    enable(p, tokenizer=False, traceone=False)
    add(p, model=C, system_fingerprint="fp_secondary" if shared else None)
    process(p)
    process(p)
    assert len(state(p)[0]) == 1
    assert len(offline(p, monkeypatch, expected=C, shared=shared)) == 3
    rows, flags = state(p)
    assert flags["used"] == 1 and not flags["remaining"] and not p._next()
    assert rows[0]["screen_result"] == "mismatch"
    assert bool(rows[0].get("daily_check")) == shared
    found = monitor_alerts.list_alerts(p.store)
    assert [a["kind"] for a in found] == [jobs.MISMATCH]
    assert found[0]["evidence"] == {"requested": C, "current_lead": B}


@pytest.mark.parametrize("digital,auto", [(False, True), (True, False)])
def test_shared_screen_never_expands_consent(p, digital, auto):
    enable(p, digital=digital, auto=auto, traceone=False)
    add(p, model=C, system_fingerprint="fp_secondary")
    process(p)
    rows, _ = state(p)
    assert len(rows) == 1 and not rows[0].get("_screen_refs")
    job = p._next()
    assert (job and not job["run_digital"]) if auto else job is None


def test_shared_conflicting_receipt_never_confirms(p, monkeypatch):
    enable(p, tokenizer=False, traceone=False)
    add(p, model=C, system_fingerprint="fp_secondary", response_model=B)
    process(p)
    assert not state(p)[0][0].get("_screen_refs")
    assert len(offline(p, monkeypatch, expected=C, shared=True)) == 3
    assert [a["kind"] for a in monitor_alerts.list_alerts(p.store)] == [
        "response_mismatch"
    ]


def test_shared_unstable_digits_never_confirm(p, monkeypatch):
    enable(p, tokenizer=False, traceone=False)
    add(p, model=C, system_fingerprint="fp_secondary")
    process(p)
    assert len(offline(p, monkeypatch, expected=C, shared=True, stable=False)) == 3
    assert state(p)[0][0]["screen_result"] == "inconclusive"
    assert not monitor_alerts.list_alerts(p.store)


@pytest.mark.parametrize(
    "family,expected", [("o200k", "mismatch"), ("llama3", "inconclusive")]
)
def test_shared_screen_keeps_tokenizer_counterevidence(
    p, monkeypatch, family, expected
):
    enable(p, traceone=False)
    add(p, model=C, system_fingerprint="fp_secondary")
    process(p)
    prompts = offline(p, monkeypatch, expected=C, shared=True, token_family=family)
    rows, flags = state(p)
    assert len(prompts) == rows[0]["calls"] == 4
    assert len(rows) == flags["used"] == 1
    assert rows[0]["screen_result"] == expected
    assert bool(monitor_alerts.list_alerts(p.store)) == (expected == "mismatch")


def test_shared_screen_revoked_does_not_reuse_independent_job(p, monkeypatch):
    enable(p, tokenizer=False, traceone=False)
    add(p, model=C, system_fingerprint="fp_secondary")
    process(p)

    def revoke(n):
        if n == 1:
            enable(p, screening=False, tokenizer=False, traceone=False)

    prompts = offline(p, monkeypatch, expected=C, shared=True, callback=revoke)
    rows, flags = state(p)
    assert len(prompts) == 3 and len(rows) == flags["used"] == 1
    assert rows[0].get("daily_check") and not rows[0].get("screen_result")
    assert not monitor_alerts.list_alerts(p.store)


def test_revocation_blocks_next_prompt(p, monkeypatch):
    add(p)
    process(p)

    def cancel(n):
        assert n == 1
        with p.store.db(True) as db:
            background.configure(db, {"inference_enabled": False})

    assert len(offline(p, monkeypatch, callback=cancel)) == 1
    rows, flags = state(p)
    assert rows[0]["status"] == "cancelled" and flags["used"] == 1
    assert not monitor_alerts.list_alerts(p.store)


def test_failure_is_not_retried(p, monkeypatch):
    add(p)
    process(p)
    assert len(offline(p, monkeypatch, fail=True)) == 1
    assert state(p)[0][0]["status"] == "failed" and not p._next()
    assert not monitor_alerts.list_alerts(p.store)


def test_no_silent_fallback_or_spend_when_paused(p):
    enable(p, digital=False)
    add(p)
    epoch = process(p)
    assert not p._next()
    with p.store.db() as db:
        assert not set(monitor_alerts.TEXT_WARNINGS) & set(
            monitor_alerts._allowed(p.store, db, epoch)
        )
    enable(p)
    assert not p._next()
    add(p, 2)
    process(p)
    enable(p, screening=False)
    rows, flags = state(p)
    assert not flags["used"] and rows[0]["status"] == "cancelled"
    with p.store.db() as db:
        assert set(monitor_alerts.TEXT_WARNINGS) <= set(
            monitor_alerts._allowed(p.store, db, epoch)
        )


def test_mute_only_affects_delivery(p, monkeypatch):
    with p.store.db(True) as db:
        background.configure(db, {"reminders_enabled": False})
    add(p)
    epoch = process(p)
    offline(p, monkeypatch)
    assert monitor_alerts.list_alerts(p.store)[0]["delivery_status"] == "muted"
    assert not monitor_alerts.pending_notifications(p.store, epoch)


def test_retest_warning_survives_caption_and_is_not_training_text():
    from amo.engine import without_monitor_footer
    from amo.reply_snapshot import format_snapshot

    rid = "d" * 32
    data = {
        "state": "active",
        "configured_model": A,
        "show_comparison": True,
        "previous_warning": jobs.MISMATCH,
        "model_summary": {"source": "unknown"},
        "detail_url": "http://127.0.0.1:18765/#reply/" + rid,
    }
    line = format_snapshot(data)
    assert "⚠ 上条数字复测不符" in line
    assert without_monitor_footer("answer\n" + line, rid) == "answer"
    explicit = format_snapshot(data | {"response_model": B})
    assert "⚠ 响应标识不符" in explicit and "数字复测" not in explicit
    assert "数字复测" not in format_snapshot(data | {"reply_reminders": False})
