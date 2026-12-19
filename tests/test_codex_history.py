import json
import sys
from datetime import UTC, datetime, timedelta

import pytest

from amo import codex_history as history
from amo.codex import Reader
from amo.storage import Store

NOW = datetime(2026, 1, 16, 12, tzinfo=UTC)
RECENT = NOW - timedelta(hours=1)


def line(outer, stamp, **payload):
    return (
        json.dumps({"type": outer, "timestamp": stamp.isoformat(), "payload": payload})
        + "\n"
    ).encode()


def header(**changes):
    meta = {
        "source": "vscode",
        "thread_source": "user",
        "id": "private-thread",
        "cli_version": "1.0",
    } | changes
    return line("session_meta", NOW - timedelta(days=400), **meta)


def turn(
    tid="private-turn",
    start=RECENT,
    end=None,
    terminal="task_complete",
    model="example-config",
    extra=b"",
):
    return (
        line("event_msg", start, type="task_started", turn_id=tid)
        + line("turn_context", start, turn_id=tid, model=model, effort="high")
        + line("event_msg", start, type="user_message", message="PRIVATE_PROMPT")
        + extra
        + line(
            "event_msg",
            end or start,
            type=terminal,
            turn_id=tid,
            last_agent_message="PRIVATE_ANSWER " * 100,
        )
    )


def execute(tmp_path, **kwargs):
    return history.run(as_of=NOW, db_root=tmp_path / "db", **kwargs)


def setting(store, name, value):
    with store.db(True) as db:
        db.execute(
            "INSERT OR REPLACE INTO settings VALUES (?,?)", (name, json.dumps(value))
        )


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.delenv("AMO_ENCODER_DIR", raising=False)


def test_preview_append_idempotence_and_privacy(tmp_path):
    path = tmp_path / "rollout-private.jsonl"
    reroute = line(
        "event_msg",
        RECENT,
        type="model_rerouted",
        from_model="example-config",
        to_model="example-resolved",
    )
    data = header() + turn(extra=reroute) + turn("second", terminal="turn_aborted")
    path.write_bytes(data[:-8])
    preview = execute(tmp_path, file=path)
    assert not (tmp_path / "db").exists()
    assert preview["counts"]["eligible"] == preview["counts"]["unfinished_tail"] == 1
    assert preview["configured_models"] == {"example-config": 1}
    assert preview["reported_models"] == {"example-resolved": 1}
    assert "private" not in json.dumps(preview).lower()
    assert execute(tmp_path, file=path, apply=True)["counts"]["written"] == 1
    assert path.read_bytes() == data[:-8]
    with path.open("ab") as stream:
        stream.write(data[-8:])
    second = execute(tmp_path, file=path, apply=True)
    assert second["counts"]["written"] == second["counts"]["duplicates"] == 1
    assert second["reported_models"] == {"unavailable": 1}
    assert execute(tmp_path, file=path)["counts"]["eligible"] == 0
    assert execute(tmp_path, file=path, apply=True)["counts"]["written"] == 0
    with Store(tmp_path / "db").db() as db:
        rows = db.execute("SELECT source,phase,raw,record FROM replies").fetchall()
        assert len(rows) == 2 and {r["phase"] for r in rows} == {"final", "cancelled"}
        for row in rows:
            assert row["source"] == "import" and row["raw"] is None
            assert (
                "PRIVATE_" not in row["record"] and '"semantic":' not in row["record"]
            )
        assert db.execute("SELECT COUNT(*) FROM cursors").fetchone()[0] == 0


@pytest.mark.parametrize("kind", ["model_reroute", "model_rerouted", "model/rerouted"])
def test_reroute_requires_a_matching_event_envelope(tmp_path, kind):
    path = tmp_path / "rollout-routing.jsonl"
    fields = {
        "type": kind,
        "from_model": "selected",
        "to_model": "served",
        "thread_id": "private-thread",
        "turn_id": "private-turn",
    }
    events = line("event_msg", RECENT, **fields)
    for change in (
        {"thread_id": "another-thread"},
        {"turn_id": "another-turn"},
        {"threadId": "another-thread"},
        {"turnId": "another-turn"},
        {"turn_id": ""},
        {"thread_id": None},
        {"to_model": ["bad"]},
    ):
        events += line("event_msg", RECENT, **(fields | {"to_model": "wrong"} | change))
    events += line("response_item", RECENT, **(fields | {"to_model": "wrong"}))
    path.write_bytes(header() + turn(extra=events))
    assert execute(tmp_path, file=path, apply=True)["counts"]["written"] == 1
    with Store(tmp_path / "db").db() as db:
        row = json.loads(db.execute("SELECT record FROM replies").fetchone()[0])
    assert row["reported_model"] == "served"
    assert row["metadata"]["requested_model_slug"] == "selected"
    assert row["metadata"]["reroute_count"] == 1


