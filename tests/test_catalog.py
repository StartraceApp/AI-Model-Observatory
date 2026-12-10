import io
import json
import zipfile
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from amo.api import create_app
from amo.catalog import inventory
from amo.engine import ingest, thread_evidence, training_rows
from amo.imports import array_items, load
from amo.schema import Event
from amo.storage import Store


def sample(source, model=None, **meta):
    return Event(
        client="chatgpt",
        source=source,
        metadata={"model_slug": model, **meta},
        event_id="receipt",
        message_id="m",
        conversation_id="c",
        observed_at=datetime.now(UTC),
        sequence=1,
        phase="final",
        text="A test sentence. " * 20,
    )


def test_inventory_and_duplicate_training(tmp_path):
    s = Store(tmp_path)
    ingest(s, sample("replay", "fake"))
    ingest(s, sample("live", "alpha"))
    ingest(s, sample("import", "alpha"))
    with s.db(True) as db:
        db.execute("update replies set review='approved'")
        assert len(list(training_rows(db, "chatgpt"))) == 1
        db.execute("update replies set review='quarantined' where source='import'")
        assert not list(training_rows(db, "chatgpt"))
    catalog = inventory(s)
    assert len(catalog["observations"]) == 2
    assert all(r["label"] == "alpha" for r in catalog["observations"])
    assert sum(r["quarantined"] for r in catalog["observations"]) == 1
    assert "test sentence" not in str(catalog)
    with TestClient(create_app(s, 18765), base_url="http://127.0.0.1:18765") as client:
        assert client.get("/api/catalog").status_code == 401
        token = client.post("/api/pair", json={"code": s.pairing()}).json()["token"]
        assert (
            client.get(
                "/api/catalog", headers={"Authorization": "Bearer " + token}
            ).json()
            == catalog
        )


def test_untrusted_configuration_and_conflicting_reports(tmp_path):
    s = Store(tmp_path)
    ingest(s, sample("live", configured_model="beta"))
    assert inventory(s)["observations"][0]["provenance"] == "configured"
    ingest(s, sample("import", "alpha"))
    ingest(s, sample("controlled", "gamma"))
    with s.db(True) as db:
        db.execute("update replies set review='approved'")
        assert not list(training_rows(db, "chatgpt"))


def test_export_stream_and_archive(tmp_path):
    s = Store(tmp_path)
    text = "可见内容" * 20000
    item = {
        "id": "example",
        "mapping": {
            "a": {
                "message": {
                    "author": {"role": "assistant"},
                    "create_time": datetime.now(UTC).timestamp(),
                    "metadata": {"model_slug": "alpha"},
                    "content": {"content_type": "text", "parts": [text]},
                }
            }
        },
    }
    payload = json.dumps([item], ensure_ascii=False)
    assert list(array_items(io.StringIO(payload))) == [item]
    item["mapping"]["a"]["message"]["content"]["parts"] = ["short reply"]
    with zipfile.ZipFile(tmp_path / "data.zip", "w") as z:
        z.writestr("nested/conversations-001.json", json.dumps([item]))
        z.writestr("conversations_002.json", "[]")
        z.writestr("account.json", "invalid")
    assert load(s, tmp_path / "data.zip") == 1
    assert load(s, tmp_path / "data.zip") == 0
    assert inventory(s)["observations"][0]["label"] == "alpha"
    with s.db() as db:
        assert db.execute("select raw from replies").fetchone()[0] is None
    for malformed in ["[{},]", "[{}", "{}", "[] extra", "[null]"]:
        with pytest.raises(ValueError):
            list(array_items(io.StringIO(malformed)))


def test_web_check_timeout_is_not_success(tmp_path, monkeypatch):
    from amo import cli, web_check

    s = Store(tmp_path)
    monkeypatch.setattr(cli, "running", lambda: True)
    monkeypatch.setattr(cli, "managed", lambda: True)
    monkeypatch.setattr(cli, "PORT", 18765)
    (tmp_path / "extension/dist").mkdir(parents=True)
    (tmp_path / "extension/dist/manifest.json").write_text("{}")
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    monkeypatch.setattr("builtins.input", lambda *args: "")
    ticks = iter([0, 901])
    from types import SimpleNamespace

    monkeypatch.setattr(
        web_check, "time", SimpleNamespace(monotonic=lambda: next(ticks))
    )
    with pytest.raises(SystemExit, match="本次未取得"):
        web_check.run(s)
    report = json.loads(
        next((tmp_path / "audits").glob("*.json")).read_text(encoding="utf8")
    )
    assert report["status"] == "no_samples"


