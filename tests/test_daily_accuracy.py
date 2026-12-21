import json
import sqlite3
from contextlib import nullcontext
from types import SimpleNamespace

from amo import daily_accuracy as report


def test_daily_only_uses_receipted_current_ordinary_replies(monkeypatch, tmp_path):
    db = sqlite3.connect(":memory:")
    db.execute(
        "CREATE TABLE replies (id, client, source, phase, review, observed_at, record)"
    )
    store = SimpleNamespace(
        root=tmp_path, settings=lambda _: {}, db=lambda: nullcontext(db)
    )
    artifact = {"source_version": "new", "ensemble": {"terms": {"id": "key"}}}
    monkeypatch.setattr(report, "_load_snapshot", lambda _: ({}, artifact))
    monkeypatch.setattr(report, "_enabled", lambda _: True)
    x, y = report.PAIR
    base = {
        "features": {"style_evidence": {"id": "key"}},
        "metadata": {"background_main": True, "rollout_audited": True},
        "requested_models": [x],
        "response_model": y,
    }
    for n, extra in enumerate(
        (
            {},
            {"response_model": x},
            {"response_model": None, "reported_model": x},
            {"metadata": {"background_main": False, "rollout_audited": True}},
            {"routing_conflict": True},
            {"features": {"style_evidence": {"id": "old"}}},
            {"response_model": "gpt-6.3-astra"},
        )
    ):
        db.execute(
            "INSERT INTO replies VALUES (?,'codex','live','final','pending',?,?)",
            (n, n, json.dumps(base | extra)),
        )
    scores = {"version": "new", "label": y, "candidate_shares": {x: 0.2, y: 0.8}}
    monkeypatch.setattr(report, "match_stored", lambda _, rid: scores)
    assert report.daily_accuracy(store) == {
        "n": 3,
        "hits": 1,
        "pair_n": 2,
        "pair_hits": 1,
    }
    db.executemany(
        "INSERT INTO replies VALUES (?,'codex','live','final','pending',?,?)",
        [(n, n, json.dumps(base)) for n in range(8, 70)],
    )
    assert report.daily_accuracy(store) == {
        "n": 60,
        "hits": 60,
        "pair_n": 60,
        "pair_hits": 60,
    }
    # The catalog ranks a different model first. Never count the five-way
    # winner or older records as successes for the full ranking.
    artifact["ensemble"]["catalog"] = {"id": "wide"}
    scores["catalog_shares"] = {x: 0.1, y: 0.2, "outside": 0.7}
    for n, body in enumerate(("outside", y), start=70):
        item = base | {
            "response_model": body,
            "features": {"catalog_evidence": {"id": "wide"}},
        }
        db.execute(
            "INSERT INTO replies VALUES (?,'codex','live','final','pending',?,?)",
            (n, n, json.dumps(item)),
        )
    current = base | {
        "response_model": "outside",
        "features": {"catalog_evidence": {"id": "wide", "ranking": "uniform-v1"}},
    }
    db.execute(
        "INSERT INTO replies VALUES (72,'codex','live','final','pending',72,?)",
        (json.dumps(current),),
    )
    assert report.daily_accuracy(store) == {
        "n": 2,
        "hits": 1,
        "pair_n": 1,
        "pair_hits": 1,
    }
    monkeypatch.setattr(report, "_enabled", lambda _: False)
    assert report.daily_accuracy(store) is None
    db.close()
