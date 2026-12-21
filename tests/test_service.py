import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from amo.api import create_app
from amo.cli import backup, restore
from amo.codex import Reader
from amo.engine import ingest, purge, training_rows
from amo.imports import load
from amo.schema import Event
from amo.storage import Store, now

URL = "http://127.0.0.1:18765"


def event(seq=1, **kw):
    default = {
        "event_id": str(seq),
        "client": "chatgpt",
        "source": "replay",
        "conversation_id": "private-thread",
        "message_id": "msg",
        "observed_at": now(),
        "sequence": seq,
        "phase": "final",
        "text": "private plain body 这是普通的测试回复。",
        "metadata": {
            "model_slug": "reported-a",
            "dom_model_slug": "dom-b",
            "selected_model": "pick-c",
        },
    }
    return Event(**(default | kw))


@pytest.fixture
def service(tmp_path, monkeypatch):
    monkeypatch.setenv("AMO_HOME", str(tmp_path))
    store = Store()
    with TestClient(create_app(store, 18765), base_url=URL) as c:
        c.headers["authorization"] = (
            "Bearer "
            + c.post("/api/pair", json={"code": store.pairing()}).json()["token"]
        )
        yield store, c


def test_pair_origin_and_revocation(service):
    s, c = service
    ext = "chrome-extension://" + "a" * 32
    code = s.pairing()
    token = c.post("/api/pair", json={"code": code}, headers={"origin": ext}).json()[
        "token"
    ]
    assert c.post("/api/pair", json={"code": code}).status_code == 401
    h = {"origin": ext, "authorization": "Bearer " + token}
    assert c.get("/api/state", headers=h).status_code == 403
    assert (
        c.get("/api/state", headers={"authorization": "Bearer " + token}).status_code
        == 401
    )
    assert (
        c.post(
            "/api/events", headers=h, json=event().model_dump(mode="json")
        ).status_code
        == 200
    )
    assert (
        c.get("/api/state", headers={"origin": "https://example.org"}).status_code
        == 403
    )
    assert c.get("/api/state", headers={"host": "example.org"}).status_code == 403
    with c.websocket_connect(
        "ws://127.0.0.1:18765/api/live", headers={"origin": URL}
    ) as ws:
        ws.send_text(c.headers["authorization"][7:])
        assert ws.receive_json()["changed"]


def test_paired_codex_reply_details_use_the_requested_record(service, monkeypatch):
    store, client = service
    stored = ingest(store, event(client="codex", source="live", metadata={}))["record"]
    match = {
        "pool": "controlled_reference",
        "source_label": "Seeded panel",
        "score": 0.8,
        "labels": ["fixture-a"],
        "candidate_shares": {"fixture-a": 0.53, "fixture-b": 0.47},
        "samples_by_config": {"fixture-a": 2, "fixture-b": 2},
    }

    def get_match(index, rid):
        assert index.db.execute("SELECT 1 FROM replies WHERE id=?", (rid,)).fetchone()
        assert rid == stored["id"] and "inference_enabled" in index.settings
        return match

    monkeypatch.setattr("amo.reply_similarity.match_stored", get_match)
    path = "/api/records/" + stored["id"]
    assert client.get(path, headers={"authorization": ""}).status_code == 401
    detail = client.get(path).json()
    assert detail["reference_match"] == match and detail["id"] == stored["id"]
    assert detail["model_summary"] == {
        "source": "inferred",
        "models": [
            {"name": "fixture-a", "percent": 53, "gray": False},
            {"name": "fixture-b", "percent": 47, "gray": False},
        ],
    }
    assert "private plain body" not in json.dumps(detail)
    batch = "/api/timeline/behavior"
    body = {"ids": [stored["id"], "f" * 32, stored["id"]]}
    assert (
        client.post(batch, headers={"authorization": ""}, json=body).status_code == 401
    )
    assert client.post(batch, json=body).json() == {
        stored["id"]: detail["behavior_summary"]
    }
    assert client.post(batch, json={"ids": [stored["id"]] * 17}).status_code == 422
    assert client.post(batch, json={"ids": ["invalid"]}).status_code == 422


