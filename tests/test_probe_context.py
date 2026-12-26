"""Synthetic checks only. No chat records, probe requests or model calls."""

import pytest

from amo import probe_context as ctx
from amo import probe_queue as q
from amo import probe_transport, station_verdict, traceone
from amo.storage import Store

TARGET, PICK, ALT = "gpt-6.2-sol", "gpt-6.3-astra", "gpt-6.2-astra"
NAMES = [TARGET, PICK, ALT, *(f"gpt-9.{i}" for i in range(31))]
SCORES = dict(zip(NAMES, [0.25, 0.23, 0.08, *([0.44 / 31] * 31)], strict=True))
FLAGS = {"monitor_enabled": True, "features_enabled": True, "inference_enabled": True}
EPOCH = "2026-01-01T00:00:00+00:00"
START = "2026-01-02T01:00:00+00:00"
DONE = "2026-01-02T01:05:00+00:00"
TURN = "2026-01-02T02:00:00+00:00"


@pytest.fixture
def db(tmp_path, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("A chat must not reserve a probe or call the CLI")

    monkeypatch.setattr(q, "reserve", unexpected)
    monkeypatch.setattr(probe_transport, "_run", unexpected)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    with Store(tmp_path / "amo").db(True) as conn:
        yield conn


def _job(db, reason=q.STATION, *, items=("digital", "traceone"), at=START):
    job = q.create_job(db, str(len(q.jobs(db))), TARGET, reason, at=at)
    job.update(status="complete", automatic=reason in q.TRIGGERS, started=at)
    results = {
        "digital": {
            "status": "ok",
            "revision": station_verdict._SEQUENCE_REVISION,
            "stable_lead": True,
            "valid": 3,
            "ranking": [{"model": PICK, "share": 0.94}],
        },
        "traceone": {
            "status": "ok",
            "revision": traceone.REVISION,
            "label": PICK,
            "used": 48,
            "partial": False,
            "evidence": "typical",
        },
    }
    if reason == q.STATION:
        job["results"] = {k: {"status": "ok", "data": results[k]} for k in items}
    else:
        job["revision"] = results["digital"].pop("revision")
        job.update({k: results[k] for k in items})
    return job


def _save(db, job, *, legacy=False, end=DONE):
    ctx.seal(job, end, legacy=legacy)
    q.save(db, job)


@pytest.mark.parametrize("bad", ["unstable", "missing", "previous"])
def test_only_current_stable_digits_can_seed_a_numeric_check(db, bad):
    job = _job(db, items=("digital",))
    data = job["results"]["digital"]["data"]
    if bad == "unstable":
        data["stable_lead"] = False
    elif bad == "missing":
        data.pop("stable_lead")
    else:
        data["revision"] = station_verdict._PREVIOUS_SEQUENCE_REVISION
    ctx.seal(job, DONE)
    assert not job.get("daily_check")


def _preview(
    db,
    *,
    flags=FLAGS,
    start=TURN,
    epoch=EPOCH,
    requests=(),
    shares=SCORES,
    weak=True,
    **metadata,
):
    writes = db.total_changes
    out = ctx.preview(
        db,
        flags,
        start,
        epoch,
        {"configured_model": TARGET, **metadata},
        requests,
        shares,
        weak,
    )
    assert db.total_changes == writes
    return out


@pytest.mark.parametrize("reason", [q.STATION, "manual", "repeated_mismatch"])
def test_same_run_only_breaks_weak_tie_and_never_reads_answer_label(db, reason):
    job = _job(db, reason)
    _save(db, job)
    saved = q.jobs(db)[0]
    assert saved["finished_at"] == DONE
    before = SCORES.copy()
    result = _preview(db, requests=[TARGET], selected_model=TARGET)
    assert result == {
        "version": ctx.VERSION,
        "kind": "both",
        "at": START,
        "automatic": reason in q.TRIGGERS,
        "model": PICK,
        "rank": 2,
        "top": PICK,
        "changed": True,
    }
    assert _preview(db, response_model=ALT, reported_model=TARGET) == result
    assert _preview(db, weak=False) == {**result, "top": TARGET, "changed": False}
    assert SCORES == before
    assert q.jobs(db) == [saved]


def test_all_34_names_use_the_same_near_tie_rule():
    for index, candidate in enumerate(NAMES):
        labels = NAMES[index - 1 :] + NAMES[: index - 1]
        scores = dict(zip(labels, SCORES.values(), strict=True))
        evidence = {"kind": "both", "model": candidate}
        original = sorted(labels, key=lambda k: (-scores[k], k))
        assert ctx.order(scores, True, evidence) == [
            candidate,
            original[0],
            *original[2:],
        ]
        assert ctx.order(scores, False, evidence) == original
        assert ctx.order(scores, True, {**evidence, "model": labels[2]}) == original
        assert ctx.order(scores, True, {**evidence, "kind": "traceone"}) == original


@pytest.mark.parametrize("key", ["traceone", "digital"])
def test_different_runs_do_not_combine(db, key):
    other = "traceone" if key == "digital" else "digital"
    _save(db, _job(db, items=[other]))
    _save(db, _job(db, "manual", items=[key], at=DONE), end="2026-01-02T01:06:00+00:00")
    result = _preview(db)
    assert result["kind"] == key and result["model"] == PICK
    assert result["top"] == TARGET and not result["changed"]


def test_no_backdating_or_legacy_joint_promotion(db):
    _save(db, _job(db), legacy=True)
    assert _preview(db) is None
    _save(db, _job(db, items=["traceone"]), legacy=True)
    assert _preview(db, start=DONE) is None
    assert _preview(db)["kind"] == "traceone"
    assert "finished_at" not in q.jobs(db)[0]


def test_only_matching_request_and_fresh_completed_runs(db):
    _save(db, _job(db))
    assert _preview(db, start=DONE) is None
    assert _preview(db, epoch=DONE) is None
    assert _preview(db, start="2026-01-03T01:00:01+00:00") is None
    assert _preview(db, configured_model=PICK) is None
    assert _preview(db, configured_model=None, response_model=TARGET) is None
    assert _preview(db, selected_model=PICK) is None
    assert _preview(db, requests=[TARGET, ALT]) is None
    assert _preview(db, requested_model_slug=PICK) is None
    assert _preview(db, routing_conflict=True) is None
    assert _preview(db, reroute_count=1) is None
    assert _preview(db, reported_models=[TARGET, PICK]) is None
    assert _preview(db, shares={PICK: 1.0}) is None
    assert _preview(db, shares={**SCORES, ALT: float("nan")}) is None
    for flag in (*FLAGS, "probe_context_enabled"):
        assert _preview(db, flags={**FLAGS, flag: False}) is None


def test_automatic_fingerprint_scope(db):
    job = _job(db, "new_fingerprint")
    job["fingerprint"] = "fp_new"
    _save(db, job)
    assert _preview(db) is None
    assert _preview(db, system_fingerprint="fp_old") is None
    assert _preview(db, system_fingerprint="fp_new", fingerprint_conflict=True) is None
    assert _preview(db, system_fingerprint="fp_new")["automatic"]


@pytest.mark.parametrize("source", ["disagree", "drift", "tokenizer"])
def test_conflict_never_promotes_a_winner(db, source):
    job = _job(db)
    if source == "disagree":
        job["results"]["traceone"]["data"]["label"] = ALT
    elif source == "drift":
        job["results"]["continuity"] = {"data": {"risk": "repeated"}}
    else:
        job["stability"] = {"tokenizer_changed": True}
    _save(db, job)
    assert _preview(db) == {
        "version": ctx.VERSION,
        "kind": "conflict",
        "at": START,
        "automatic": False,
    }


@pytest.mark.parametrize(
    "key,fields",
    [
        ("digital", {"valid": 2}),
        ("digital", {"revision": "old"}),
        ("traceone", {"revision": "old"}),
        ("traceone", {"evidence": "ambiguous"}),
        ("traceone", {"partial": True}),
        ("traceone", {"used": 47}),
    ],
)
def test_newer_uncertain_test_blocks_an_earlier_agreement(db, key, fields):
    _save(db, _job(db))
    assert _preview(db)["changed"]
    job = _job(db, at=DONE)
    job["results"][key]["data"].update(fields)
    _save(db, job, end="2026-01-02T01:06:00+00:00")
    assert _preview(db) is None


def test_active_caption_and_first_final_share_the_same_decision(tmp_path, monkeypatch):
    import json
    from uuid import uuid4

    from amo import live_audit, reply_snapshot
    from amo.engine import ingest
    from amo.reply_link import reply_url
    from amo.schema import Event

    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    monkeypatch.setenv("AMO_PORT", "18775")
    monkeypatch.setattr(
        q, "reserve", lambda *a, **kw: pytest.fail("unexpected request")
    )
    store = Store(tmp_path / "amo")
    with store.db(True) as db:
        db.executemany(
            "INSERT OR REPLACE INTO settings VALUES (?,?)",
            [
                ("monitor_enabled", "true"),
                ("monitor_since", json.dumps(EPOCH)),
                ("retention_days", "0"),
            ],
        )
        _save(db, _job(db))

    thread, turn = str(uuid4()), str(uuid4())
    path = tmp_path / "codex" / "sessions" / "rollout-example.jsonl"
    path.parent.mkdir(parents=True)

    def event(k, payload):
        return json.dumps({"timestamp": TURN, "type": k, "payload": payload}) + "\n"

    path.write_text(
        event("session_meta", {"id": thread, "source": "cli"})
        + event("event_msg", {"type": "task_started", "turn_id": turn})
        + event("turn_context", {"model": TARGET, "turn_id": turn}),
        encoding="utf8",
    )
    monkeypatch.setattr(reply_snapshot, "logged_models", lambda *a: [TARGET])
    monkeypatch.setattr(
        "amo.reply_similarity.historical_match",
        lambda *a, **k: {
            "pool": "controlled_reference",
            "catalog_shares": SCORES,
            "weak": True,
        },
    )
    text = "This is a synthetic test of a very close decision between models. " * 10
    active = reply_snapshot.snapshot(
        thread, turn, path, draft=text, data_root=store.root
    )
    caption = reply_snapshot.format_snapshot(active)
    assert "综合参考 " + PICK in caption and "指纹 " + TARGET in caption
    assert caption.endswith("](" + reply_url(store, thread, turn) + ")")
    catalog = {"id": "a" * 64, "labels": NAMES, "auxiliary": {"version": 1}}

    def attach(root, features, body):
        features["catalog_evidence"] = {
            "id": catalog["id"],
            "ranking": live_audit.UNIFORM_RANKING,
        }
        return NAMES

    monkeypatch.setattr("amo.reply_similarity.add_text_evidence", attach)
    monkeypatch.setattr(
        live_audit, "_load_snapshot", lambda p: ({}, {"ensemble": {"catalog": catalog}})
    )
    monkeypatch.setattr(live_audit, "catalog_ranking", lambda *_: SCORES)
    incoming = Event(
        event_id="synthetic",
        observed_at="2026-01-02T02:01:00+00:00",
        client="codex",
        source="live",
        conversation_id=store.key(thread),
        message_id=turn,
        phase="final",
        sequence=1,
        metadata={"configured_model": TARGET, "rollout_audited": True},
        timing={"started_at": TURN},
        text=text + "\n" + caption,
    )
    record = ingest(
        store,
        incoming,
        background_epoch=EPOCH,
        private_only=True,
        response_receipt={"response_model": ALT},
    )["record"]
    check = record["text_check"]
    assert check["top"] == NAMES[:3]
    assert check["recent"] == {**active["probe_check"], "zh": False}
    assert check["recent"]["top"] == PICK and record["response_model"] == ALT
    with store.db(True) as db:
        db.execute(
            "INSERT OR REPLACE INTO settings VALUES ('probe_context_enabled','false')"
        )
    disabled = reply_snapshot.snapshot(
        thread, turn, path, draft=text, data_root=store.root
    )
    assert (
        "probe_check" not in disabled
        and "指纹 " + TARGET in reply_snapshot.format_snapshot(disabled)
    )
