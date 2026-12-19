import json
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from amo.api import create_app
from amo.engine import ingest
from amo.model_inventory import catalog_ranking, catalog_shares
from amo.reply_compare import behavior_summary, fingerprint_signal
from amo.reply_snapshot import format_snapshot
from amo.schema import Event
from amo.storage import Store, now

ORIGIN = "http://127.0.0.1:18765"
KEY = "a" * 64
MODEL = {
    "id": "fixture-a",
    "api": True,
    "codex": "list",
    "kind": "text",
    "base": "fixture-a",
    "canonical": None,
    "samples": 12,
    "state": "ready",
}


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setenv("AMO_HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    store = Store()
    # Skip lifespan: these requests must never start the monitor or update worker.
    with closing(TestClient(create_app(store, 18765), base_url=ORIGIN)) as client:
        client.headers["authorization"] = "Bearer " + store.pair(
            store.pairing(), ORIGIN
        )
        yield store, client


@pytest.fixture
def catalog(monkeypatch):
    panel = {
        "id": KEY,
        "labels": ["fixture-b", "fixture-a"],
        "models": [
            MODEL | {"private": "hidden"},
            MODEL | {"id": "fixture-b", "codex": None},
            MODEL | {"id": "invalid\nfield"},
            MODEL | {"api": "hidden"},
        ],
        "terms": {"weights": {"hidden": [1, 2]}},
    }
    monkeypatch.setattr(
        "amo.reply_similarity._load_snapshot",
        lambda path: ({}, {"ensemble": {"catalog": panel}}),
    )
    return panel


def test_inventory_is_private_and_allowlisted(local, catalog):
    _, client = local
    path = "/api/model-inventory"
    assert client.get(path, headers={"authorization": ""}).status_code == 401
    assert (
        client.get(
            path, headers={"origin": "chrome-extension://" + "a" * 32}
        ).status_code
        == 403
    )
    response = client.get(path)
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {
        "models": [MODEL, MODEL | {"id": "fixture-b", "codex": None}]
    }


def test_missing_legacy_and_broken_snapshots(local):
    store, client = local
    path = store.root / "references" / "reply-controls-v1.json"
    path.parent.mkdir(exist_ok=True)
    for payload in (None, "{}", "{broken", '{"style_model":null}'):
        if payload is not None:
            path.write_text(payload, encoding="utf-8")
        assert client.get("/api/model-inventory").json() == {"models": []}
        assert catalog_shares(store.root, {"id": KEY, "values": [0, 0]}) is None


def test_record_specific_shares_and_catalog_rotation(local, catalog, monkeypatch):
    store, client = local
    monkeypatch.setattr("amo.reply_similarity.match_stored", lambda *_: None)
    event = Event(
        event_id="1",
        client="codex",
        source="live",
        conversation_id="example",
        message_id="sample",
        observed_at=now(),
        sequence=1,
        phase="final",
        text="Synthetic input only.",
    )
    record = ingest(store, event)["record"]
    path = "/api/records/" + record["id"]
    assert "catalog_shares" not in client.get(path).json()
    record["features"]["catalog_evidence"] = {"id": KEY, "values": [1001, 1000]}
    with store.db(True) as db:
        db.execute(
            "UPDATE replies SET record=? WHERE id=?", (json.dumps(record), record["id"])
        )
    detail = client.get(path).json()
    assert detail["catalog_shares"] == pytest.approx(
        {"fixture-b": 0.7310585786, "fixture-a": 0.2689414214}
    )
    assert "catalog_evidence" not in detail["features"]
    assert "catalog_shares" not in client.get("/api/state").json()["records"][0]
    catalog["id"] = "b" * 64
    assert "catalog_shares" not in client.get(path).json()


def test_invalid_scores_and_labels_are_omitted(tmp_path, catalog):
    for values in (
        None,
        [0],
        [1, True],
        ["2", 1],
        [float("nan"), 0],
        [float("inf"), 0],
    ):
        assert catalog_shares(tmp_path, {"id": KEY, "values": values}) is None
    catalog["labels"] = ["same", "same"]
    assert catalog_shares(tmp_path, {"id": KEY, "values": [1, 2]}) is None


def test_full_ranking_preserves_mass_and_independent_warning(catalog, tmp_path):
    catalog["labels"] = names = [f"model-{i:02}" for i in range(34)]
    artifact = {
        "labels": names[:5],
        "ensemble": {"catalog": catalog, "terms": {"id": "style-key"}},
    }
    scores = dict(zip(names[:5], (0.8, 0.1, 0.05, 0.03, 0.02), strict=True))
    reference = {
        "method": "style_ensemble",
        "pool": "controlled_reference",
        "version": "v1",
        "candidate_shares": scores.copy(),
    }
    features = {
        "style_evidence": {"id": "style-key", "values": [1] * 5},
        "catalog_evidence": {"id": KEY, "values": [0.0] * 34},
    }
    raw = catalog_shares(tmp_path, features["catalog_evidence"])
    ranked = catalog_ranking(artifact, features, reference)
    assert sum(ranked.values()) == pytest.approx(1)
    assert sum(ranked[n] for n in names[:5]) == pytest.approx(5 / 34)
    assert ranked[names[0]] == pytest.approx(2.5 / 34)
    assert all(ranked[n] == raw[n] for n in names[5:])
    assert reference["candidate_shares"] == scores
    for name in names:
        features["catalog_evidence"]["values"] = [9 if n == name else 0 for n in names]
        ranked = catalog_ranking(artifact, features, reference)
        match = reference | {"catalog_shares": ranked}
        brief = behavior_summary(match)
        assert brief["candidate_count"] == 34 and brief["models"][0]["name"] == name
        assert fingerprint_signal(match, names[1])["name"] == names[0]
    features["style_evidence"]["id"] = "old"
    assert catalog_ranking(artifact, features, reference) == catalog_shares(
        tmp_path, features["catalog_evidence"]
    )
    features["catalog_evidence"]["id"] = "other"
    assert catalog_ranking(artifact, features, reference) is None


def test_close_catalog_leaders_are_compact_and_clickable():
    from amo.engine import without_monitor_footer

    rid = "b" * 32
    scores = {f"other-{i:02}": 0.024 for i in range(30)}
    scores.update(
        {"fourth": 0.061, "third": 0.062, "second": 0.067, "top-canary": 0.09}
    )
    match = {"catalog_shares": scores}
    brief = behavior_summary(match)
    assert [m["name"] for m in brief["models"]] == ["top-canary"]
    scores.update(
        {"top-canary": 0.075, "fourth": 0.064, "third": 0.066, "second": 0.075}
    )
    url = f"{ORIGIN}/#reply/{rid}"
    line = format_snapshot({"historical_match": match, "detail_url": url})
    assert (
        line == f"[second（7.5%） · top-canary（7.5%）【灰测】 · third（6.6%）]({url})"
    )
    assert without_monitor_footer("body\n" + line, rid) == "body"
    assert not any(
        m["gray"] for m in behavior_summary(match, rollouts_enabled=False)["models"]
    )
