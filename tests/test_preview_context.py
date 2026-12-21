from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import pytest

from amo.background import configure
from amo.monitor_capture import SessionTails, epoch_from
from amo.monitor_policy import ReadOnlyIndex
from amo.preview_context import read
from amo.receipt_cache import save_event
from amo.reply_link import reply_id
from amo.storage import Store, dump


@pytest.fixture
def live(tmp_path, monkeypatch):
    root = tmp_path / "sessions"
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setattr("amo.monitor_capture.logged_models", lambda *_: [])
    monkeypatch.setattr("amo.monitor_capture.receipts", lambda *_: {})
    path = root / "2026/01/01/rollout-synthetic.jsonl"
    path.parent.mkdir(parents=True)
    store = Store(tmp_path / "data")
    thread, turn = str(uuid4()), str(uuid4())
    with store.db(True) as db:
        configure(db, {"monitor_enabled": True})
        epoch = epoch_from(db)
    tails = SessionTails(store, root, epoch)

    def append(kind, **payload):
        if kind in ("session_meta", "turn_context", "token_usage_record"):
            outer = kind
        else:
            outer = "event_msg"
            payload["type"] = kind
        obj = {
            "type": outer,
            "timestamp": datetime.now(UTC).isoformat(),
            "payload": payload,
        }
        with path.open("a", encoding="utf8") as f:
            f.write(dump(obj) + "\n")

    def scan(restart=False):
        nonlocal tails
        if restart:
            tails = SessionTails(store, root, epoch)
        with store.db() as db:
            settings = store.settings(db)
        assert tails.scan(settings, Event())[1] == 0

    def lookup(tid=turn, desktop=False, thread_id=thread):
        with ExitStack() as stack:
            index = ReadOnlyIndex(stack, store.root)
            return read(
                index,
                thread_id,
                tid,
                datetime.fromisoformat(epoch),
                datetime.now(UTC),
                desktop_preview=desktop,
            )

    append("session_meta", id=thread, source="vscode", originator="Codex Desktop")
    append("task_started", turn_id=turn)
    append("turn_context", turn_id=turn, model="configured")
    append("user_message", message="never save this prompt")
    return SimpleNamespace(
        store=store,
        thread=thread,
        turn=turn,
        path=path,
        append=append,
        scan=scan,
        lookup=lookup,
    )


def test_private_cursor_only_scores_matching_open_turn(live):
    a = live
    rid = reply_id(a.store, a.thread, a.turn)
    response_id = "resp_fixture"
    a.append(
        "token_usage_record",
        thread_id=a.thread,
        turn_id=a.turn,
        response_id=response_id,
        model="requested",
    )
    a.append("model_rerouted", turn_id=a.turn, to_model="served")
    assert save_event({"id": response_id, "model": "step"}, root=a.store.root)
    a.scan()
    with a.store.db() as db:
        (state,) = db.execute(
            "SELECT state FROM cursors WHERE json_type(state,'$.preview')='object'"
        ).fetchone()
        assert not any(
            value in state
            for value in (a.thread, a.turn, response_id, a.path.name, "never save")
        )
        assert not db.execute("SELECT 1 FROM replies").fetchone()
    result, matched, branch = a.lookup()
    assert matched == rid and not branch
    assert result["state"] == "active" and result["configured_model"] == "configured"
    assert result["step_model"] == "step" and result["requested_models"] == [
        "requested"
    ]
    assert result["reported_model"] == "served" and result["reroute_count"] == 1
    assert a.lookup(str(uuid4()), True) is None
    assert a.lookup(thread_id=str(uuid4())) is None
    with a.store.db(True) as db:
        configure(db, {"receipts_enabled": False})
    assert "step_model" not in a.lookup()[0]
    with a.store.db(True) as db:
        configure(db, {"receipts_enabled": True})
    assert "step_model" not in a.lookup()[0]
    a.append("token_usage_record", thread_id=a.thread, turn_id=a.turn)
    a.scan(restart=True)
    assert "step_model" not in a.lookup()[0]
    a.append(
        "task_complete", turn_id=a.turn, last_agent_message="Private output. " * 20
    )
    a.scan()
    assert a.lookup() is None
    with a.store.db() as db:
        assert not db.execute(
            "SELECT 1 FROM cursors WHERE state LIKE '%\"preview\"%'"
        ).fetchone()


