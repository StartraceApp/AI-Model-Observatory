import json
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from amo.api import create_app
from amo.codex import Reader
from amo.codex_context import tool_policy_tag
from amo.codex_history import run
from amo.rollout_monitor import inspect_notification, report_path, save_notification
from amo.schema import Metadata
from amo.storage import Store

THREAD = "00000000-0000-7000-a000-000000000001"


def test_rollout_pause_preserves_ordinary_capture(tmp_path):
    store = Store(tmp_path / "db")
    with store.db(True) as db:
        db.execute("INSERT INTO settings VALUES ('rollouts_enabled','false')")
    path = tmp_path / "rollout-main.jsonl"
    write(path, fixture_rows())
    assert run(file=path, db_root=store.root, apply=True)["counts"]["written"] == 1
    with store.db() as db:
        meta = json.loads(db.execute("SELECT record FROM replies").fetchone()[0])[
            "metadata"
        ]
        assert meta["configured_model"] == "fixture" and "rollout_audited" not in meta
        assert "compaction_config_tag" not in meta and "rollout_signals" not in meta
    assert report_path(store.path) == {"enabled": False}
    with store.db(True) as db:
        db.execute("UPDATE settings SET value='true' WHERE name='rollouts_enabled'")
    assert (
        run(file=path, db_root=store.root, apply=True)["counts"]["rollout_backfilled"]
        == 1
    )
    assert report_path(store.path)["coverage"]["audited_turns"] == 1


def notice(enrolled=True, thread=THREAD):
    return {
        "method": "thread/started",
        "params": {
            "thread": {
                "id": thread,
                "daybreakProgramPropagationEnrolled": enrolled,
                "preview": "private notification text",
            }
        },
    }


def record(kind, stamp, **details):
    return {"type": kind, "timestamp": stamp.isoformat(), "payload": details}


def write(path, rows):
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf8")


def fixture_rows(scope="user"):
    t = datetime.now(UTC) - timedelta(hours=2)
    policy = {
        "cwd": "private-workspace",
        "approval_policy": "never",
        "sandbox_policy": {"type": "read-only"},
        "permission_profile": {"type": "managed"},
        "disabled_plugin_ids": ["private-extension"],
        "collaboration_mode": {"mode": "default"},
    }
    context = record(
        "turn_context",
        t,
        turn_id="t1",
        model="fixture",
        effort="high",
        comp_hash="private-compact-tag",
        **policy,
    )
    return [
        record(
            "session_meta",
            t,
            source="vscode",
            thread_source=scope,
            id=THREAD,
            model_provider="example",
            cli_version="1.2",
        ),
        context,
        notice(thread="different"),
        notice(),
        notice(),
        record("event_msg", t, type="user_message", message=json.dumps(notice(False))),
        record(
            "event_msg",
            t + timedelta(seconds=5),
            type="task_complete",
            turn_id="t1",
            last_agent_message="finished",
        ),
    ]


def test_legacy_backfill_preserves_record_and_review(tmp_path):
    path = tmp_path / "rollout-example.jsonl"
    rows = fixture_rows()
    write(path, rows)
    store = Store(tmp_path / "state")
    first = run(file=path, apply=True, db_root=store.root)
    assert first["counts"]["written"] == 1
    with store.db(True) as db:
        r = json.loads(db.execute("SELECT record FROM replies").fetchone()[0])
        meta = r["metadata"]
        assert meta["compaction_config_tag"] == store.key(
            "codex.comp_hash", "private-compact-tag"
        )
        assert len(meta["rollout_tool_context"]) == 32
        assert [s["value"] for s in meta["rollout_signals"]] == ["enrolled"]
        assert "private" not in json.dumps(r)
        for k in (
            "compaction_config_tag",
            "rollout_signals",
            "rollout_tool_context",
            "rollout_audited",
        ):
            del meta[k]
        db.execute("UPDATE replies SET record=?, review='approved'", (json.dumps(r),))
    assert run(file=path, db_root=store.root)["counts"]["rollout_backfilled"] == 0
    assert (
        run(file=path, db_root=store.root, apply=True)["counts"]["rollout_backfilled"]
        == 1
    )
    assert (
        run(file=path, db_root=store.root, apply=True)["counts"]["rollout_backfilled"]
        == 0
    )
    with store.db() as db:
        row = db.execute("SELECT record,review FROM replies").fetchone()
        assert row["review"] == "approved"
        actual = json.loads(row["record"])
        for k in set(actual["metadata"]) - set(meta):
            del actual["metadata"][k]
        assert actual == r


