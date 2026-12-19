import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from threading import Event
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from amo.api import create_app
from amo.background import BackgroundMonitor, configure
from amo.monitor_capture import SessionTails
from amo.reply_display import model_summary
from amo.reply_evidence import logged_models
from amo.reply_snapshot import read_turn, snapshot
from amo.storage import Store, dump

THREAD, TURN = str(uuid4()), str(uuid4())
NOW = datetime(2026, 12, 10, 18, 0, 0, 500000, tzinfo=UTC)
SCOPE = (
    f"session_loop{{thread_id={THREAD}}}:"
    f'submission_dispatch{{otel.name="submission_dispatch" submission.id="{TURN}" codex.op="turn_input"}}:'
    f'codex.turn_input{{conversation.id={THREAD} turn.id="{TURN}"}}:'
    f"turn{{otel.name=turn thread.id={THREAD} turn.id={TURN} model=configured}}:"
    f"session_task.run:run_turn{{conversation.id={THREAD} turn.id={TURN}}}:"
    f'run_sampling_request{{turn_id={TURN} model=configured cwd="D:\\Work with spaces"}}:'
    f"try_run_sampling_request{{turn_id={TURN} model=configured}}"
)
MATCH = "server reported model Observed-A (matches requested model)"
DIFFERENT = "server reported model Observed-B while requested model was configured"


def populate(path, cases):
    with sqlite3.connect(path) as db:
        db.execute(
            "CREATE TABLE logs(id INTEGER PRIMARY KEY,ts,ts_nanos,level,target,thread_id,feedback_log_body)"
        )
        for scope, message, overrides in cases:
            row = {
                "ts": int(NOW.timestamp()),
                "ns": 500000000,
                "level": "INFO",
                "target": "codex_core::session",
                "thread": THREAD,
                "body": f"{scope}: {message}",
            }
            row.update(overrides)
            db.execute(
                "INSERT INTO logs VALUES(NULL,:ts,:ns,:level,:target,:thread,:body)",
                row,
            )


def test_canonical_sampling_only(tmp_path):
    other = str(uuid4())
    cases = [
        (SCOPE, DIFFERENT, {"level": "WARN", "ns": 500000010}),
        (SCOPE, MATCH, {}),
        (SCOPE, MATCH, {"ns": 500000020}),
    ]
    noise = MATCH.replace("Observed-A", "Wrong")
    cases += [
        (SCOPE, noise, value)
        for value in (
            {"thread": other},
            {"target": "codex_core::session::turn"},
            {"level": "DEBUG"},
            {"ns": 499999999},
            {"ns": 500001001},
        )
    ]
    cases += [
        (scope, noise, {})
        for scope in (
            SCOPE.replace(TURN, other),
            SCOPE.replace(THREAD, other),
            SCOPE.replace("turn_input", "compact"),
            SCOPE + ":tool.subagent",
            SCOPE + ": explanation quoting the following log",
            SCOPE.replace("session_task.run", "compact"),
        )
    ]
    cases += [
        (SCOPE, noise + suffix, {}) for suffix in (" additional body", "\n", ": other")
    ]
    cases += [(SCOPE, DIFFERENT.replace("Observed-B", "Wrong"), {"level": "INFO"})]
    populate(tmp_path / "logs_2.sqlite", cases)
    populate(tmp_path / "logs_1.sqlite", [(SCOPE, MATCH, {"ns": 500000001})])
    assert logged_models(
        tmp_path, THREAD, TURN, NOW, NOW + timedelta(microseconds=1)
    ) == [
        "Observed-A",
        "Observed-B",
    ]


def test_missing_malformed_database_and_missing_wal_shm(tmp_path):
    def read():
        return logged_models(tmp_path, THREAD, TURN, NOW, NOW)

    assert read() == []
    assert list(tmp_path.iterdir()) == []
    (tmp_path / "logs_1.sqlite").write_bytes(b"broken database")
    populate(tmp_path / "logs_2.sqlite", [(SCOPE, MATCH, {})])
    (tmp_path / "logs_2.sqlite-wal").touch()
    assert read() == []
    assert not (tmp_path / "logs_2.sqlite-shm").exists()


