"""Domain calibration must never learn from a local conversation or its claims."""

import json
import sqlite3
from datetime import UTC, datetime

import pytest

from amo import multiturn as m


def state(a, b, c):
    values = {"I": a, "J": b, "K": c}
    return {"version": m.VERSION, "scores": values, "top": m.winner(values)}


def test_window_does_not_let_one_confident_mistake_dominate():
    rows = [
        state(0.999, 0.0005, 0.0005),
        state(0.08, 0.53, 0.39),
        state(0.12, 0.51, 0.37),
    ]
    assert m.review(rows, "J") is None
    assert m.review(rows, "unknown") is None
    assert m.aggregate(rows[:2]) is None
    assert m.aggregate([rows[0], rows[1], rows[0]]) is None
    assert m.aggregate([rows[0], rows[1], rows[2] | {"version": "prior"}]) is None


def test_window_no_answer_label_in_classification():
    rows = [state(0.79, 0.11, 0.10), state(0.74, 0.07, 0.19), state(0.35, 0.04, 0.61)]
    before = m.aggregate(rows)
    assert before["top"] == "I" and before["support"] == 2
    assert m.review(rows, "I") is None
    assert m.review(rows, "J") == "I"
    assert m.review(rows, "K") is None
    assert m.aggregate(rows) == before
    assert m.aggregate(rows[::-1]) == before


def test_no_transfer_across_catalogs_or_untrusted_score_types():
    cfg = m.profile()
    names = [f"m{i}" for i in range(34)]
    cat = {
        "id": cfg["reference"],
        "labels": names,
        "auxiliary": {"labels": names, "weight": 0.4, "version": 1},
    }
    artifact = {"ensemble": {"catalog": cat}}
    e = {
        "id": cfg["reference"],
        "pair": 0.0,
        "values": [10] + [0] * 33,
        "auxiliary": [9] + [0] * 33,
    }
    r = m.signal(artifact, e)
    assert r["top"] == "m0" and r["plausible"] == 1 and r["agreement"]
    uniform = {**e, "ranking": "uniform-v1"}
    del uniform["pair"]
    assert m.signal(artifact, uniform) == r
    assert m.signal(artifact, uniform | {"ranking": "unknown"}) is None
    assert sum(r["scores"].values()) == pytest.approx(1.0)
    assert (
        m.signal(artifact, e | {"reported_model": "m3", "requested_model": "m4"}) == r
    )
    for change in (
        {"id": "wrong"},
        {"pair": False},
        {"auxiliary": [0] * 33},
        {"values": [float("nan")] * 34},
    ):
        assert m.signal(artifact, e | change) is None
    assert m.signal(artifact, e | {"auxiliary": [0, 20] + [0] * 32})["weak"]


def history(overrides=None):
    db = sqlite3.connect(":memory:")
    db.execute(
        "create table replies(id text,conversation_id text,client text,source text,phase text,review text,observed_at text,updated_at text,record text)"
    )
    for i in range(3):
        meta = {
            "background_main": True,
            "rollout_audited": True,
            "configured_model": "A",
        }
        if i == 1:
            meta.update(overrides or {})
        rec = {
            "tools": [
                {"name": "read", "status": "completed", "arguments": "not-for-transfer"}
            ],
            "family_id": str(i),
            "training_message": "t" + str(i),
            "metadata": meta,
            "features": {"catalog_evidence": {"index": i}, "usable_tokens": 98},
            "timing": {"started_at": f"2026-12-18T09:0{i}:00+00:00"},
        }
        db.execute(
            "insert into replies values(?, 's','codex','live','final','ok',?,?,?)",
            (
                str(i),
                rec["timing"]["started_at"],
                f"2026-12-18T09:0{i}:10+00:00",
                json.dumps(rec),
            ),
        )
    return db


def test_only_consecutive_completed_turns_before_anchor():
    db = history()
    since = datetime(2026, 12, 17, tzinfo=UTC)
    rows = list(m._history(db, "2", since))
    assert [e["index"] for e, _ in rows] == [2, 1, 0]
    assert "not-for-transfer" not in json.dumps(rows)
    assert len(list(m._history(db, "1", since))) == 2
    db.execute("update replies set review='quarantined' where id='1'")
    assert len(list(m._history(db, "2", since))) == 1
    db.close()


@pytest.mark.parametrize(
    "field",
    ["$.features.catalog_evidence.ranking", "$.text_check.text_revision"],
)
def test_no_history_across_change_to_uniform_scoring_or_text_processing(field):
    db = history()
    db.execute(
        "update replies set record=json_set(record,?,'new-version') where id='2'",
        (field,),
    )
    assert len(list(m._history(db, "2", datetime(2026, 12, 17, tzinfo=UTC)))) == 1
    db.close()


@pytest.mark.parametrize(
    "breakpoint",
    [
        {"configured_model": "B"},
        {"mixed_configuration": True},
        {"assisted": True},
        {"branched_history": True},
        {"rollout_audited": False},
        {"tool_environment": "b"},
        {"rollout_tool_context_mixed": True},
        {"reroute_count": 1},
    ],
)
def test_no_pooling_over_a_gap(breakpoint):
    db = history(breakpoint)
    assert len(list(m._history(db, "2", datetime(2026, 12, 17, tzinfo=UTC)))) == 1
    db.close()