def test_sources_duplicates_and_turn_not_directory_time(tmp_path):
    root = tmp_path / "sessions"
    folder = root / "2024" / "01" / "02"
    folder.mkdir(parents=True)
    metas = [
        {},
        {"source": "cli"},
        {"source": {"subagent": {"thread_spawn": {}}}},
        {"thread_source": "internal"},
        {"source": "unknown"},
        {"source": None},
        {"forked_from_id": "parent"},
    ]
    for i, meta in enumerate(metas):
        (folder / f"rollout-{i}.jsonl").write_bytes(header(**meta) + turn())
    (folder / "unrelated.jsonl").write_bytes(header() + turn("other"))
    counts = execute(tmp_path, days=1, root=root)["counts"]
    assert counts["files"] == 7 and counts["main_files"] == 2
    assert (
        counts["eligible"]
        == counts["duplicates"]
        == counts["fork"]
        == counts["subagent"]
        == 1
    )
    assert counts["unknown_source"] == 3


def test_boundaries_retention_and_timezones(tmp_path):
    store = Store(tmp_path / "db")
    setting(store, "retention_days", 2)
    root = tmp_path / "sessions"
    folder = root / "2024" / "02" / "01"
    folder.mkdir(parents=True)
    path = folder / "rollout-time.jsonl"
    edge = NOW - timedelta(days=2)
    path.write_bytes(
        header()
        + turn("boundary", edge, end=NOW)
        + turn("cross", edge - timedelta(seconds=1), end=NOW)
        + turn("future", RECENT, end=NOW + timedelta(seconds=1))
        + turn("naive", RECENT.replace(tzinfo=None))
        + turn("inherited", NOW - timedelta(days=401))
    )
    counts = execute(tmp_path, root=root, days=7)["counts"]
    assert (
        counts["eligible"] == counts["before_session"] == counts["invalid_turns"] == 1
    )
    assert counts["outside_or_invalid_time"] == 2
    assert execute(tmp_path, root=root, days=1)["counts"]["eligible"] == 0
    assert execute(tmp_path, file=path)["counts"]["eligible"] == 1
    setting(store, "retention_days", 0)
    assert execute(tmp_path, file=path)["counts"]["eligible"] == 2


@pytest.mark.parametrize(
    "key", ["save_raw", "store_vectors", "capture_enabled", "codex_enabled"]
)
def test_policy_blocks_apply(tmp_path, key):
    path = tmp_path / "rollout-one.jsonl"
    path.write_bytes(header() + turn())
    store = Store(tmp_path / "db")
    setting(store, key, key in ("save_raw", "store_vectors"))
    assert execute(tmp_path, file=path, apply=True)["counts"]["written"] == 0
    with store.db() as db:
        assert db.execute("SELECT COUNT(*) FROM replies").fetchone()[0] == 0


def test_privacy_rechecked_at_write(tmp_path, monkeypatch):
    path = tmp_path / "rollout-one.jsonl"
    path.write_bytes(header() + turn())
    original = history.ingest

    def switch(store, event, **kwargs):
        setting(store, "save_raw", True)
        return original(store, event, **kwargs)

    monkeypatch.setattr(history, "ingest", switch)
    counts = execute(tmp_path, file=path, apply=True)["counts"]
    assert counts["permission_or_policy_blocked"] == 1 and counts["written"] == 0
    with Store(tmp_path / "db").db() as db:
        assert db.execute("SELECT COUNT(*) FROM replies").fetchone()[0] == 0