@pytest.mark.parametrize(
    ("log_names", "reroutes", "expected"),
    [
        ([], [], []),
        (["Observed-A", "Observed-A"], [], ["Observed-A"]),
        (["Observed-B"], ["Observed-B"], ["Observed-B"]),
        (["Observed-B"], ["Observed-A"], ["Observed-A", "Observed-B"]),
        (["Observed-A", "Observed-B"], [], ["Observed-A", "Observed-B"]),
        ([], ["Observed-B", "Observed-A"], ["Observed-A", "Observed-B"]),
    ],
)
def test_background_and_footer_use_the_same_turn_reports(
    tmp_path, monkeypatch, log_names, reroutes, expected
):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setenv("AMO_HOME", str(tmp_path / "amo"))
    monkeypatch.delenv("AMO_ENCODER_DIR", raising=False)
    store = Store()
    start = datetime.now(UTC).replace(microsecond=0) - timedelta(seconds=5)
    end = start + timedelta(seconds=1)
    epoch = (start - timedelta(seconds=1)).isoformat()
    with store.db(True) as db:
        configure(db, {"monitor_enabled": True, "inference_enabled": False})
        db.execute(
            "UPDATE settings SET value=? WHERE name='monitor_since'", (dump(epoch),)
        )
        policy = store.settings(db)

    def entry(outer, time=start, **payload):
        return (
            dump({"type": outer, "timestamp": time.isoformat(), "payload": payload})
            + "\n"
        )

    def reroute(name, **extra):
        return entry(
            "event_msg", type="model_rerouted", turn_id=TURN, to_model=name, **extra
        )

    def usage(name, thread=THREAD, response="synthetic"):
        return entry(
            "token_usage_record",
            thread_id=thread,
            turn_id=TURN,
            response_id=response,
            model=name,
        )

    content = (
        entry("session_meta", id=THREAD, source="cli", thread_source="user")
        + entry("event_msg", type="task_started", turn_id=TURN)
        + entry("turn_context", turn_id=TURN, model="configured")
        + usage("wrong-thread", str(uuid4()))
        + usage("missing-response", response=None)
        + usage("requested")
        + reroute("foreign", threadId=str(uuid4()))
        + reroute("other-turn", turnId=str(uuid4()))
        + entry("response_item", type="model_rerouted", to_model="unframed")
        + "".join(reroute(target, thread_id=THREAD) for target in reroutes)
        + entry(
            "event_msg",
            end,
            type="task_complete",
            turn_id=TURN,
            last_agent_message="Fixture.",
        )
    ).encode()
    folder = tmp_path / "sessions/2026/01/01"
    folder.mkdir(parents=True)
    (folder / "rollout-main.jsonl").write_bytes(content)
    ts = int(start.timestamp())
    cases = [
        (SCOPE, MATCH, {"ts": ts - 1}),
        (SCOPE, MATCH, {"ts": ts + 1}),
        (SCOPE + ":tool.subagent", MATCH, {"ts": ts}),
        (SCOPE.replace(TURN, str(uuid4())), MATCH, {"ts": ts}),
    ]
    for name in log_names:
        if name == "Observed-A":
            cases.append((SCOPE, MATCH, {"ts": ts}))
        else:
            cases.append((SCOPE, DIFFERENT, {"ts": ts, "level": "WARN"}))
    populate(tmp_path / "logs_1.sqlite", cases)
    footer = read_turn(
        content,
        TURN,
        start,
        end,
        thread=THREAD,
        read_logged_models=lambda a, b: logged_models(tmp_path, THREAD, TURN, a, b),
    )
    tails = SessionTails(store, tmp_path / "sessions", epoch)
    assert tails.scan(policy, Event()) == (1, 0)
    with store.db() as db:
        rid, reported, raw, record = db.execute(
            "SELECT id,reported,raw,record FROM replies"
        ).fetchone()
        assert raw is None and THREAD not in record and TURN not in record
        assert "server reported model" not in record and "Fixture." not in record
        assert all(
            THREAD not in row[0] for row in db.execute("SELECT state FROM cursors")
        )
    assert reported == (expected[0] if len(expected) == 1 else None)
    # A dashboard read must be independent of the current logs.
    monkeypatch.setattr(
        "amo.monitor_capture.logged_models", lambda *_: pytest.fail("reread logs")
    )
    origin = "http://127.0.0.1:18765"
    with closing(TestClient(create_app(store, 18765), base_url=origin)) as client:
        client.headers["authorization"] = "Bearer " + store.pair(
            store.pairing(), origin
        )
        detail = client.get("/api/records/" + rid).json()
    assert detail["model_summary"] == model_summary(footer)
    assert detail["metadata"]["configured_model"] == "configured"
    assert detail["requested_models"] == ["requested"]
    assert footer["requested_models"] == ["requested"]
    assert detail["reported_model"] == reported
    assert detail["model_summary"]["source"] == (
        "reported" if expected else "requested"
    )
    if len(expected) > 1:
        assert detail["reported_models"] == expected
        assert detail["model_summary"]["multiple_reports"] is True
        assert detail["review"] == "quarantined"

    # After rotation, even a remaining reroute must not hide a conflicting
    # report stored for this exact turn. A later notice can add evidence.
    path = folder / "rollout-main.jsonl"
    monkeypatch.setattr("amo.reply_snapshot.logged_models", lambda *_: [])
    rotated = snapshot(THREAD, TURN, path)
    assert rotated["model_summary"] == detail["model_summary"]
    assert rotated["reported_model"] == reported
    if len(expected) > 1:
        assert rotated["reported_models"] == expected
        assert "prediction" not in rotated and "historical_match" not in rotated
    monkeypatch.setattr(
        "amo.reply_snapshot.logged_models",
        lambda *_: ["Observed-C", "Observed-C", "https://example.invalid", None],
    )
    merged = snapshot(THREAD, TURN, path)
    union = sorted({*expected, "Observed-C"})
    assert [m["name"] for m in merged["model_summary"]["models"]] == union
    assert merged["reported_model"] == (union[0] if len(union) == 1 else None)
    assert "prediction" not in merged and "historical_match" not in merged


