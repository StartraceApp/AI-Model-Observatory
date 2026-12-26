"""Isolated, synthetic station runs. The subscription process is never started."""

import secrets
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from amo import background, probes, station_tasks, traceone
from amo import health_station as station
from amo import probe_queue as q
from amo import probe_transport as t
from amo.api import create_app
from amo.storage import Store, dump, now

MODEL = "gpt-6.2-sol"
_subscription, _exec = t.subscription, t._run


@pytest.fixture
def worker(tmp_path, monkeypatch):
    monkeypatch.setenv("AMO_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    monkeypatch.setattr(t, "executable", lambda **kwargs: "fake.exe")
    monkeypatch.setattr(t, "_run", lambda *a, **kw: pytest.fail("external CLI"))
    monkeypatch.setattr(
        station_tasks, "run_task", lambda *a: pytest.fail("external CLI")
    )
    store = Store(tmp_path / "db")
    with store.db(True) as db:
        background.configure(db, {"monitor_enabled": True})
    obj = probes.Probes(store)
    obj.sent = []

    @contextmanager
    def fake(model):
        def send(prompt):
            obj.sent.append(prompt)
            return '{"Q1":"PRIVATE_OUTPUT"}', 40, 20

        send.protocol = "test-v1"
        yield send

    def tokenizer(count, model, max_calls):
        for _ in range(max_calls):
            assert count("PRIVATE_TOKENIZER") == 40
        return {"status": "ok", "family": "known", "raw": "PRIVATE"}

    sdk = SimpleNamespace(
        info=lambda: {"revision": "test"},
        challenges=lambda: [{"prompt": "PRIVATE_DIGIT"}] * 3,
        analyze=lambda *a: {
            "status": "ok",
            "valid": 3,
            "counts": [300] * 3,
            "ranking": [{"model": MODEL, "raw": "PRIVATE"}],
        },
        probe_tokenizer=tokenizer,
    )
    monkeypatch.setattr(t, "subscription", fake)
    monkeypatch.setattr(probes, "_detector", lambda: sdk)
    monkeypatch.setattr(
        traceone, "analyze", lambda answer: {"status": "ok", "label": MODEL}
    )
    return obj


def request(*items, model=MODEL):
    return {
        "items": list(items),
        "model": model,
        "request_id": secrets.token_hex(16),
        "confirmed": True,
    }


def anomaly(worker, model=MODEL):
    with worker.store.db(True) as db:
        return q.create_job(db, secrets.token_hex(16), model, "repeated_mismatch")["id"]


def _numbers(worker, candidate, *, share=0.95, auto=False):
    from amo.station_verdict import _SEQUENCE_REVISION

    sdk = probes._detector()
    sdk.info = lambda: {"revision": _SEQUENCE_REVISION}
    sdk.analyze = lambda *a: {
        "status": "ok",
        "stable_lead": True,
        "valid": 3,
        "counts": [300] * 3,
        "ranking": [{"model": candidate, "share": share}],
    }
    if auto:
        anomaly(worker)
    else:
        station.request(worker, **request("digital"))
    job = worker._next()
    worker.execute(job)
    assert job["status"] == "complete" and job["calls"] == 3
    assert "_digital_cli" not in job
    return job


@pytest.mark.parametrize("enabled", [True, False])
def test_specialist_probes_keep_only_their_own_receipts(worker, monkeypatch, enabled):
    import json
    from subprocess import CompletedProcess

    requested, different = "gpt-6.3-astra", "gpt-5.6-luna"
    reports = iter([requested, None, different, requested])
    with worker.store.db(True) as db:
        background.configure(db, {"receipts_enabled": enabled})

    def run(args, **opts):
        model = next(reports)
        worker.sent.append(opts["input"])
        assert ("RUST_LOG" in opts["env"]) == enabled
        assert ("LOG_FORMAT" in opts["env"]) == enabled
        assert ("log_dir=" in " ".join(args)) == enabled
        body = "SYNTHETIC_PRIVATE_ANSWER"
        message = {
            "type": "message",
            "role": "assistant",
            "phase": "final_answer",
            "content": [{"type": "output_text", "text": body}],
        }
        completed = {
            "type": "response.completed",
            "response": {
                "status": "completed",
                "model": model,
                "id": "resp_test",
                "output": [message],
            },
        }
        stderr = (
            b"TRACE codex_api::sse::responses: SSE event: "
            + json.dumps(completed).encode()
        )
        events = [
            {"type": "item.completed", "item": {"type": "agent_message", "text": body}},
            {
                "type": "turn.completed",
                "usage": {"input_tokens": 14, "output_tokens": 5},
            },
        ]
        return CompletedProcess(
            args, 0, "\n".join(map(json.dumps, events)).encode(), stderr
        )

    monkeypatch.setattr(t, "subscription", _subscription)
    monkeypatch.setattr(t, "_run", _exec)
    monkeypatch.setattr(t.subprocess, "run", run)
    station.request(worker, **request("digital", "traceone", model=requested))
    job = worker._next()
    worker.execute(job)
    assert len(worker.sent) == 4
    public = station.snapshot(worker)["jobs"][0]
    assert "SYNTHETIC_PRIVATE" not in dump(public) and "resp_test" not in dump(public)
    digital = public["results"]["digital"]["data"]
    trace = public["results"]["traceone"]["data"]
    assert digital["receipt_total"] == 3 and trace["receipt_total"] == 1
    assert digital["reported"] == ([requested, different] if enabled else [])
    assert digital["receipts"] == (2 if enabled else 0)
    assert digital["mismatches"] == int(enabled)
    assert trace["reported"] == ([requested] if enabled else [])
    assert trace["receipts"] == int(enabled) and trace["mismatches"] == 0


def test_numeric_compare_crosses_manual_and_automatic_without_new_calls(worker):
    from amo import monitor_alerts, monitor_notify

    other = "gpt-6.2-astra"
    worker.configure(enabled=True, auto=True, limit=1, digital=True, tokenizer=False)
    assert "number_comparison" not in _numbers(worker, MODEL)
    automatic = _numbers(worker, other, auto=True)
    again = _numbers(worker, other)
    assert automatic["automatic"] and not again["automatic"]
    assert again["number_comparison"]["prior_lead"] == other
    evidence = {"model": MODEL, "prior_lead": MODEL, "current_lead": other}
    assert automatic["number_comparison"] == evidence
    (alert,) = monitor_alerts.list_alerts(worker.store)
    assert alert["kind"] == "digital_preference_change"
    assert alert["evidence"] == evidence
    assert other in monitor_notify._body(alert["kind"], evidence)
    assert len(worker.sent) == 9 and not worker._next()
    with worker.store.db() as db:
        assert q.options(db)["used"] == 1
        start = q.setting(db, "monitor_since")
    assert len(monitor_alerts.pending_notifications(worker.store, start)) == 1
    assert not monitor_alerts.pending_notifications(worker.store, start)
    for public in (station.snapshot(worker), worker.snapshot()):
        assert not any(
            x in dump(public) for x in ("PRIVATE_", "test-v1", "_digital_cli")
        )


@pytest.mark.parametrize(
    "boundary",
    ["weak", "version", "bank", "deleted", "restart", "drift", "mute", "receipts"],
)
def test_numeric_compare_respects_boundaries(worker, boundary):
    from amo import monitor_alerts

    prior = _numbers(worker, MODEL)
    if boundary == "weak":
        assert "number_comparison" not in _numbers(worker, MODEL, share=0.5)
    with worker.store.db(True) as db:
        epoch = q.setting(db, "monitor_since")
        if boundary == "version":
            cursor = "bg:numeric-check:" + worker.store.key(epoch, MODEL)
            q.put(db, cursor, q.get(db, cursor) | {"protocol": "other-cli"})
        if boundary == "bank":
            prior["results"]["digital"]["data"]["revision"] = "other-bank"
            q.save(db, prior)
        if boundary == "deleted":
            db.execute("DELETE FROM cursors WHERE id=?", (q.PREFIX + prior["id"],))
        if boundary == "restart":
            background.configure(db, {"monitor_enabled": False})
            background.configure(db, {"monitor_enabled": True})
        if boundary in ("drift", "mute", "receipts"):
            option = "reminders" if boundary == "mute" else boundary
            background.configure(db, {option + "_enabled": False})
    after = _numbers(worker, "gpt-6.2-astra")
    assert ("number_comparison" in after) == (boundary in ("drift", "mute", "receipts"))
    assert len(monitor_alerts.list_alerts(worker.store)) == int(
        boundary in ("mute", "receipts")
    )
    assert len(monitor_alerts.pending_notifications(worker.store, epoch)) == int(
        boundary == "receipts"
    )


def test_station_all_progress_and_redaction_without_permanent_consent(
    worker, monkeypatch
):
    def advanced(kind, model, root, before, after, cancelled):
        assert model == MODEL and root == worker.store.root and not cancelled()
        for turn in range(station.COSTS[kind]):
            before()
            snap = station.snapshot(worker)
            result = snap["jobs"][0]["results"][kind]
            assert result["status"] == "running" and result["calls"] == turn + 1
            assert snap["config"]["busy"]
            after(40, 20)
        return {"status": "ok", "leader": model}

    monkeypatch.setattr(station_tasks, "run_task", advanced)
    payload = request(*(k for k in station.COSTS if k != "continuity"))
    uid = station.request(worker, **payload)
    assert station.snapshot(worker)["config"]["ready"]
    worker.execute(worker._next())
    state = station.snapshot(worker)
    assert not state["config"]["enabled"] and not state["config"]["busy"]
    assert state["config"]["remaining"] == 1 and state["gray_generic"]
    job = state["jobs"][0]
    assert "pair" not in state["costs"] and not state["pair_models"]
    assert job["maximum"] == job["calls"] == 26 and job["maximum_responses"] == 29
    assert job["input_tokens"] == 26 * 40 and job["output_tokens"] == 26 * 20
    assert len(worker.sent) == 17 and job["id"] == uid and job["status"] == "partial"
    for kind, result in job["results"].items():
        assert result["status"] == ("insufficient" if kind == "gray" else "ok")
        assert result["calls"] == station.COSTS[kind]
    assert job["results"]["gray"]["data"]["verdict"] == "incomplete"
    assert job["results"]["traceone"]["data"]["label"] == MODEL
    assert "PRIVATE" not in dump(job) and not worker.snapshot()["jobs"]
    assert station.request(worker, **payload) == uid and worker._next() is None
    # Retrying with a new request ID is explicit and has no daily ceiling.
    for _ in range(4):
        station.request(worker, **request("digital"))
        worker.execute(worker._next())
    assert len(station.snapshot(worker)["jobs"]) == 5


@pytest.mark.parametrize("items", [("continuity",), ("traceone", "continuity")])
def test_fixed_probe_can_notify_before_fifth_without_extra_calls(
    worker, monkeypatch, items
):
    from amo import monitor_alerts, same_history, same_name

    monkeypatch.setattr(same_history, "protocol", lambda cli: "test-v1")
    k = len(same_name._profiles())
    counts = []

    def feature(answer):
        i = len(worker.sent)
        counts.append(len(monitor_alerts.list_alerts(worker.store)))
        if i == 8:
            job = station.snapshot(worker)["jobs"][0]
            assert job["results"]["continuity"]["status"] == "running"
            assert job["calls"] == 8 - 5
        score = [0] + [0.5] * k + [0.0] * k + [float(j == i % 10) for j in range(10)]
        if i > 5:
            score[0] = 1
            score[1] = 0.01
            score[k + 2] = 0.2
        return score

    monkeypatch.setattr(same_name, "feature", feature)
    for _ in range(2):
        station.request(worker, **request(*items))
        worker.execute(worker._next())
    job = station.snapshot(worker)["jobs"][0]
    assert len(worker.sent) == 10 and job["calls"] == job["maximum"] == 5
    assert counts == [0] * 7 + [1] * 3
    assert job["results"]["continuity"]["data"]["risk"] == "repeated"
    (alert,) = monitor_alerts.list_alerts(worker.store)
    assert alert["evidence"]["risk"] == "early"
    assert not worker._next()
    with worker.store.db() as db:
        assert q.options(db)["used"] == 0


def test_fixed_probe_shared_accounting_and_sealed_reference(worker, monkeypatch):
    from amo import same_history, same_name

    monkeypatch.setattr(same_history, "protocol", lambda cli: "test-v1")
    monkeypatch.setattr(same_name, "feature", lambda a: [0] + [0.15] * 32)
    for items, status in [
        (("continuity", "traceone"), "baseline"),
        (("continuity",), "stable"),
        (("traceone", "continuity"), "stable"),
    ]:
        payload = request(*items)
        uid = station.request(worker, **payload)
        worker.execute(worker._next())
        snap = station.snapshot(worker)
        job = snap["jobs"][0]
        assert job["maximum"] == job["calls"] == len(worker.sent) == 5
        assert job["results"]["continuity"]["calls"] == 5 - int("traceone" in items)
        assert job["results"]["continuity"]["data"]["status"] == status
        assert snap["continuity"][MODEL]["baseline"] == 5
        assert "0.15,0.15" not in dump(snap) and "PRIVATE" not in dump(snap)
        assert station.request(worker, **payload) == uid and worker._next() is None
        assert worker.sent == [traceone.prompt()] * 5
        worker.sent.clear()
    station.request(worker, **request(*station.COSTS))
    job = worker._next()
    assert job["maximum"] == 30 and job["maximum_responses"] == 33


def test_fixed_probe_missing_data_and_interruption(worker, monkeypatch):
    from amo import same_history

    monkeypatch.setattr(same_history, "protocol", lambda cli: "test-v1")
    station.request(worker, **request("continuity"))
    worker.execute(worker._next())
    snap = station.snapshot(worker)
    assert snap["continuity"][MODEL]["status"] == "insufficient"
    assert not snap["continuity"][MODEL]["baseline_at"]
    assert len(worker.sent) == 5 and "PRIVATE" not in dump(snap)
    uid = station.request(worker, **request("continuity"))

    @contextmanager
    def interrupted(model):
        def send(prompt):
            worker.sent.append(prompt)
            if len(worker.sent) == 10:
                station.cancel(worker, uid)
            return "PRIVATE", 30, 1

        send.protocol = "test-v1"
        yield send

    monkeypatch.setattr(t, "subscription", interrupted)
    worker.execute(worker._next())
    assert station.snapshot(worker)["jobs"][0]["status"] == "cancelled"
    assert station.snapshot(worker)["continuity"] == snap["continuity"]


def test_authorized_single_trace_does_not_add_subscriptions(worker, monkeypatch):
    from amo import same_history, same_name

    monkeypatch.setattr(same_history, "protocol", lambda cli: "test-v1")
    monkeypatch.setattr(same_name, "feature", lambda a: [0] + [0.25] * 32)
    worker.configure(
        enabled=True, auto=True, limit=1, digital=False, tokenizer=False, traceone=True
    )
    anomaly(worker)
    auto = worker._next()
    worker.execute(auto)
    assert auto["automatic"] and auto["calls"] == 1
    assert station.snapshot(worker)["continuity"][MODEL]["collected"] == 1
    for _ in range(4):
        station.request(worker, **request("traceone"))
        worker.execute(worker._next())
    state = station.snapshot(worker)
    assert state["continuity"][MODEL]["status"] == "baseline"
    assert worker.sent == [traceone.prompt()] * 5
    assert state["config"]["remaining"] == 0
    anomaly(worker)
    assert worker._next() is None


@pytest.mark.parametrize("cause", ["stop", "reset", "timeout"])
def test_station_stops_after_current_prompt(worker, monkeypatch, cause):
    uid = station.request(worker, **request("digital", "gray", "route"))

    @contextmanager
    def fake(model):
        def send(prompt):
            worker.sent.append(prompt)
            if cause == "stop":
                station.cancel(worker, uid)
            elif cause == "reset":
                with worker.store.db(True) as db:
                    background.reset_epoch(db)
            else:
                raise t.ProbeError("timeout")
            return "PRIVATE", 30, 1

        yield send

    monkeypatch.setattr(t, "subscription", fake)
    worker.execute(worker._next())
    job = station.snapshot(worker)["jobs"][0]
    assert job["calls"] == len(worker.sent) == 1
    assert job["status"] == ("failed" if cause == "timeout" else "cancelled")
    assert all(
        job["results"][key]["status"] == "cancelled" for key in ("gray", "route")
    )
    assert not worker._next()


@pytest.mark.parametrize("kind", ["station", "closed_book", "automatic"])
def test_monitor_toggle_only_preserves_standalone_checks(worker, monkeypatch, kind):
    worker.configure(enabled=True, auto=True, limit=1)
    if kind == "station":
        station.request(worker, **request("digital"))
    elif kind == "closed_book":
        worker.gray_request("knowledge-2026-12-v1", MODEL)
    else:
        anomaly(worker)

    @contextmanager
    def fake(model):
        def send(prompt):
            worker.sent.append(prompt)
            with worker.store.db(True) as db:
                background.configure(db, {"monitor_enabled": len(worker.sent) != 1})
            return '{"Q1":"703"}', 30, 1

        yield send

    monkeypatch.setattr(t, "subscription", fake)
    job = worker._next()
    worker.execute(job)
    assert len(worker.sent) == (3 if kind == "station" else 1)
    with worker.store.db() as db:
        saved = q.get(db, q.PREFIX + job["id"])
        assert saved["status"] == ("cancelled" if kind == "automatic" else "complete")
        assert q.options(db)["used"] == int(kind == "automatic")
        assert worker.store.settings(db)["monitor_enabled"] == (kind == "station")
    assert not worker._next()


def test_clear_data_stops_station_and_does_not_restore_job(worker, monkeypatch):
    monkeypatch.setattr(probes.Probes, "_work", lambda obj: None)
    with TestClient(
        create_app(worker.store, 18765), base_url="http://127.0.0.1:18765"
    ) as client:
        auth = client.post("/api/pair", json={"code": worker.store.pairing()}).json()
        client.headers["authorization"] = "Bearer " + auth["token"]

        @contextmanager
        def fake(model):
            def send(prompt):
                worker.sent.append(prompt)
                assert client.delete("/api/data?confirm=CLEAR").is_success
                return "PRIVATE", 30, 1

            yield send

        monkeypatch.setattr(t, "subscription", fake)
        station.request(worker, **request("digital"))
        worker.execute(worker._next())
        assert worker.sent == ["PRIVATE_DIGIT"]
        assert not station.snapshot(worker)["jobs"] and not worker._next()


def test_manual_run_without_monitor_never_enables_collection_or_auto(worker):
    with worker.store.db(True) as db:
        background.configure(
            db,
            {
                "monitor_enabled": False,
                "rollouts_enabled": False,
                "receipts_enabled": False,
                "store_vectors": True,
            },
        )
    worker.configure(enabled=True, auto=True, limit=1)
    anomaly(worker)
    assert worker._next() is None
    assert station.snapshot(worker)["config"]["ready"]
    station.request(worker, **request("digital"))
    worker.execute(worker._next())
    assert station.snapshot(worker)["jobs"][0]["status"] == "complete"
    assert len(worker.sent) == 3
    assert worker._next() is None
    with worker.store.db() as db:
        assert q.options(db)["used"] == 0
        assert not worker.store.settings(db)["monitor_enabled"]


def test_station_deduplicates_clicks_rejects_conflicts_and_restart(worker):
    body = request("digital")
    with ThreadPoolExecutor(4) as pool:
        ids = set(pool.map(lambda _: station.request(worker, **body), range(6)))
    assert len(ids) == 1
    with pytest.raises(ValueError):
        station.request(worker, **(body | {"items": ["tokenizer"]}))
    with pytest.raises(PermissionError):
        station.request(worker, **request("gray"))
    worker.stop.set()
    worker.open()
    worker.close()
    previous = station.snapshot(worker)["jobs"][0]
    assert previous["error"] == "interrupted"
    assert previous["results"]["digital"]["status"] == "cancelled"
    assert station.request(worker, **body) in ids
    assert not worker._next() and not worker.sent


@pytest.mark.parametrize(
    ("digital", "tokenizer", "trace", "calls"),
    [
        (True, False, False, 3),
        (False, True, False, 12),
        (False, False, True, 1),
        (True, True, True, 15),
        (False, True, True, 13),
    ],
)
def test_automatic_selections_never_change_manual_defaults_or_share_quota(
    worker, digital, tokenizer, trace, calls
):
    worker.configure(
        enabled=True,
        auto=True,
        limit=1,
        digital=digital,
        tokenizer=tokenizer,
        traceone=trace,
    )
    anomaly(worker)
    first = worker._next()
    worker.execute(first)
    assert len(worker.sent) == calls and first["status"] == "complete"
    assert worker.sent.count("PRIVATE_DIGIT") == 3 * int(digital)
    assert worker.sent.count(traceone.prompt()) == int(trace)
    second = anomaly(worker)
    assert worker._next() is None
    worker.sent.clear()
    worker.request(job_id=second)
    job = worker._next()
    assert not job["automatic"]
    worker.execute(job)
    assert len(worker.sent) == 15 and traceone.prompt() not in worker.sent
    assert worker.sent.count("PRIVATE_TOKENIZER") == 12
    station.request(worker, **request("traceone"))
    worker.execute(worker._next())
    assert worker.sent[-1] == traceone.prompt()
    with worker.store.db() as db:
        assert q.options(db)["used"] == 1 and q.options(db)["remaining"] == 0


def test_auto_trace_only_skips_unknown_without_debit_and_no_retroactive_expansion(
    worker,
    monkeypatch,
):
    stamp = q.now()
    monkeypatch.setattr(q, "now", lambda: stamp)
    worker.configure(
        enabled=True, auto=True, limit=1, digital=False, tokenizer=False, traceone=True
    )
    anomaly(worker, "gpt-99-unknown")
    assert worker._next() is None
    with worker.store.db() as db:
        assert q.options(db)["remaining"] == 1
    worker.configure(enabled=True, auto=True, limit=1)
    assert worker._next() is None
    anomaly(worker)
    assert worker._next()["automatic"]


def test_trace_grant_does_not_expand_existing_job_on_same_clock_tick(
    worker, monkeypatch
):
    stamp = q.now()
    monkeypatch.setattr(q, "now", lambda: stamp)
    worker.configure(enabled=True, auto=True, limit=2, digital=True, tokenizer=False)
    anomaly(worker)
    worker.configure(
        enabled=True, auto=True, limit=2, digital=True, tokenizer=False, traceone=True
    )
    old = worker._next()
    assert old["run_digital"] and not old.get("trace_consent")
    worker.execute(old)
    assert len(worker.sent) == 3
    anomaly(worker)
    assert worker._next().get("trace_consent")


@pytest.mark.parametrize("request_kind", ["auto", "manual", "queued_manual"])
@pytest.mark.parametrize("regrant", [True, False])
def test_trace_authorization_at_send(worker, monkeypatch, request_kind, regrant):
    stamp = q.now()
    monkeypatch.setattr(q, "now", lambda: stamp)
    mode = {
        "enabled": True,
        "auto": True,
        "limit": 2,
        "digital": True,
        "tokenizer": False,
    }
    if request_kind == "queued_manual":
        worker.configure(**mode)
        earlier = anomaly(worker)
    worker.configure(**mode, traceone=True)
    if request_kind == "auto":
        anomaly(worker)
    elif request_kind == "manual":
        worker.request(model=MODEL, traceone=True)
    else:
        # This explicit grant must work even if the anomaly predates it.
        worker.request(job_id=earlier, traceone=True)
    job = worker._next()
    assert job["trace_consent"] == stamp
    if regrant:
        worker.configure(**mode, traceone=False)
    worker.configure(**mode, traceone=True)
    worker.execute(job)
    assert worker.sent.count(traceone.prompt()) == int(not regrant)
    assert job["calls"] == len(worker.sent)
    if regrant:
        assert job["error"] == "policy" and job["calls"] == 3
    public = worker.snapshot()
    assert not {"_auto_epoch", "_trace_epoch", "trace_consent"} & set(public["jobs"][0])
    assert public["config"]["used"] == int(request_kind == "auto")


def test_running_auto_rechecks_grant_before_send(worker, monkeypatch):
    stamp = q.now()
    monkeypatch.setattr(q, "now", lambda: stamp)
    mode = {
        "enabled": True,
        "auto": True,
        "limit": 2,
        "tokenizer": False,
        "traceone": True,
    }
    worker.configure(**mode, digital=True)
    anomaly(worker)
    old = worker._next()
    worker.configure(**mode, digital=False)
    worker.configure(**mode, digital=True)
    worker.execute(old)
    assert old["error"] == "policy" and old["calls"] == 0
    assert not worker.sent
    anomaly(worker)
    fresh = worker._next()
    worker.execute(fresh)
    assert fresh["status"] == "complete" and fresh["calls"] == 4
    assert len(worker.sent) == 4
    assert worker.snapshot()["config"]["used"] == 2


def test_switching_off_automatic_policy_does_not_revoke_one_shot_station(worker):
    worker.configure(enabled=True, auto=True, limit=1)
    station.request(worker, **request("digital"))
    worker.configure(enabled=False, auto=False, limit=1)
    worker.execute(worker._next())
    state = station.snapshot(worker)
    assert state["jobs"][0]["status"] == "complete"
    assert len(worker.sent) == 3
    assert not state["config"]["auto"] and state["config"]["used"] == 0


def test_no_automatic_work_after_deselecting_a_running_check(worker, monkeypatch):
    worker.configure(enabled=True, auto=True, limit=1)
    anomaly(worker)

    @contextmanager
    def fake(model):
        def send(prompt):
            worker.sent.append(prompt)
            worker.configure(enabled=True, auto=True, limit=1, digital=False)
            return "PRIVATE", 40, 20

        yield send

    monkeypatch.setattr(t, "subscription", fake)
    worker.execute(worker._next())
    assert worker.sent == ["PRIVATE_DIGIT"]
    assert worker.snapshot()["jobs"][0]["error"] == "policy"
    assert worker._next() is None


def test_old_counter_keeps_auto_and_ignores_known_manual(worker):
    with worker.store.db(True) as db:
        q.set_value(
            db, q.MODE, {"enabled": True, "auto": True, "limit": 2, "since": now()}
        )
        q.set_value(db, q.USAGE, {"used": 2, "date": q.today()})
        for auto in (False, True):
            job = q.create_job(db, secrets.token_hex(16), MODEL, "repeated_mismatch")
            job.update(day=q.today(), status="failed", automatic=auto)
            q.save(db, job)
        opts = q.options(db)
        assert opts["used"] == opts["remaining"] == 1
        assert opts["digital"] and opts["tokenizer"] and not opts["traceone"]
    worker.request(model=MODEL)
    worker.execute(worker._next())
    with worker.store.db() as db:
        assert q.options(db)["used"] == 1
    anomaly(worker)
    assert worker._next()["automatic"]
    with worker.store.db() as db:
        assert q.options(db)["used"] == 2


def test_retired_pair_keeps_reports_without_sending_more_questions(worker):
    with pytest.raises(ValueError):
        station.request(worker, **request("digital", "pair"))
    assert not worker.sent and not station.snapshot(worker)["jobs"]
    # Simulate an old queued job. An unsupported item never reaches the CLI.
    station.request(worker, **request("digital"))
    job = worker._next()
    job["items"].append("pair")
    job["results"]["pair"] = {"status": "pending", "calls": 0}
    worker.execute(job)
    saved = station.snapshot(worker)["jobs"][0]
    assert saved["results"]["pair"] == {"status": "unsupported", "calls": 0}
    assert len(worker.sent) == 3 and saved["results"]["digital"]["status"] == "ok"
    old = {"status": "ok", "calls": 2, "data": {"leader": MODEL, "share": 0.6}}
    with worker.store.db(True) as db:
        job = q.create_job(db, secrets.token_hex(16), MODEL, q.STATION)
        job.update(items=["pair"], results={"pair": old}, status="complete", calls=2)
        q.save(db, job)
    assert station.snapshot(worker)["jobs"][0]["results"]["pair"] == old


def test_station_api_consent_validation_and_stop(worker, monkeypatch):
    monkeypatch.setattr(probes.Probes, "_work", lambda obj: None)
    path = "/api/probes/station"
    body = request("digital", "traceone", model="gpt-99-other")
    with TestClient(
        create_app(worker.store, 18765), base_url="http://127.0.0.1:18765"
    ) as c:
        assert c.get(path).status_code == 401
        assert c.post(path + "/run", json=body).status_code == 401
        auth = c.post("/api/pair", json={"code": worker.store.pairing()}).json()
        c.headers["authorization"] = "Bearer " + auth["token"]
        for invalid in (
            {"items": []},
            {"items": ["bad"]},
            {"items": ["pair"]},
            {"items": ["digital", "pair"], "model": MODEL},
            {"items": ["digital", "digital"]},
            {"prompt": "custom"},
            {"confirmed": False},
            {"confirmed": 1},
            {"request_id": "repeat"},
            {"model": "--bad"},
        ):
            assert c.post(path + "/run", json=body | invalid).status_code == 422
        assert not c.get(path).json()["jobs"]
        state = c.post(path + "/run", json=body).json()
        job = state["jobs"][0]
        assert job["maximum"] == 3 and job["status"] == "scheduled"
        assert "pair" not in job["results"]
        assert job["results"]["traceone"]["status"] == "unsupported"
        assert c.post(path + "/run", json=request("digital")).status_code == 409
        cancelled = c.post(path + "/stop", json={"job_id": job["id"]}).json()
        assert cancelled["jobs"][0]["status"] == "cancelled"
        assert not cancelled["config"]["busy"]
        assert not worker._next() and not worker.sent
        bad = {
            "enabled": True,
            "auto": True,
            "limit": 1,
            "digital": False,
            "tokenizer": False,
        }
        assert c.post("/api/probes/config", json=bad).status_code == 422
