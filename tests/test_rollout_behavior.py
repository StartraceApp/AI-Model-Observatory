"""Weekly behavior comparisons using generated Codex records in temporary SQLite."""

from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from amo.ml import extract
from amo.rollout_behavior import (
    MIN_THREADS,
    WEEK_ALPHA,
    _energy,
    apply_week_lock,
    assemble_behavior,
)
from amo.storage import Store, dump

END = datetime(2026, 11, 30, tzinfo=UTC)
MIDDLE = END - timedelta(days=7)
START = MIDDLE - timedelta(days=7)
PROMPT = "Explain how a queue and a stack differ when a new item is added."
STABLE = (
    "A queue keeps the items in arrival order. A stack returns the most recently added item. "
    "Both structures allow another item to be added before the next item is removed. "
)
META = {
    "rollout_audited": True,
    "configured_model": "example",
    "client_version": "1.6",
    "reasoning_effort": "high",
    "service_tier": "standard",
    "rollout_tool_context": "a" * 32,
}


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.delenv("AMO_ENCODER_DIR", raising=False)
    store = Store(tmp_path / "weekly")
    with store.db(True) as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS rollout_behavior_weeks(week_end TEXT PRIMARY KEY,panel_digest TEXT NOT NULL)"
        )
        yield conn


def insert(
    db,
    i,
    w,
    *,
    thread=None,
    turn=None,
    feat=None,
    meta=None,
    stamp=None,
    start=None,
    phase="final",
    source="import",
    client="codex",
):
    at = stamp or (START if w == 0 else MIDDLE) + timedelta(hours=1)
    row = {
        "training_thread": thread or f"private-thread-{w}-{i}",
        "training_message": turn or f"private-turn-{w}-{i}",
        "timing": {"started_at": (start or at).isoformat(), "ttft_ms": 12345},
        "features": feat or extract(STABLE, PROMPT),
        "metadata": META | (meta or {}),
        "reported_model": "irrelevant-model-name",
    }
    db.execute(
        "INSERT INTO replies(id,client,source,conversation_id,message_id,observed_at,updated_at,sequence,phase,profile,record,raw) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            str(i) + ":" + str(w) + ":" + source,
            client,
            source,
            "aliasthread",
            "aliasmsg",
            at.isoformat(),
            at.isoformat(),
            1,
            phase,
            "unused",
            dump(row),
            "PRIVATE RAW",
        ),
    )


def fill(db, n=32):
    f = extract(STABLE, PROMPT)
    for w in range(2):
        for i in range(n):
            insert(db, i, w, feat=f)


def test_stable_panel_dates_and_immutable_decision(db):
    fill(db)
    first = assemble_behavior(db, END + timedelta(days=2))
    assert first == assemble_behavior(db, END)
    assert (
        first["status"] == "no_detected_difference"
        and first["groups"][0]["p_value"] == 1
    )
    assert [first[k] for k in ("prior_start", "recent_start", "week_end")] == [
        dt.isoformat() for dt in (START, MIDDLE, END)
    ]
    assert first["prior_threads"] == first["recent_threads"] == 32
    frozen = apply_week_lock(db, first)
    assert (
        "panel_digest" not in frozen
        and "PRIVATE" not in dump(frozen)
        and "private-thread" not in dump(frozen)
    )
    assert frozen == apply_week_lock(db, assemble_behavior(db, END + timedelta(days=5)))
    db.execute(
        "UPDATE replies SET record=json_set(record,'$.features.behavior.newlines',0.1234) WHERE id='0:1:import'"
    )
    updated = apply_week_lock(db, assemble_behavior(db, END))
    assert updated["status"] == "insufficient" and updated["reason"] == "panel_changed"
    assert (
        updated["groups"] == []
        and updated["tested_groups"] == updated["flagged_groups"] == 0
    )
    assert db.execute("SELECT count(*) FROM rollout_behavior_weeks").fetchone()[0] == 1


def test_energy_detects_two_component_mixture_with_identical_mean(db):
    f = extract(STABLE, PROMPT)
    for w in range(2):
        for i in range(32):
            # A base grammar and two opposing line/paragraph arrangements have
            # the same means in the monitored dimensions and different dispersion.
            b = dict(f["behavior"])
            b["newlines"] = 0.1 if w == 0 else (0 if i % 2 else 0.2)
            b["paragraph_chars_mean"] = 100 if w == 0 else (30 if i % 2 else 170)
            insert(db, i, w, feat=dict(f, behavior=b))
    r = assemble_behavior(db, END)
    assert r["status"] == "difference_observed" and r["flagged_groups"] == 1
    assert r["groups"][0]["p_value"] <= WEEK_ALPHA
    assert 0 < r["groups"][0]["energy"]
    assert r["groups"][0]["alpha"] == WEEK_ALPHA