def test_timeline_keeps_receipts_configuration_and_behavior_independent(
    service, monkeypatch
):
    store, client = service
    record = ingest(store, event(client="codex", source="live", metadata={}))["record"]
    rid = record["id"]
    record.update(response_model="from-body", requested_models=["requested"])
    record["metadata"]["configured_model"] = "configured"
    with store.db(True) as db:
        db.execute("UPDATE replies SET record=? WHERE id=?", (json.dumps(record), rid))
    monkeypatch.setattr(
        "amo.reply_similarity.match_stored",
        lambda *_: {
            "labels": ["style-only"],
            "candidate_shares": {"style-only": 0.8, "other": 0.2},
        },
    )
    timeline = client.get("/api/state").json()["records"][0]
    assert timeline["response_model"] == "from-body" and not timeline["reported_model"]
    result = client.post("/api/timeline/behavior", json={"ids": [rid]}).json()[rid]
    assert result == client.get("/api/records/" + rid).json()["behavior_summary"]
    assert result["models"] == [{"name": "style-only", "percent": 80, "gray": False}]
    for name in ("FROM-BODY", "configured", "requested"):
        exported = client.get("/api/export/json", params={"model": name}).json()
        assert [r["id"] for r in exported] == [rid]
    assert not client.get("/api/export/json?model=style-only").json()


def test_merge_switch_and_privacy(service):
    s, c = service
    a = event(phase="partial", timing={"ttft_ms": 42, "intervals_ms": [12, 19]})
    assert ingest(s, a)["accepted"]
    result = ingest(s, event(2, metadata={"resolved_model_slug": "reported-b"}))[
        "record"
    ]
    assert result["reported_model"] == "reported-b"
    assert result["timing"]["ttft_ms"] == 42 and len(result["conflicts"]) == 2
    assert not ingest(s, a)["accepted"]
    assert not ingest(s, event(3, phase="partial"))["accepted"]
    ingest(s, event(4, message_id="another"))
    assert c.get("/api/state").json()["total"] == 2
    assert "reported_switch" in [
        x["kind"] for x in c.get("/api/state").json()["changes"]
    ]
    with s.db() as db:
        for r in db.execute("SELECT raw,record FROM replies"):
            assert r["raw"] is None
            assert (
                "private plain body" not in r["record"]
                and "private-thread" not in r["record"]
            )
        assert list(training_rows(db, "chatgpt")) == []
    for kind in ("json", "csv", "parquet"):
        response = c.get("/api/export/" + kind)
        assert response.status_code == 200 and response.content
        assert b"private plain body" not in response.content
    assert c.delete("/api/records/" + result["id"]).json()["deleted"]
    assert c.delete("/api/data?confirm=CLEAR").status_code == 200
    assert c.get("/api/state").json()["total"] == 0


def test_concurrency(tmp_path):
    s = Store(tmp_path)
    with ThreadPoolExecutor(6) as pool:
        results = list(
            pool.map(lambda _: ingest(s, event(observed_at=now())), range(12))
        )
    assert sum(x["accepted"] for x in results) == 1


def test_settings_filter_retention(service):
    s, c = service
    assert c.post("/api/settings", json={"save_raw": True}).status_code == 200
    secret = "sk-" + "z" * 30
    ingest(
        s,
        event(
            text="文字 " + secret, observed_at=datetime.now(UTC) - timedelta(days=100)
        ),
    )
    with s.db() as db:
        raw = db.execute("SELECT raw FROM replies").fetchone()[0]
        assert secret not in raw and "文字" in raw
    purge(s)
    assert c.get("/api/state").json()["total"] == 0
    assert c.post("/api/settings", json={"capture_enabled": False}).status_code == 200
    assert (
        c.post("/api/events", json=event().model_dump(mode="json")).status_code == 409
    )
    bad = c.post("/api/events", json={"text": secret})
    assert bad.status_code == 422 and secret not in bad.text