def test_only_confirmed_main_and_exact_notification(tmp_path):
    path = tmp_path / "rollout-synthetic.jsonl"
    store = Store(tmp_path / "db")
    rows = fixture_rows("subagent")
    write(path, rows)
    Reader(store, path, "live").scan()
    with store.db() as db:
        meta = json.loads(db.execute("SELECT record FROM replies").fetchone()[0])[
            "metadata"
        ]
    assert (
        not {
            "rollout_signals",
            "rollout_audited",
            "compaction_config_tag",
            "rollout_tool_context",
        }
        & meta.keys()
    )
    with pytest.raises(ValidationError):
        Metadata(rollout_signals=[{"kind": "assignment", "value": "private"}])


def test_mix_and_resumed_cursor(tmp_path):
    store = Store(tmp_path / "db")
    path = tmp_path / "rollout-spot.jsonl"
    rows = fixture_rows()
    write(path, rows[:1])
    Reader(store, path, "live").scan()
    ctx = json.loads(json.dumps(rows[1]))
    ctx["payload"].update(comp_hash="different", disabled_plugin_ids=[])
    write(path, [*rows[:2], ctx, *rows[2:]])
    Reader(store, path, "live").scan()
    with store.db() as db:
        meta = json.loads(db.execute("SELECT record FROM replies").fetchone()[0])[
            "metadata"
        ]
        assert (
            meta["rollout_audited"]
            and meta["compaction_config_mixed"]
            and meta["rollout_tool_context_mixed"]
        )
    policy = rows[1]["payload"]
    assert tool_policy_tag(store, "same", policy) == tool_policy_tag(
        store, "same", dict(reversed(policy.items()))
    )
    assert tool_policy_tag(store, "same", policy | {"permission_profile": None}) is None


def test_thread_file_dedup_scope_deletion_and_authenticated_report(tmp_path):
    store = Store(tmp_path / "db")
    path = tmp_path / "notice.json"
    path.write_text(json.dumps(notice()), encoding="utf8")
    thread, signal = inspect_notification(path)
    assert signal["observed_at"] is None and "private" not in json.dumps(signal)
    with pytest.raises(ValueError):
        save_notification(store, thread, signal)
    log = tmp_path / "rollout-main.jsonl"
    rows = fixture_rows()
    write(log, [rows[0], rows[1], rows[-1]])
    run(file=log, db_root=store.root, apply=True)
    assert save_notification(store, thread, signal)
    assert not save_notification(store, thread, signal)
    path.write_text(json.dumps(notice(False)), encoding="utf8")
    assert save_notification(store, *inspect_notification(path))
    with TestClient(
        create_app(store, 18765), base_url="http://127.0.0.1:18765"
    ) as client:
        assert client.get("/api/codex-rollouts").status_code == 401
        client.headers["authorization"] = (
            "Bearer "
            + client.post("/api/pair", json={"code": store.pairing()}).json()["token"]
        )
        result = client.get("/api/codex-rollouts").json()
        native = result["thread_notifications"]
        assert (
            native["threads"]
            == native["conflicting_threads"]
            == native["enrolled_threads"]
            == native["not_enrolled_threads"]
            == 1
        )
        assert result["summary"]["explicit_turns"] == result["summary"]["changes"] == 0
        assert THREAD not in json.dumps(result) and "private" not in json.dumps(result)
        with store.db() as db:
            rid = db.execute("SELECT id FROM replies").fetchone()[0]
        assert client.delete("/api/records/" + rid).is_success
        assert (
            client.get("/api/codex-rollouts").json()["thread_notifications"]["threads"]
            == 0
        )