def test_damaged_turns_do_not_block_later_ones(tmp_path, monkeypatch):
    monkeypatch.setattr(history, "MAX_LINE", 2000)
    path = tmp_path / "rollout-broken.jsonl"
    excessive = line(
        "token_usage_record", RECENT, turn_token_usage={"total_tokens": 10**20}
    )
    path.write_bytes(
        header()
        + turn("broken", extra=b"not JSON\n")
        + turn("large", extra=b"A" * 6000 + b"\n")
        + turn("counter", extra=excessive)
        + turn("valid", model="C:/PRIVATE/PATH")
    )
    result = execute(tmp_path, file=path, apply=True)
    counts = result["counts"]
    assert (
        counts["invalid_lines"]
        == counts["oversized_lines"]
        == counts["invalid_turns"]
        == 1
    )
    assert counts["written"] == 1 and "PRIVATE" not in json.dumps(result)


def test_existing_live_reply_not_copied(tmp_path):
    path = tmp_path / "rollout-live.jsonl"
    path.write_bytes(header() + turn())
    assert Reader(Store(tmp_path / "db"), path, "live").scan() == 1
    counts = execute(tmp_path, file=path, apply=True)["counts"]
    assert counts["duplicates"] == 1 and counts["written"] == 0


def test_cli_redacts_bad_path(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("AMO_HOME", str(tmp_path / "db"))
    monkeypatch.setattr(
        sys, "argv", ["history", "--file", str(tmp_path / "private-path")]
    )
    with pytest.raises(SystemExit) as error:
        history.main()
    assert error.value.code == 2
    capture = capsys.readouterr()
    assert "private-path" not in capture.out + capture.err
    assert json.loads(capture.out)["counts"]["failed"] == 1


def test_existing_partial_import_is_completed_and_v3_metadata_survives(tmp_path):
    path = tmp_path / "rollout-partial.jsonl"
    extra = line(
        "event_msg",
        RECENT,
        type="thread_settings_applied",
        turn_id="private-turn",
        thread_settings={"service_tier": "priority"},
    )
    data = header() + turn(extra=extra)
    path.write_bytes(b"".join(data.splitlines(keepends=True)[:-1]))
    store = Store(tmp_path / "db")
    assert Reader(store, path, "import").scan() == 1
    path.write_bytes(data)
    assert execute(tmp_path, file=path, apply=True)["counts"]["written"] == 1
    with store.db() as db:
        rows = db.execute("SELECT phase,record FROM replies").fetchall()
        assert len(rows) == 1 and rows[0]["phase"] == "final"
        assert json.loads(rows[0]["record"])["metadata"]["service_tier"] == "priority"


def test_secondary_header_and_unmatched_end_are_not_attributed(tmp_path):
    path = tmp_path / "rollout-mixed.jsonl"
    path.write_bytes(
        header()
        + line("event_msg", RECENT, type="task_started", turn_id="one")
        + line("event_msg", RECENT, type="task_complete", turn_id="other")
        + header(source="unknown")
        + turn("later")
    )
    counts = execute(tmp_path, file=path)["counts"]
    assert counts["unmatched_terminal"] == counts["additional_session_boundary"] == 1
    assert counts["eligible"] == 0


def test_cli_default_preview_suppresses_incidental_output(
    tmp_path, monkeypatch, capsys
):
    path = tmp_path / "rollout-private.jsonl"
    path.write_bytes(header() + turn())
    monkeypatch.setenv("AMO_HOME", str(tmp_path / "db"))
    monkeypatch.setattr(sys, "argv", ["history", "--file", str(path)])
    original = history.run

    def noisy(**kwargs):
        print("PRIVATE")
        print("PRIVATE", file=sys.stderr)
        return original(**kwargs, as_of=NOW)

    monkeypatch.setattr(history, "run", noisy)
    history.main()
    captured = capsys.readouterr()
    assert not captured.err and "PRIVATE" not in captured.out
    assert json.loads(captured.out)["mode"] == "preview"
    assert not (tmp_path / "db").exists()


def test_flat_archived_main_only(tmp_path):
    root = tmp_path / "archived_sessions"
    root.mkdir()
    (root / "rollout-main.jsonl").write_bytes(header() + turn())
    (root / "rollout-child.jsonl").write_bytes(
        header(thread_source="agent_created_thread") + turn()
    )
    first = execute(tmp_path, root=root, days=30, apply=True)["counts"]
    assert first["written"] == 1 and first["unknown_source"] == 1
    assert execute(tmp_path, root=root, days=30, apply=True)["counts"]["written"] == 0