def test_reminders_are_independent_of_capture_and_retention(service, monkeypatch):
    _, client = service
    original = client.get("/api/state").json()["settings"]
    monkeypatch.setattr("amo.api.purge", lambda _: pytest.fail("unrelated cleanup"))
    route = "/api/settings"
    for key in ("reminders_enabled", "desktop_reminders", "reply_reminders"):
        assert original[key] is True
        assert client.post(route, json={key: 0}).status_code == 422
        for enabled in (False, True):
            patch = {key: enabled}
            assert client.post(route, json=patch).status_code == 200
            assert client.get("/api/state").json()["settings"] == original | patch


def test_manual_grade(service):
    _s, c = service
    q = {
        "dimension": "math",
        "seed": 4,
        "difficulty": 2,
        "variant": 1,
        "split": "train",
    }
    data = c.post("/api/diagnostics/preview", json=q).json()
    assert "_key" not in data["item"]
    body = {"item": q, "target": "manual-test", "client": "local", "answer": "invalid"}
    assert c.post("/api/diagnostics/score", json=body).status_code == 409
    c.post("/api/settings", json={"active_enabled": True})
    assert c.post("/api/diagnostics/score", json=body).json()["result"]["score"] == 0
    assert len(c.get("/api/state").json()["diagnostics"]) == 1


def test_codex_cursor_partial_line_and_restart(tmp_path):
    s = Store(tmp_path)
    path = tmp_path / "rollout-test.jsonl"

    def line(kind, **p):
        return json.dumps({"timestamp": now(), "type": kind, "payload": p}) + "\n"

    path.write_text(
        line("session_meta", id="thread", cli_version="1")
        + line("event_msg", type="task_started", turn_id="one")
        + line("turn_context", turn_id="one", model="configuration", effort="high")
        + line(
            "token_usage_record",
            turn_id="one",
            turn_token_usage={"total_tokens": 12, "cached_input_tokens": 5},
        )
        + line(
            "response_item",
            type="function_call",
            call_id="a",
            name="exec_command",
            arguments=json.dumps({"cmd": "pytest -q"}),
        )
        + line(
            "response_item",
            type="function_call_output",
            call_id="a",
            output="Process exited with code 0\n2 passed in 1.02s\n",
        ),
        encoding="utf-8",
    )
    last = line(
        "event_msg",
        type="task_complete",
        turn_id="one",
        duration_ms=4500,
        last_agent_message="done",
    )
    with path.open("a", encoding="utf-8") as f:
        f.write(last[:10])
    assert Reader(s, path).scan() == 1
    with path.open("a", encoding="utf-8") as f:
        f.write(last[10:])
    assert Reader(s, path).scan() == 1
    assert Reader(s, path).scan() == 0
    with s.db() as db:
        rows = db.execute("SELECT record FROM replies").fetchall()
        assert len(rows) == 1
        r = json.loads(rows[0][0])
        assert r["phase"] == "final" and r["reported_model"] is None
        assert (
            r["metadata"]["total_tokens"] == 12 and r["metadata"]["tests_passed"] == 2
        )
        assert r["tools"][0]["status"] == "ok"


def test_import_backup_restore(tmp_path, monkeypatch):
    monkeypatch.setenv("AMO_HOME", str(tmp_path))
    monkeypatch.setattr("amo.cli.running", lambda: False)
    s = Store()
    p = tmp_path / "conversations.json"
    msg = {
        "author": {"role": "assistant"},
        "content": {"content_type": "text", "parts": ["ok"]},
        "metadata": {"model_slug": "a"},
        "create_time": datetime.now(UTC).timestamp(),
    }
    p.write_text(
        json.dumps(
            [
                {
                    "id": "c",
                    "mapping": {
                        "m": {"message": msg},
                        "hidden": {"message": msg | {"channel": "analysis"}},
                    },
                }
            ]
        )
    )
    assert load(s, p) == 1 and load(s, p) == 0
    target = tmp_path / "backup.sqlite3"
    backup(s, target)
    with s.db(True) as db:
        db.execute("DELETE FROM replies")
    restore(s, target)
    with Store().db() as db:
        assert db.execute("SELECT count(*) FROM replies").fetchone()[0] == 1
