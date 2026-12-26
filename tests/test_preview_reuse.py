"""Verify the warning path never ranks the same measured reply twice."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest

from amo import reply_compare, reply_similarity, reply_snapshot, reply_terms
from amo.storage import Store, dump


def test_preview_reuses_only_this_drafts_warning_fields(tmp_path, monkeypatch):
    store = Store(tmp_path)
    now = datetime.now(UTC)
    since = now - timedelta(minutes=3)
    start = (now - timedelta(minutes=1)).isoformat()
    with store.db(True) as db:
        db.executemany(
            "INSERT OR REPLACE INTO settings VALUES (?,?)",
            [("monitor_enabled", "true"), ("monitor_since", dump(since.isoformat()))],
        )
    sample = "这是一段虚构的周末安排，上午散步，下午回家整理照片。" * 6
    style = {"id": "c" * 64, "values": [2.0, 0.0, 0.0]}
    shares = {"m1": 0.8, "m2": 0.1, "m3": 0.1}
    observations = []

    def measure(index, target, language, task, features, **kwargs):
        assert kwargs["draft"] == sample
        features["style_evidence"] = style
        features["catalog_evidence"] = {"id": "d" * 64}
        observations.append(features["usable_tokens"])
        return {
            "pool": "controlled_reference",
            "method": reply_compare.METHOD,
            "version": "demo",
            "candidate_shares": shares,
            "catalog_shares": shares,
        }

    def warning(index, thread, current, requested, signal, features, **kwargs):
        assert features == {"usable_tokens": observations[0], "style_evidence": style}
        assert requested == "m2" and signal["name"] == "m1"
        assert kwargs["score"]["shares"] == shares
        return {"kind": "fingerprint_trend"}

    monkeypatch.setattr(reply_similarity, "_reference_match", measure)
    monkeypatch.setattr("amo.probe_queue.confirm_mode", lambda _: False)
    monkeypatch.setattr("amo.monitor_signals.preview_warning", warning)
    monkeypatch.setattr("amo.reply_prediction.reply_prediction", lambda *a, **k: None)
    monkeypatch.setattr("amo.reply_display._gray_models", frozenset)
    monkeypatch.setattr("amo.reply_compare.previous_warning", lambda *a: None)
    monkeypatch.setattr("amo.reply_compare.catalog_hint", lambda *a: None)
    monkeypatch.setattr(
        reply_terms, "attach_term_scores", lambda *a: pytest.fail("second pass")
    )
    monkeypatch.setattr(
        reply_similarity,
        "add_text_evidence",
        lambda *a: pytest.fail("rescored preview"),
    )
    with store.db() as db:
        settings = store.settings(db)
        settings.update(
            inference_enabled=True,
            receipts_enabled=True,
            drift_enabled=True,
            reminders_enabled=True,
            probe_context_enabled=False,
        )
        index = SimpleNamespace(db=db, key=store.key, settings=settings)
        result = reply_snapshot._decorate(
            index,
            str(uuid4()),
            str(uuid4()),
            "a" * 32,
            {"state": "active", "started_at": start, "configured_model": "m2"},
            sample,
            since,
            tmp_path,
            branch=False,
        )
    assert len(observations) == 1 and observations[0] >= 32
    assert result["fingerprint_trend"]
    assert result["historical_match"]["catalog_shares"] == shares
    for field in ("style_evidence", "catalog_evidence", "warning_features", sample):
        assert field not in dump(result)