@pytest.mark.parametrize("first_history", [False, True])
def test_history_never_overrides_stream(tmp_path, first_history):
    s = Store(tmp_path)
    history = sample(
        "live",
        resolved_model_slug="archive",
        web_capture="history_json",
        historical_dom=True,
    )
    live = sample(
        "live", "actual", web_capture="sse", historical_dom=False, sse_reported=True
    )
    first, second = (history, live) if first_history else (live, history)
    ingest(s, first)
    second.sequence = 2
    second.event_id = "second"
    record = ingest(s, second)["record"]
    assert record["reported_model"] == "actual"
    assert record["metadata"]["history_report"] == "archive"
    assert "history_stream_difference" in record["conflicts"]
    assert record["review"] == "quarantined"


def test_routing_end_to_end_and_budget_restore(tmp_path, monkeypatch):
    from amo.drift.routing import REFERENCE

    s = Store(tmp_path)
    start = datetime.now(UTC)

    def predict(*args, **kwargs):
        p = 0.05 if i < REFERENCE else 0.8
        a = {
            "status": "known",
            "label": "base" if p < 0.5 else "other",
            "scheme": "A",
            "uses_metadata": False,
            "calibration_scope": "full_response",
            "probabilities": {"base": 1 - p, "other": p},
        }
        return {**a, "model_version": "fixed", "schemes": {"A": a}}

    monkeypatch.setattr("amo.ml.predict", predict)
    for i in range(REFERENCE + 13):
        e = sample("replay", "base")
        e.conversation_id = str(i)
        e.event_id = str(i)
        e.observed_at = start + timedelta(seconds=i)
        record = ingest(s, e)["record"]
    profile = record["profile"]
    assert record["drift"]["routing"]["status"] == "suspected"
    assert record["review"] == "quarantined"
    with s.db(True) as db:
        assert (
            db.execute(
                "select count(*) from changes where json_extract(evidence,'$.kind')='suspected_routing_change'"
            ).fetchone()[0]
            == 1
        )
        db.execute("update replies set review='approved' where review='pending'")
        before = json.loads(
            db.execute("select state from profiles where id=?", (profile,)).fetchone()[
                0
            ]
        )["routing"]
    with TestClient(create_app(s, 18765), base_url="http://127.0.0.1:18765") as client:
        token = client.post("/api/pair", json={"code": s.pairing()}).json()["token"]
        client.headers["authorization"] = "Bearer " + token
        for suffix in ("", "?restore=1"):
            assert client.post("/api/baselines/" + profile + suffix).status_code == 200
    with s.db() as db:
        assert (
            json.loads(
                db.execute(
                    "select state from profiles where id=?", (profile,)
                ).fetchone()[0]
            )["routing"]
            == before
        )
    e.message_id = e.event_id = "additional"
    e.observed_at += timedelta(seconds=1)
    record = ingest(s, e)["record"]
    with s.db() as db:
        assert len(thread_evidence(s, db, record)) == 2
        assert record["drift"]["routing"]["counted"] is False


def test_private_import_preview_retention_and_branch(tmp_path, monkeypatch):
    from amo.imports import wizard

    s = Store(tmp_path)
    now = datetime.now(UTC).timestamp()

    def node(label, stamp):
        return {
            "parent": "root",
            "message": {
                "author": {"role": "assistant"},
                "create_time": stamp,
                "content": {"content_type": "text", "parts": ["private reply"]},
                "metadata": {"model_slug": label},
            },
        }

    data = [
        {
            "id": "thread",
            "mapping": {
                "root": {},
                "a": node("alpha", now - 10),
                "b": node("beta", now - 1),
                "expired": node("old", 1),
            },
        }
    ]
    path = tmp_path / "conversations.json"
    path.write_text(json.dumps(data))
    answers = iter([str(path), "", str(path), "IMPORT"])
    monkeypatch.setattr("builtins.input", lambda *args: next(answers))
    wizard(s)
    assert not inventory(s)["observations"]
    wizard(s)
    assert {r["label"] for r in inventory(s)["observations"]} == {"alpha", "beta"}
    with s.db() as db:
        assert (
            db.execute(
                "select count(*) from changes where kind='reported_switch'"
            ).fetchone()[0]
            == 0
        )
        assert (
            db.execute("select count(*) from replies where raw is not null").fetchone()[
                0
            ]
            == 0
        )
