"""Isolated synthetic events and fake CLI only. Never use the developer subscription."""

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from amo import background, monitor_alerts, probes
from amo import probe_queue as q
from amo import probe_transport as t
from amo.api import create_app
from amo.storage import Store, dump, now

MODEL = "gpt-6.3-astra"
ALT = "gpt-6.2-sol"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("AMO_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    monkeypatch.setattr(t, "executable", lambda **kwargs: "fake.exe")
    monkeypatch.setattr(t, "_run", lambda *a, **kw: pytest.fail("external CLI"))


@pytest.fixture
def p(tmp_path):
    s = Store(tmp_path / "sandbox")
    with s.db(True) as db:
        background.configure(db, {"monitor_enabled": True})
    obj = probes.Probes(s)
    obj.configure(enabled=True, auto=True, limit=1)
    return obj


def add(p, rid, fp=None, body=None, thread="abc", **extra):
    s = p.store
    at = now()
    r = {
        "training_message": "turn-" + rid,
        "training_thread": thread,
        "metadata": {
            "background_main": True,
            "rollout_audited": True,
            "configured_model": MODEL,
        },
        "timing": {"started_at": at},
        "requested_models": [MODEL],
        "system_fingerprint": fp,
        "response_model": body,
        "features": {},
    }
    r.update(extra)
    with s.db(True) as db:
        db.execute(
            """INSERT INTO replies(id,client,source,conversation_id,message_id,observed_at,
                    updated_at,sequence,phase,profile,record,raw) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                rid,
                "codex",
                "live",
                thread,
                rid,
                at,
                at,
                1,
                "final",
                "test",
                dump(r),
                "PRIVATE",
            ),
        )
        return q.setting(db, "monitor_since")


def queue(p):
    with p.store.db() as db:
        return q.jobs(db)


def test_new_fingerprints_only_once_with_trust_and_no_backfill(p):
    epoch = add(p, "historic", "fp_old")
    with p.store.db(True) as db:
        db.execute("DELETE FROM cursors WHERE id=?", (q.WATCH,))
        q.prime(db)
    add(p, "a", "fp_new")
    add(p, "b", "fp_new")
    add(p, "c", "bad fingerprint")
    add(p, "d", "fp_mixed", routing_conflict=True)
    add(p, "f", "fp_other", metadata={"rollout_audited": False})
    add(p, "g", "fp_bad", requested_models=[ALT, MODEL])
    add(p, "h", "a" * 32)
    add(p, "i", "fp_conflict", fingerprint_conflict=True)
    q.discover(p.store, epoch)
    q.discover(p.store, epoch)
    assert {j["fingerprint"] for j in queue(p)} == {"fp_new", "a" * 32}
    with p.store.db(True) as db:
        q.forget_reply(db, "h")
        db.execute("DELETE FROM replies WHERE id='h'")
    job = p._next()
    assert job["automatic"] and job["reason"] == "new_fingerprint"
    assert job["reply_id"] == "a" and len(queue(p)) == 1


def test_backend_history_records_returns_without_recharging(p):
    a = "bc19ba97cbe016479903222bb1578db6"
    b = "73542ed2c8053d571c85d712aa4ac397"
    for i, fp in enumerate([a, a, b, None, a, b]):
        epoch = add(p, str(i), fp, body=MODEL)
    q.discover(p.store, epoch)
    with p.store.db() as db:
        history = q.backend_history(db)
        assert history["receipts"] == 6 and history["with_id"] == 5
        assert history["changes"] == 3
        assert [(e["kind"], e["before"], e["after"]) for e in history["events"]] == [
            ("return", a, b),
            ("return", b, a),
            ("change", a, b),
            ("first", None, a),
        ]
        assert q.options(db)["used"] == 0
    assert len(queue(p)) == 2
    assert "PRIVATE" not in dump(history)
    with p.store.db(True) as db:
        db.execute("DELETE FROM replies WHERE id='4'")
        assert q.backend_history(db)["changes"] == 1


def test_backend_history_never_compares_different_requests_or_bad_signals(p):
    add(p, "1", "fp_1", body=MODEL)
    add(p, "2", "fp_2", body=MODEL, requested_models=[ALT])
    add(p, "3", "fp_3", body=ALT)
    add(p, "4", "fp_4", body=MODEL, requested_models=[MODEL, ALT])
    add(p, "5", "fp_5", body=MODEL, fingerprint_conflict=True)
    add(p, "6", "fp_6", body=MODEL, response_header_model=ALT)
    add(p, "7", "fp_7", body=MODEL, metadata={"background_main": False})
    add(p, "8", "fp_secret", body=MODEL)
    add(p, "9", None)
    with p.store.db(True) as db:
        result = q.backend_history(db)
        assert result["receipts"] == 7 and result["with_id"] == 4
        assert (
            result["changes"] == 0
            and result["conflicts"] == 2
            and result["unassigned"] == 1
        )
        assert all(j["kind"] == "first" for j in result["events"])
        assert "fp_secret" not in dump(result)
        background.configure(db, {"rollouts_enabled": False})
        assert q.backend_history(db) == result
        background.configure(db, {"receipts_enabled": False})
        assert q.backend_history(db) is None


def test_main_final_backend_id_survives_assistance_but_not_conflicts(p):
    meta = {"background_main": True, "rollout_audited": True, "assisted": True}
    epoch = add(p, "main", "fp_main", metadata=meta)
    add(p, "conflict", "fp_bad", metadata=meta, reported_models=[ALT, MODEL])
    add(p, "child", "fp_child", metadata={**meta, "background_main": False})
    q.discover(p.store, epoch)
    assert [j["fingerprint"] for j in queue(p)] == ["fp_main"]


def test_three_uninterrupted_receipt_mismatches(p):
    for i, val in enumerate([ALT, ALT, MODEL, ALT, ALT]):
        epoch = add(p, str(i), body=val)
    add(p, "different", body=ALT, thread="other")
    monitor_alerts.update_alerts(p.store, epoch)
    q.discover(p.store, epoch)
    assert not queue(p)
    add(p, "last", body=ALT)
    add(p, "again", body=ALT)
    monitor_alerts.update_alerts(p.store, epoch)
    q.discover(p.store, epoch)
    assert [(j["reason"], j["reply_id"]) for j in queue(p)] == [
        ("repeated_mismatch", "last")
    ]


def test_behavior_alert_triggers_only_with_its_anchor(p):
    epoch = add(p, "match")
    with p.store.db(True) as db:
        monitor_alerts._save(
            p.store,
            db,
            "suspected_fingerprint_mismatch",
            "x",
            now(),
            "behavior",
            {"requested": MODEL},
            ["match"],
            "match",
            datetime.fromisoformat(epoch),
        )
    q.discover(p.store, epoch)
    assert p._next()["reason"] == "fingerprint_mismatch"


@pytest.mark.parametrize(
    "pause",
    [{"monitor_enabled": False}, {"store_vectors": True}, {"receipts_enabled": False}],
)
def test_pause_cancels_queue_no_disabled_replay(p, pause):
    epoch = add(p, "before", "fp_before")
    q.discover(p.store, epoch)
    with p.store.db(True) as db:
        background.configure(db, pause)
    epoch = add(p, "during", "fp_during")
    assert p._next() is None
    with p.store.db(True) as db:
        background.configure(db, {k: not v for k, v in pause.items()})
        epoch = q.setting(db, "monitor_since")
    q.discover(p.store, epoch)
    assert p._next() is None and queue(p)[0]["status"] == "cancelled"


def test_rollout_toggle_preserves_receipt_alerts_and_authorized_queue(p):
    with p.store.db(True) as db:
        background.configure(db, {"rollouts_enabled": False})
    main = {"background_main": True, "receipt_audited": True, "configured_model": MODEL}
    for i in range(3):
        epoch = add(p, str(i), body=ALT, metadata=main)
    assert [a["kind"] for a in monitor_alerts.update_alerts(p.store, epoch)] == [
        "response_mismatch"
    ] * 3
    q.discover(p.store, epoch)
    with p.store.db(True) as db:
        background.configure(db, {"rollouts_enabled": True})
        background.configure(db, {"rollouts_enabled": False})
    assert p._next()["reason"] == "repeated_mismatch"
    with p.store.db() as db:
        assert q.options(db)["remaining"] == 0


def test_pause_and_resume_in_one_clock_tick(p, monkeypatch):
    import sys

    tick = now()
    for module in (sys.modules[__name__], background, q):
        monkeypatch.setattr(module, "now", lambda: tick)
    with p.store.db(True) as db:
        background.configure(db, {"monitor_enabled": False})
    add(p, "paused", "fp_paused")
    with p.store.db(True) as db:
        background.configure(db, {"monitor_enabled": True})
    epoch = add(p, "new", "fp_after")
    q.discover(p.store, epoch)
    assert [item["reply_id"] for item in queue(p)] == ["new"]


def test_disabled_until_authorized_and_no_stale_work(p):
    p.configure(enabled=False, auto=False, limit=1)
    epoch = add(p, "old", "fp_old")
    q.discover(p.store, epoch)
    assert p._next() is None
    p.configure(enabled=True, auto=True, limit=1)
    assert p._next() is None
    add(p, "new", "fp_new")
    q.discover(p.store, epoch)
    assert p._next()["reply_id"] == "new"


def test_atomic_and_no_retry_on_restart(p, monkeypatch):
    def request(_):
        try:
            p.request(model=MODEL)
            return True
        except PermissionError:
            return False

    monkeypatch.setattr(p, "_bank", lambda: True)
    with ThreadPoolExecutor(4) as pool:
        assert sum(pool.map(request, range(6))) == 1
    assert p._next()
    p.stop.set()
    p.open()
    p.close()
    assert queue(p)[0]["error"] == "interrupted" and len(queue(p)) == 1
    assert request(1) and not request(2)
    p.configure(enabled=False, auto=False, limit=1)
    p.configure(enabled=True, auto=True, limit=1)
    assert request(1)
    with p.store.db() as db:
        assert q.options(db)["used"] == 0


@pytest.mark.parametrize("mode", ["ok", "stop", "error", "over", "day"])
def test_count_before_each_call_no_raw_or_retry(p, monkeypatch, mode):
    calls = []

    @contextmanager
    def sub(model):
        assert model == MODEL

        def send(text):
            calls.append(text)
            if mode == "error":
                raise t.ProbeError("timeout")
            if mode == "stop":
                p.configure(enabled=False, auto=False, limit=1)
            if mode == "day":
                monkeypatch.setattr(q, "today", lambda: "2099-02-03")
            return "SENSITIVE-OUTPUT", 100, 3

        yield send

    def tokenizer(count, model, max_calls):
        assert max_calls == 12
        for _ in range(12 + int(mode == "over")):
            assert count("TOKENIZER-TEXT") == 100
        return {
            "status": "ok",
            "calls": 12,
            "family": "test",
            "match": True,
            "share": 1,
            "raw": "SENSITIVE",
        }

    sdk = SimpleNamespace(
        info=lambda: {"revision": "test"},
        challenges=lambda: [{"prompt": "SENSITIVE-INPUT"}] * 3,
        analyze=lambda *args: {
            "valid": 3,
            "counts": [300] * 3,
            "ranking": [{"model": MODEL, "raw": "SENSITIVE"}],
            "status": "ok",
        },
        probe_tokenizer=tokenizer,
    )
    monkeypatch.setattr(t, "subscription", sub)
    monkeypatch.setattr(probes, "_detector", lambda: sdk)
    if mode == "day":
        q.discover(p.store, add(p, "day", "fp_day"))
    else:
        p.request(model=MODEL)
    p.execute(p._next())
    job = queue(p)[0]
    assert len(calls) == job["calls"] == (15 if mode in ("ok", "over") else 1)
    assert (
        job["status"]
        == {
            "ok": "complete",
            "over": "partial",
            "day": "failed",
            "error": "failed",
            "stop": "cancelled",
        }[mode]
    )
    assert "SENSITIVE" not in dump(job) and "TOKENIZER-TEXT" not in dump(job)
    assert p._next() is None


def test_cli_parse_and_environment(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "never-pass")
    assert "OPENAI_API_KEY" not in t._env()

    def cli(*events):
        out = b"\n".join(json.dumps(e).encode() for e in events)
        return SimpleNamespace(stdout=out, returncode=0)

    a = {"type": "item.completed", "item": {"type": "agent_message", "text": "sample"}}
    b = {"type": "turn.completed", "usage": {"input_tokens": 12, "output_tokens": 2}}
    assert t._parse(cli(a, b)) == ("sample", 12, 2)
    for x in (
        cli(a),
        cli(b),
        cli(a, a, b),
        cli(a, b, {"type": "error"}),
        cli(a, b, {"type": "model.rerouted"}),
        cli(a, {"type": "turn.completed"}),
    ):
        with pytest.raises(t.ProbeError):
            t._parse(x)


PACK = "knowledge-2026-12-v1"


def test_closed_book_manual_request_does_not_resume_monitor(p):
    with p.store.db(True) as db:
        background.configure(db, {"monitor_enabled": False, "receipts_enabled": False})
    assert p.gray_status()["ready"]
    uid = p.gray_request(PACK, MODEL)
    assert p._next()["id"] == uid
    with p.store.db() as db:
        assert not q.policy(db) and not Store.settings(db)["monitor_enabled"]
        assert q.options(db)["used"] == 0


def test_one_click_grades_without_charging_auto_quota(p, monkeypatch):
    from amo.gray_lab import student_prompt

    add(p, "latest", body=ALT)
    state = p.gray_status()
    assert state["model"] == MODEL and state["job"] is None and state["ready"]
    prompts = []

    @contextmanager
    def fake(model):
        assert model == MODEL

        def send(prompt):
            prompts.append(prompt)
            return dump({"Q1": "703", "Q2": "不知道", "Q3": "PRIVATE_ANSWER"}), 200, 12

        yield send

    monkeypatch.setattr(t, "subscription", fake)
    uid = p.gray_request(PACK, MODEL)
    assert p.gray_status(uid)["reason"] == "busy"
    with pytest.raises(PermissionError):
        p.request(model=MODEL)
    p.execute(p._next())
    assert prompts == [student_prompt(PACK)]
    assert "PRIVATE" not in prompts[0] and "https://" not in prompts[0]
    result = p.gray_status()
    assert result["job"]["status"] == "complete" and result["job"]["calls"] == 1
    assert result["ready"] and result["remaining"] == 1
    assert result["job"]["score"]["groups"]["control"]["correct"] == 1
    assert "PRIVATE_ANSWER" not in dump(queue(p))
    assert not p.snapshot()["jobs"]
    assert not p._next()
    assert probes.Probes(p.store).gray_status(uid) == result


def test_one_click_invalid_answer_stops_and_does_not_retry(p, monkeypatch):
    @contextmanager
    def bad(model):
        yield lambda prompt: ("bad reply", 200, 2)

    monkeypatch.setattr(t, "subscription", bad)
    uid = p.gray_request(PACK, ALT)
    p.execute(p._next())
    job = p.gray_status(uid)["job"]
    assert job["status"] == "failed" and job["error"] == "invalid_response"
    assert job["calls"] == 1 and not p._next()
    assert p.gray_request(PACK, MODEL) != uid


def test_gray_api_requires_consent_and_frozen_questions(p, monkeypatch):
    from threading import Event
    from time import monotonic, sleep

    sent = Event()

    @contextmanager
    def fake(model):
        def send(prompt):
            sent.set()
            return dump({"Q1": "703"}), 300, 5

        yield send

    monkeypatch.setattr(t, "subscription", fake)
    p.configure(enabled=False, auto=False, limit=1)
    arg = {"pack_id": PACK, "model": MODEL}
    url = "/api/gray-lab/"
    with TestClient(create_app(p.store, 18765), base_url="http://127.0.0.1:18765") as c:
        assert c.get(url + "status").status_code == 401
        assert c.post(url + "run", json=arg).status_code == 401
        pairing = c.post("/api/pair", json={"code": p.store.pairing()}).json()
        c.headers["authorization"] = "Bearer " + pairing["token"]
        assert c.get(url + "status").json()["reason"] == "disabled"
        assert c.post(url + "run", json=arg).status_code == 409
        p.configure(enabled=True, auto=True, limit=1)
        for bad in (
            {"model": "--bad"},
            {"pack_id": "../unknown"},
            {"prompt": "custom"},
        ):
            assert c.post(url + "run", json=arg | bad).status_code == 422
        assert not sent.is_set() and not queue(p)
        started = c.post(url + "run", json=arg)
        assert started.status_code == 200
        uid = started.json()["job"]["id"]
        assert sent.wait(timeout=4)
        deadline = monotonic() + 5
        while monotonic() < deadline:
            info = c.get(url + "status", params={"job_id": uid}).json()
            if info["job"]["status"] == "complete":
                break
            sleep(0.04)
        assert info["job"]["score"]["items"][0]["status"] == "correct"
        assert info["remaining"] == 1
        assert c.post(url + "run", json=arg).status_code == 200
        assert c.get(url + "status", params={"job_id": "bad"}).status_code == 422


def test_one_click_and_auto_retest_share_worker_but_not_daily_limit(p):
    epoch = add(p, "mock", "fp_one")
    q.discover(p.store, epoch)
    triggered = p._next()
    assert triggered["automatic"]
    with pytest.raises(PermissionError):
        p.gray_request(PACK, MODEL)
    assert len(queue(p)) == 1
    triggered.update(status="failed", error="timeout")
    p._update(triggered)
    state = p.gray_status()
    assert state["ready"] and state["remaining"] == 0
    assert p.gray_request(PACK, MODEL)


def test_local_only_api():
    store = Store()
    with TestClient(
        create_app(store, 18765), base_url="http://127.0.0.1:18765"
    ) as client:
        path = "/api/probes"
        body = {"enabled": True, "auto": True, "limit": 1}
        assert client.get(path).status_code == 401
        assert client.post(path + "/config", json=body).status_code == 401
        token = client.post("/api/pair", json={"code": store.pairing()}).json()["token"]
        client.headers["authorization"] = "Bearer " + token
        assert (
            client.post(path + "/config", json=body | {"limit": True}).status_code
            == 422
        )
        assert (
            client.post(
                path + "/config", json=body, headers={"Origin": "https://not.local"}
            ).status_code
            == 403
        )
        assert not client.get(path).json()["config"]["enabled"]
        assert client.post(path + "/run", json={"model": MODEL}).status_code == 409
        assert client.post(path + "/run", json={"model": "--config"}).status_code == 422
        item = client.post(path + "/challenges", json={}).json()
        assert len(item["questions"]) == 3
        res = client.post(
            path + "/score",
            json={"ticket": item["ticket"], "answers": ["SENSITIVE"] * 3},
        )
        assert res.json()["status"] == "insufficient" and "SENSITIVE" not in res.text
        assert not client.get(path).json()["jobs"]


def test_traceone_public_confirmation():
    """Frozen upstream holdout, separate from both reference assets and daily scores."""
    import hashlib
    from collections import Counter
    from pathlib import Path

    from amo import traceone

    raw = (
        Path(__file__)
        .with_name("traceone-public-astra63-v1.jsonl")
        .read_bytes()
        .replace(b"\r\n", b"\n")
    )
    assert (
        hashlib.sha256(raw).hexdigest()
        == "dd8886e631f1e1e151c61ab544edc338c7dc807955b465a37053c8c79b003457"
    )
    rows = [json.loads(line) for line in raw.splitlines()]
    predicted = [traceone.analyze(row["response"])["label"] for row in rows]
    assert len(rows) == 165
    assert Counter(row["requested"] for row in rows) == {
        name: 15 for name in traceone.info()["models"]
    }
    assert predicted == [row["label"] for row in rows]
    assert (
        sum(
            label == row["requested"]
            for label, row in zip(predicted, rows, strict=True)
        )
        == 161
    )


def test_traceone_invalid_assets_block_new_authorization_and_scoring(
    p, tmp_path, monkeypatch
):
    from amo import traceone

    traceone._bank.cache_clear()
    monkeypatch.setattr(traceone, "ROOT", tmp_path)
    (tmp_path / "pairs48-v1.json").write_text("{}", encoding="utf8")
    with pytest.raises(ValueError):
        traceone.analyze("[]")
    with pytest.raises(ValueError):
        p.configure(enabled=True, auto=True, limit=1, traceone=True)
    assert not p.snapshot()["config"]["traceone"]
    assert p.snapshot()["traceone"] is None


def test_traceone_off_by_default_and_invalid_consent(p):
    with p.store.db() as db:
        assert not q.options(db)["traceone"]
    for mode in (1, "yes", None):
        with pytest.raises(ValueError):
            p.configure(enabled=True, auto=True, limit=1, traceone=mode)
    with pytest.raises(ValueError):
        p.configure(enabled=False, auto=False, limit=1, traceone=True)
    p.configure(enabled=True, auto=True, limit=1, traceone=True)
    p.configure(enabled=False, auto=False, limit=1)
    p.configure(enabled=True, auto=True, limit=1)
    with p.store.db() as db:
        assert not q.options(db)["traceone"]


def test_traceone_tokenizer_budget_on_public_reference_counts():
    """Compare the optional budget and the original budget on the same fixed wrapper."""
    from amo import dubias

    bank = dubias._bank()[1]
    for row, family in enumerate(bank.ids):
        base = 11_100
        usage = {
            bank.prompt(j): base + int(bank.counts[row, j])
            for j in range(len(bank.probes))
        }
        usage[bank.prompt(-1)] = base
        for budget in (11, 12):
            result = dubias.probe_tokenizer(
                usage.__getitem__, "fixture", max_calls=budget
            )
            assert result["calls"] <= budget
            assert result["family"] == family
            assert result["kind"] == "exact" and result["share"] >= 0.9


def _trace_answer():
    from amo import traceone

    data, _ext, _ = traceone._bank()
    index = data["legacy"]["rank"]["labels"].index(ALT)
    numbers, brands = data["legacy"]["rank"]["refs"][index][:2]
    return json.dumps(list(zip(numbers, brands, strict=True)), ensure_ascii=False)


def test_traceone_local_scoring_is_independent_and_rejects_bad_data():
    from amo import traceone

    assert len(traceone.info()["models"]) == 11
    assert traceone.prompt().startswith("Return exactly one JSON array of 48")
    assert traceone.analyze(_trace_answer())["label"] == ALT
    for x in (
        "[]",
        "not JSON",
        json.dumps([[0, "Nike"]] * 48),
        json.dumps([[11.0, "Nike"]] * 48),
        "[" * 12000,
    ):
        assert traceone.analyze(x)["status"] == "invalid"
    with pytest.raises(ValueError):
        traceone.analyze(" " * 32001)


def test_traceone_api_does_not_create_jobs_or_log_answers():
    store = Store()
    with TestClient(
        create_app(store, 18765), base_url="http://127.0.0.1:18765"
    ) as client:
        url = "/api/probes/traceone/score"
        body = {"answer": _trace_answer()}
        assert client.post(url, json=body).status_code == 401
        token = client.post("/api/pair", json={"code": store.pairing()}).json()["token"]
        client.headers["authorization"] = "Bearer " + token
        assert client.post(url, json=body).json()["label"] == ALT
        assert client.post(url, json=body | {"model": ALT}).status_code == 422
        assert client.post(url, json={"answer": "s" * 32001}).status_code == 422
        resp = client.post(url, json={"answer": "SENSITIVE"})
        assert resp.json()["status"] == "invalid" and "SENSITIVE" not in resp.text
        state = client.get("/api/probes").json()
        assert state["config"]["traceone"] is False
        assert not state["jobs"] and state["config"]["used"] == 0


@pytest.mark.parametrize(
    "mode", ["manual", "auto", "disabled", "revoked", "outside", "retroactive"]
)
def test_traceone_within_budget_and_explicit_consent(p, monkeypatch, mode):
    from amo import traceone

    calls = []

    @contextmanager
    def subscription(model):
        def send(text):
            calls.append(text)
            if mode == "revoked" and len(calls) == 3:
                p.configure(enabled=True, auto=True, limit=1, traceone=False)
            return (
                (_trace_answer() if text == traceone.prompt() else "SENSITIVE"),
                100,
                50,
            )

        yield send

    def count_tokens(count, model, max_calls):
        assert max_calls == (11 if mode in ("manual", "auto") else 12)
        for _ in range(max_calls):
            count("tokenizer")
        return {
            "status": "ok",
            "kind": "exact",
            "family": "abc",
            "share": 1,
            "match": True,
            "calls": max_calls,
        }

    sdk = SimpleNamespace(
        info=lambda: {"revision": "test"},
        challenges=lambda: [{"prompt": "digit"}] * 3,
        analyze=lambda *args: {
            "valid": 3,
            "counts": [300] * 3,
            "ranking": [{"model": MODEL, "share": 1.0}, {"model": ALT, "share": 0.0}],
            "status": "ok",
        },
        probe_tokenizer=count_tokens,
    )
    monkeypatch.setattr(t, "subscription", subscription)
    monkeypatch.setattr(probes, "_detector", lambda: sdk)
    if mode == "retroactive":
        q.discover(p.store, add(p, "before", "fp_earlier"))
    if mode != "disabled":
        p.configure(enabled=True, auto=True, limit=1, traceone=True)
    if mode == "auto":
        q.discover(p.store, add(p, "after", "fp_after"))
    elif mode != "retroactive":
        p.request(
            model="gpt-99-other" if mode == "outside" else MODEL,
            traceone=mode != "disabled",
        )
    job = p._next()
    assert job["automatic"] == (mode in ("auto", "retroactive"))
    p.execute(job)
    stored = queue(p)[0]
    assert len(calls) == stored["calls"] == (3 if mode == "revoked" else 15)
    assert calls.count(traceone.prompt()) == int(mode in ("manual", "auto"))
    if mode in ("manual", "auto"):
        assert stored["traceone"]["label"] == ALT and stored["status"] == "complete"
    if mode == "outside":
        assert stored["traceone"]["status"] == "unsupported"
    assert "SENSITIVE" not in dump(stored) and _trace_answer() not in dump(stored)
    with p.store.db() as db:
        assert q.options(db)["remaining"] == int(not job["automatic"])
    assert "profile" not in p.snapshot()["jobs"][0]


def test_retest_stability_only_on_valid_matching_groups():
    def group(i, old=False):
        return {
            "id": str(i),
            "model": MODEL,
            "status": "complete",
            "revision": "abc",
            "profile": [0.0, 1.0] if old else [1.0, 0.0],
            "tokenizer": {
                "family": "other" if old else "same",
                "kind": "exact",
                "share": 0.99,
            },
        }

    current = group(0)
    previous = [group(i, i >= 5) for i in range(1, 10)]
    for diff in (
        {"model": ALT},
        {"revision": "older"},
        {"status": "failed"},
        {"profile": None},
        {"traceone": {"status": "ok"}},
    ):
        out = probes._stability(current, [previous[0] | diff, *previous[1:]])
        assert out["groups"] == 9 and "js_bits" not in out
    shift = probes._stability(current, previous)
    assert shift["js_bits"] == 1 and shift["tail"] == pytest.approx(2 / 252)
    assert not shift["tokenizer_changed"]
    stable = probes._stability(current, [group(i) for i in range(1, 10)])
    assert stable["js_bits"] == 0 and stable["tail"] == 1
    assert probes._stability(current, [group(1, True)])["tokenizer_changed"]
    current["tokenizer"]["kind"] = "related"
    assert probes._stability(current, [group(1, True)])["tokenizer_changed"] is None


@pytest.mark.parametrize("was_enabled", [False, True])
def test_discovery_after_grant_orders_equal_timestamps(p, monkeypatch, was_enabled):
    def grant(auto, trace):
        p.configure(
            enabled=True,
            auto=auto,
            limit=2,
            digital=True,
            tokenizer=False,
            traceone=trace,
        )

    monkeypatch.setattr(probes, "_trace_bank", lambda: {"models": [MODEL]})
    grant(was_enabled, False)
    with p.store.db(True) as db:
        q.prime(db)
    stamp = now()
    monkeypatch.setattr(q, "now", lambda: stamp)
    monkeypatch.setitem(add.__globals__, "now", lambda: stamp)
    epoch = add(p, "old", "fp_synthetic_old")
    grant(True, True)
    add(p, "new", "fp_synthetic_new")
    grant(True, True)
    q.discover(p.store, epoch)
    first = p._next()
    if was_enabled:
        assert first["reply_id"] == "old" and not first.get("trace_consent")
        with p.store.db(True) as db:
            q.save(db, first | {"status": "complete"})
        first = p._next()
    assert first["reply_id"] == "new" and first.get("trace_consent")
    with p.store.db() as db:
        assert q.options(db)["used"] == (2 if was_enabled else 1)


@pytest.mark.parametrize("clear", [False, True])
def test_consent_survives_rowid_reuse(p, monkeypatch, clear):
    stamp = now()
    for module in (q, background):
        monkeypatch.setattr(module, "now", lambda: stamp)
    monkeypatch.setitem(add.__globals__, "now", lambda: stamp)
    monkeypatch.setattr(probes, "_trace_bank", lambda: {"models": [MODEL]})
    p.configure(enabled=True, auto=False, limit=2)
    add(p, "prior", "fp_prior")
    add(p, "last", "fp_last")
    p.configure(enabled=True, auto=True, limit=2, traceone=True)
    with p.store.db(True) as db:
        if clear:
            db.execute("DELETE FROM replies")
            db.execute("DELETE FROM cursors")
            background.reset_epoch(db)
        else:
            q.forget_reply(db, "last")
            db.execute("DELETE FROM replies WHERE id='last'")
    epoch = add(p, "fresh", "fp_fresh")
    q.discover(p.store, epoch)
    job = p._next()
    assert job["reply_id"] == "fresh" and job["trace_consent"] == stamp
    with p.store.db() as db:
        assert q.options(db)["used"] == 1