def test_canonical_selection_conditions_and_window_boundaries(db):
    fill(db, n=MIN_THREADS)
    insert(db, 0, 1, source="live")  # same canonical turn as import
    insert(db, "extra", 1, thread="private-thread-1-1")  # same thread, another turn
    insert(db, "across", 0, thread="private-thread-1-0", phase="partial")
    insert(db, "crossing", 1, start=START)
    insert(db, "edge", 1, stamp=END)
    insert(db, "at-start", 0, stamp=START)
    insert(db, "replay", 1, source="replay")
    insert(db, "web", 1, client="chatgpt")
    for i, m in enumerate(
        [
            {"rollout_audited": False},
            {"assisted": True},
            {"service_tier": None},
            {"mixed_configuration": True},
            {"rollout_tool_context": None},
            {"error_code": "failed"},
            {"reroute_count": 2},
        ]
    ):
        insert(db, f"excluded-{i}", 1, meta=m)
    r = assemble_behavior(db, END)
    assert r["cross_week_threads"] == 2
    assert (
        r["prior_threads"] == MIN_THREADS + 1 and r["recent_threads"] == MIN_THREADS - 1
    )
    assert r["status"] == "insufficient" and r["panel_digest"] is None
    assert r["excluded"]["missing_tool_context"] == 1
    assert apply_week_lock(db, r)["status"] == "insufficient"
    assert db.execute("SELECT count(*) FROM rollout_behavior_weeks").fetchone()[0] == 0


def test_group_control_distinctions_false_coverage_and_replay(db):
    fill(db, n=MIN_THREADS)
    for i in range(16):
        insert(
            db,
            "split-" + str(i),
            0,
            meta={"tool_environment": "A", "rollout_tool_context": None},
        )
        insert(
            db, "split-" + str(i), 1, meta={"tool_environment": "A"}
        )  # namespaced tuples differ
    r = assemble_behavior(db, END)
    assert (
        r["tested_groups"] == 1
        and r["prior_threads"] == 32
        and r["groups"][0]["used_per_week"] == 16
    )
    # Alias conflicts (same canonical turn, different observed context) drop that turn.
    insert(db, 0, 0, source="live", meta={"client_version": "2"})
    assert assemble_behavior(db, END)["tested_groups"] == 0


def test_irrelevant_channels_ignored_and_group_multiplicity(db):
    fill(db, n=MIN_THREADS)
    for i in range(MIN_THREADS):
        for w in range(2):
            insert(db, "b" + str(i), w, meta={"configured_model": "example-b"})
    r = assemble_behavior(db, END)
    assert r["tested_groups"] == 2 and all(
        g["alpha"] == WEEK_ALPHA / 2 for g in r["groups"]
    )
    db.execute(
        "UPDATE replies SET record=json_set(record,'$.features.semantic',json('[10,15]'),'$.timing.ttft_ms',90000,'$.reported_model','NEW','$.features.behavior.model_slug',100,'$.inference.label','SECRET')"
    )
    assert assemble_behavior(db, END) == r


def test_energy_nonzero_on_correlation_change_with_stable_marginals():
    a = [(0.0, 0.0), (1.0, 1.0)] * 16
    b = [(0.0, 1.0), (1.0, 0.0)] * 16
    assert np.array_equal(np.mean(a, axis=0), np.mean(b, axis=0))
    stat, p = _energy(a, b)
    assert stat > 0 and p <= WEEK_ALPHA
    assert _energy(a, a)[1] == 1.0


def test_tool_context_changes_and_scan_overflow(db, monkeypatch):
    fill(db, n=MIN_THREADS)
    db.execute(
        "UPDATE replies SET record=json_set(record,'$.metadata.rollout_tool_context_mixed',json('true')) WHERE id='0:1:import'"
    )
    result = assemble_behavior(db, END)
    assert result["recent_threads"] == MIN_THREADS - 1
    assert result["status"] == "insufficient"
    monkeypatch.setattr("amo.rollout_behavior.MAX_ROWS", 3)
    limited = assemble_behavior(db, END)
    assert (
        limited["reason"] == "row_limit"
        and limited["groups"] == []
        and limited["panel_digest"] is None
    )


def test_existing_lock_is_read_only_even_for_changed_data(db):
    fill(db)
    summary = assemble_behavior(db, END)
    apply_week_lock(db, summary)

    def deny_write(action, *_):
        import sqlite3

        return (
            sqlite3.SQLITE_DENY
            if action
            in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE)
            else sqlite3.SQLITE_OK
        )

    db.set_authorizer(deny_write)
    try:
        assert apply_week_lock(db, summary)["status"] == "no_detected_difference"
        assert (
            apply_week_lock(db, dict(summary, panel_digest="changed"))["reason"]
            == "panel_changed"
        )
    finally:
        db.set_authorizer(None)


def test_seeded_stable_and_mixture_simulation():
    # Reproducible sensitivity check with synthetic standardized features.
    rng = np.random.default_rng(9142)
    stable = mixture = 0
    for _ in range(64):
        previous = rng.normal(0, 1, (32, 4))
        recent = rng.normal(0, 1, (32, 4))
        mixed = 0.3 * rng.normal(0, 1, (32, 4)) + np.tile(
            [[-2.0, 2.0, -2.0, 2.0], [2.0, -2.0, 2.0, -2.0]], (16, 1)
        )
        rng.shuffle(mixed)
        stable += int(_energy(previous, recent)[1] <= WEEK_ALPHA)
        mixture += int(_energy(previous, mixed)[1] <= WEEK_ALPHA)
    assert stable == 0 and mixture == 60