def test_step_can_arrive_after_last_monitor_scan(live):
    a = live
    a.append(
        "token_usage_record",
        thread_id=a.thread,
        turn_id=a.turn,
        response_id="resp_late",
        model="request",
    )
    a.scan()
    assert "step_model" not in a.lookup()[0]
    assert save_event({"id": "resp_late", "model": "late"}, root=a.store.root)
    assert a.lookup()[0]["step_model"] == "late"
    assert save_event({"id": "resp_late", "model": "other"}, root=a.store.root)
    assert a.lookup()[0]["routing_conflict"]
    assert "step_model" not in a.lookup()[0]


def _resume(a, tid, **changes):
    attrs = {
        "turn_id": tid,
        "root_turn_id": tid,
        "parent_turn_id": None,
        "turn_trigger": "resume_interrupted_task",
        "initiating_agent_path": None,
    }
    a.append(
        "task_started", turn_id=tid, root_turn_id=tid, turn_attribution=attrs | changes
    )
    a.append("turn_context", turn_id=tid, model="next")


def test_only_explicit_desktop_resume_chain_is_followed(live):
    a = live
    new, last = str(uuid4()), str(uuid4())
    a.append("turn_aborted", turn_id=a.turn, reason="interrupted")
    a.scan()
    assert a.lookup(desktop=True) is None
    _resume(a, new)
    a.scan()
    assert a.lookup() is None
    info, rid, _ = a.lookup(desktop=True)
    assert rid == reply_id(a.store, a.thread, new)
    assert info["configured_model"] == "next"
    a.scan(restart=True)
    assert a.lookup(desktop=True)[1] == rid
    a.append("turn_aborted", turn_id=new, reason="interrupted")
    _resume(a, last)
    a.scan()
    for tid in (a.turn, new):
        assert a.lookup(tid, True)[1] == reply_id(a.store, a.thread, last)
    a.append("user_message", turn_id=last, message="another input")
    a.scan()
    assert a.lookup(desktop=True) is None
    assert a.lookup(new, True) is None
    assert a.lookup(last)


@pytest.mark.parametrize(
    "other", ["normal", "manual", "agent", "parent", "prompt", "thread", "partial"]
)
def test_never_adopt_an_unrelated_turn(live, other):
    a = live
    new = str(uuid4())
    a.append(
        "turn_aborted",
        turn_id=a.turn,
        reason="replaced" if other == "manual" else "interrupted",
    )
    if other == "prompt":
        a.append("user_message", message="another prompt")
    changes = {
        "normal": {"turn_trigger": "composer"},
        "agent": {"initiating_agent_path": "/root/other"},
        "parent": {"parent_turn_id": a.turn},
    }.get(other, {})
    _resume(a, new, **changes)
    if other == "thread":
        a.append("turn_context", turn_id=new, thread_id=str(uuid4()))
    if other == "partial":
        a.scan()
        assert a.lookup(desktop=True)
        with a.path.open("ab") as f:
            f.write(b'{"type":"event_msg","payload":{"type":"task_started"')
    a.scan()
    assert a.lookup(desktop=True) is None


def test_preview_cannot_outlive_monitor_epoch_or_read_codex(live, monkeypatch):
    a = live
    a.scan()
    with ExitStack() as stack:
        index = ReadOnlyIndex(stack, a.store.root)
        current = datetime.now(UTC)
        assert not read(
            index, a.thread, a.turn, current, current + timedelta(seconds=5)
        )
    with monkeypatch.context() as m:

        def forbidden(*args):
            pytest.fail("caption opened a file")

        m.setattr(type(a.path), "open", forbidden)
        assert a.lookup()
    with a.store.db(True) as db:
        configure(db, {"monitor_enabled": False})
        configure(db, {"monitor_enabled": True})
    assert a.lookup() is None