def test_inactive_or_historical_monitor_does_not_query_sampling_logs(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.delenv("AMO_ENCODER_DIR", raising=False)
    monkeypatch.setattr(
        "amo.monitor_capture.logged_models", lambda *_: pytest.fail("log lookup")
    )
    store = Store(tmp_path / "amo")
    folder = tmp_path / "sessions/2026/01/01"
    folder.mkdir(parents=True)
    stamp = datetime.now(UTC) - timedelta(hours=1)
    rows = [
        ("session_meta", {"source": "cli", "id": THREAD}),
        ("event_msg", {"type": "task_started", "turn_id": TURN}),
        (
            "event_msg",
            {
                "type": "task_complete",
                "turn_id": TURN,
                "last_agent_message": "Fixture.",
            },
        ),
    ]
    (folder / "rollout-main.jsonl").write_text(
        "".join(
            dump({"type": t, "timestamp": stamp.isoformat(), "payload": p}) + "\n"
            for t, p in rows
        ),
        encoding="utf8",
    )
    worker = BackgroundMonitor(store)
    worker.tick()
    assert worker.tails is None
    with store.db(True) as db:
        configure(db, {"monitor_enabled": True})
        epoch = (stamp - timedelta(seconds=1)).isoformat()
        db.execute(
            "UPDATE settings SET value=? WHERE name='monitor_since'", (dump(epoch),)
        )
        policy = store.settings(db)
    assert SessionTails(store, folder.parents[2], epoch).scan(policy, Event()) == (1, 0)
