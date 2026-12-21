"""No network and no real probe sessions."""

from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from amo import gray_lab, gray_sources, gray_weekly, health_station
from amo.api import create_app
from amo.storage import Store


def test_tagged_unlisted_target_never_confirms_a_lookalike(monkeypatch):
    from amo import station_verdict

    model = "gpt-9-preview"
    monkeypatch.setattr(gray_lab, "marked_models", lambda: {model})
    r = health_station._plan(model, ["traceone", "digital"])
    assert r["traceone"]["status"] == "pending" and r["traceone"]["unlisted"]
    r["traceone"].update(status="ok", data={"status": "ok", "label": "gpt-6.2-sol"})
    r["digital"].update(
        status="ok",
        data={
            "status": "ok",
            "valid": 3,
            "ranking": [{"model": "gpt-6.2-sol", "share": 0.999}],
        },
    )
    report = station_verdict.verdict(r)
    assert report["model"] is None and report["reason"] == "unlisted"


def test_same_pack_filters_shared_answers_and_no_reuse_across_versions(
    tmp_path, monkeypatch
):
    from amo.probe_queue import put

    store = Store(tmp_path)
    marker = "gpt-9-canary"
    stable = "gpt-6.3-astra"
    monkeypatch.setattr(gray_lab, "marked_models", lambda: {marker})
    pack = gray_lab._packs()[0]
    answers = {q.id: q.answers[0] for q in pack.questions}
    prior = gray_lab.score(pack.id, answers | {"Q2": "?"}, offline=True)
    gray_lab.contrast(store, stable, prior)
    assert prior["gray_marker"] is False and "contrast" not in prior
    with store.db(True) as db:
        put(
            db, "probe:job:one", {"score": prior, "model": stable, "status": "complete"}
        )
        put(
            db,
            "probe:job:two",
            {
                "score": prior | {"pack_id": "other"},
                "model": "gpt-8",
                "status": "complete",
                "created_at": "later",
            },
        )
    curr = gray_lab.score(pack.id, answers | {"Q3": "?"}, offline=True)
    gray_lab.contrast(store, marker, curr)
    assert curr["contrast"] == {
        "model": stable,
        "only_here": ["Q2"],
        "only_there": ["Q3"],
    }
    weak = gray_lab.score(pack.id, answers | {"Q4": "?"}, offline=True)
    gray_lab.contrast(store, marker, weak)
    assert "contrast" not in weak
    with store.db(True) as db:
        put(
            db,
            "probe:job:three",
            {"model": marker, "status": "partial", "results": {"gray": {"data": curr}}},
        )
    gray_lab.contrast(store, stable, prior)
    assert prior["contrast"] == {
        "model": marker,
        "only_here": ["Q3"],
        "only_there": ["Q2"],
    }


class Calendar(date):
    day_now = date(2026, 12, 21)

    @classmethod
    def today(cls):
        return cls.day_now


@pytest.fixture
def case(tmp_path, monkeypatch):
    store = Store(tmp_path)
    clock = Calendar
    monkeypatch.setattr(clock, "day_now", date(2026, 12, 21))
    monkeypatch.setattr(gray_weekly, "date", clock)
    pulls = []

    def fetch(day):
        pulls.append(day)
        pack = gray_lab._packs()[0]
        pack.id = f"weekly-{day}-v{day.day}"
        pack.published = day
        pack.version = f"{day:%Y.%m}.{day.day}"
        pack.questions[1].question = f"Example {day}"
        pack.questions[1].answers = [f"Answer {day}"]
        return pack

    monkeypatch.setattr(gray_sources, "build_pack", fetch)
    return SimpleNamespace(
        store=store,
        clock=clock,
        pulls=pulls,
        fetch=fetch,
        worker=gray_weekly.WeeklyPacks(store),
    )


def test_schedule_restart_and_frozen_keys(case, tmp_path):
    t, store = case.worker, case.store
    t.tick()
    assert not case.pulls
    t.configure(True)
    t.tick()
    assert t.status()["due"] == "2026-12-28"
    pack = gray_lab.catalog(store)["packs"][0]
    assert "Answer " not in str(pack) and "https://" not in str(pack)
    assert pack["target_model"] is None
    for model in ("gpt-6.3-astra", "gpt-9-canary"):
        assert (
            health_station._plan(model, ["gray"], store)["gray"]["pack_id"]
            == pack["id"]
        )
    new = gray_weekly.WeeklyPacks(Store(tmp_path))
    case.clock.day_now += timedelta(days=6)
    new.tick()
    assert len(case.pulls) == 1
    case.clock.day_now += timedelta(days=1)
    new.tick()
    assert len(case.pulls) == 2
    assert pack["id"] != gray_lab.catalog(store)["packs"][0]["id"]
    assert gray_lab.student_prompt(pack["id"], store=store) == pack["prompt"]
    result = gray_lab.score(
        pack["id"], {"Q2": "Answer 2026-12-21"}, offline=True, store=store
    )
    assert result["items"][1]["status"] == "correct"
    new.configure(False)
    case.clock.day_now += timedelta(days=10)
    new.tick()
    assert len(case.pulls) == 2


@pytest.mark.parametrize("error", ["down", "stale", "targeted", "no_new_fact"])
def test_keep_last_after_bad_update(case, monkeypatch, error):
    t = case.worker
    t.configure(True)
    t.tick()
    before = gray_lab.catalog(case.store)
    case.clock.day_now += timedelta(days=7)

    def bad(day):
        pack = case.fetch(day)
        if error == "down":
            raise OSError("offline")
        if error == "stale":
            pack.published -= timedelta(days=1)
        if error == "targeted":
            pack.target_model = "gpt-6.3-astra"
        if error == "no_new_fact":
            pack.questions[1].question = "Example 2026-12-21"
        return pack

    monkeypatch.setattr(gray_sources, "build_pack", bad)
    t.tick()
    t.tick()
    assert len(case.pulls) == 2 and t.status()["failed"]
    assert gray_lab.catalog(case.store) == before
    seconds = gray_weekly.time() + gray_weekly.RETRY + 1
    monkeypatch.setattr(gray_weekly, "time", lambda: seconds)
    monkeypatch.setattr(gray_sources, "build_pack", case.fetch)
    t.tick()
    assert not t.status()["failed"] and t.status()["published"] == "2026-12-28"


def test_weekly_switch_is_authenticated_and_never_spends_calls(case):
    app = create_app(case.store, 18765)
    c = TestClient(app, base_url="http://127.0.0.1:18765")
    url = "/api/gray-lab"
    body = {"automatic": True}
    assert c.post(url + "/weekly", json=body).status_code == 401
    pairing = c.post("/api/pair", json={"code": case.store.pairing()}).json()
    c.headers["authorization"] = "Bearer " + pairing["token"]
    assert c.post(url + "/weekly", json=body | {"url": "bad"}).status_code == 422
    assert c.post(url + "/weekly", json=body).status_code == 200
    state = c.get(url).json()
    assert state["weekly"]["published"] == "2026-12-21"
    assert len(case.pulls) == 1 and "Answer " not in str(state)
    pack_id = state["packs"][0]["id"]
    result = c.post(
        url + "/score",
        json={
            "pack_id": pack_id,
            "offline": True,
            "answers": {"Q2": "Answer 2026-12-21"},
        },
    ).json()
    assert result["items"][1]["status"] == "correct"
    with case.store.db() as db:
        assert not db.execute(
            "SELECT 1 FROM cursors WHERE id GLOB 'probe:job:*'"
        ).fetchone()
