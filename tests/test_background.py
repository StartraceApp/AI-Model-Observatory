import json
import os
import socket
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from amo import monitor_notify
from amo.api import create_app
from amo.background import BackgroundMonitor, configure, status
from amo.codex_test import PREFIX
from amo.monitor_capture import epoch_from
from amo.storage import Store, dump


def test_headless_service_collects_and_resumes_across_processes(tmp_path):
    """No dashboard client, OS notification or model process participates."""
    import httpx

    store = Store(tmp_path / "state")
    root = tmp_path / "codex"
    folder = root / "sessions/2026/01/01"
    folder.mkdir(parents=True)
    path = folder / "rollout-user.jsonl"
    with store.db(True) as db:
        configure(db, {"monitor_enabled": True})
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = {
        **os.environ,
        "AMO_HOME": str(store.root),
        "CODEX_HOME": str(root),
        "AMO_PORT": str(port),
    }
    env.pop("AMO_ENCODER_DIR", None)
    code = (
        "from amo import background,monitor_notify; "
        "background.INTERVAL=0.25; "
        "monitor_notify.delivery_status=lambda root: dict(mode='dashboard',available=False,last_error=None); "
        "from amo.cli import serve; from amo.storage import Store; serve(Store())"
    )

    def wait_for(predicate):
        limit = time.monotonic() + 15
        while time.monotonic() < limit:
            if predicate():
                return
            time.sleep(0.1)
        pytest.fail("isolated service did not reach expected state")

    def health():
        try:
            return client.get("/api/health").is_success
        except httpx.HTTPError:
            return False

    with httpx.Client(
        base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=1
    ) as client:
        for cycle in range(2):
            proc = subprocess.Popen(
                [sys.executable, "-c", code],
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            try:
                wait_for(health)
                if cycle == 0:
                    t = datetime.now(UTC)
                    rows = turn(t, reroute=True)
                    path.write_bytes(head(t) + b"".join(rows[:-1]))

                    def checkpointed():
                        with store.db() as db:
                            return db.execute(
                                "SELECT 1 FROM cursors WHERE json_type(state,'$.resume')='integer'"
                            ).fetchone()

                    wait_for(checkpointed)
                else:
                    wait_for(lambda: len(status(store)["alerts"]) == 1)
                    assert status(store)["coverage"]["background_turns"] == 1
            finally:
                (store.root / "stop").touch()
                try:
                    proc.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
            if cycle == 0:
                with path.open("ab") as f:
                    f.write(rows[-1])


def line(outer, when, **payload):
    return (
        dump({"type": outer, "timestamp": when.isoformat(), "payload": payload}) + "\n"
    ).encode()


def head(t, **override):
    p = {
        "source": "cli",
        "thread_source": "user",
        "id": "primary",
        "cli_version": "1.2",
    } | override
    return line("session_meta", t, **p)


def turn(t, tid="main", prompt="Private user input", reroute=False):
    rows = [
        line("event_msg", t, type="task_started", turn_id=tid),
        line("turn_context", t, turn_id=tid, model="fixture", effort="high"),
        line("event_msg", t, type="user_message", message=prompt),
    ]
    if reroute:
        rows.append(
            line(
                "event_msg",
                t,
                type="model_rerouted",
                from_model="fixture",
                to_model="other",
            )
        )
    rows.append(
        line(
            "event_msg",
            t,
            type="task_complete",
            turn_id=tid,
            last_agent_message="Private model answer. " * 20,
        )
    )
    return rows


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.delenv("AMO_ENCODER_DIR", raising=False)
    store = Store(tmp_path / "amo")
    root = tmp_path / "sessions"
    folder = root / "2025/01/11"
    folder.mkdir(parents=True)
    sent = []
    monkeypatch.setattr(
        monitor_notify,
        "delivery_status",
        lambda _: {"available": True, "mode": "windows_toast", "last_error": None},
    )

    def deliver(alert, root):
        sent.append(alert["kind"])
        return {"delivered": True, "error": None}

    monkeypatch.setattr(monitor_notify, "notify", deliver)

    local_connect = socket.socket.connect

    def forbid(sock, address):
        if isinstance(address, tuple) and address[0] in ("127.0.0.1", "::1"):
            return local_connect(
                sock, address
            )  # Windows asyncio's local wake-up socket pair.
        pytest.fail("monitor attempted an outbound connection")

    monkeypatch.setattr(socket.socket, "connect", forbid)
    now = datetime.now(UTC) - timedelta(minutes=5)
    with store.db(True) as db:
        configure(db, {"monitor_enabled": True})
        db.execute(
            "UPDATE settings SET value=? WHERE name='monitor_since'",
            (dump((now - timedelta(days=1)).isoformat()),),
        )
    return store, root, folder / "rollout-main.jsonl", now, sent


def test_mute_between_lease_and_dispatch_preserves_capture(setup, monkeypatch):
    from amo import monitor_alerts

    store, root, path, moment, sent = setup
    path.write_bytes(head(moment) + b"".join(turn(moment, reroute=True)))
    lease = monitor_alerts.pending_notifications

    def mute_after_lease(*args, **kwargs):
        rows = lease(*args, **kwargs)
        if rows:
            with store.db(True) as db:
                configure(db, {"reminders_enabled": False})
        return rows

    monkeypatch.setattr(monitor_alerts, "pending_notifications", mute_after_lease)
    BackgroundMonitor(store, root).tick()
    result = status(store)
    assert result["running"] and result["coverage"]["turns"] == 1
    assert not sent and result["alerts"][0]["delivery_status"] == "muted"
    assert result["delivery"]["mode"] == "dashboard"


def test_passive_final_resume_delivery_and_duplicates(setup):
    store, root, path, moment, sent = setup
    old = moment - timedelta(days=3)
    rows = turn(moment, reroute=True)
    path.write_bytes(head(old) + b"".join(turn(old, "old") + rows[:-1]) + rows[-1][:14])
    first = BackgroundMonitor(store, root)
    first.tick()
    assert status(store)["coverage"]["turns"] == 0
    with path.open("ab") as f:
        f.write(rows[-1][14:])
    second = BackgroundMonitor(store, root)
    second.tick()
    result = status(store)
    assert result["running"] and result["coverage"] == {
        "threads": 1,
        "turns": 1,
        "background_turns": 1,
    }
    assert sent == ["reported_reroute"]
    assert result["alerts"][0]["evidence"]["to_model"] == "other"
    # Files may be archived before the next startup; the same turn stays a single fingerprint.
    archive = root.parent / "archived_sessions"
    archive.mkdir()
    path.rename(archive / path.name)
    BackgroundMonitor(store, root).tick()
    assert status(store)["coverage"]["turns"] == 1 and sent == ["reported_reroute"]
    with store.db() as db:
        row = db.execute("SELECT raw,record,review FROM replies").fetchone()
        assert (
            row["raw"] is None
            and "Private" not in row["record"]
            and row["review"] != "approved"
        )
        assert "background_main" in row["record"]
        assert all(
            "Private" not in r[0] for r in db.execute("SELECT state FROM cursors")
        )


@pytest.mark.parametrize("final_id", ["resp_answer", None])
@pytest.mark.parametrize("gray", [True, False])
def test_persist_backend_fingerprint_only_for_final_request(setup, final_id, gray):
    from amo.receipt_cache import save_event

    store, root, path, t, _ = setup
    with store.db(True) as db:
        configure(db, {"rollouts_enabled": gray})
    rows = turn(t)
    terminal = rows.pop()
    for rid in ("resp_older", final_id):
        rows.append(
            line(
                "token_usage_record",
                t,
                thread_id="primary",
                turn_id="main",
                model="fixture",
                response_id=rid,
            )
        )
        if rid:
            assert save_event(
                {
                    "id": rid,
                    "model": "fixture",
                    "system_fingerprint": "fp_" + rid,
                    "terminal": True,
                    "final": True,
                },
                root=store.root,
                now=t,
            )
    path.write_bytes(head(t) + b"".join(rows) + terminal)
    BackgroundMonitor(store, root).tick()
    with store.db() as db:
        record = json.loads(db.execute("SELECT record FROM replies").fetchone()[0])
    assert record.get("system_fingerprint") == ("fp_resp_answer" if final_id else None)
    assert "fp_resp_older" not in str(record)
    assert bool(record["metadata"].get("rollout_audited")) == gray
    assert record["metadata"]["receipt_audited"]


def test_receipts_disabled_does_not_read_logs_or_pause_gray_scanning(
    setup, monkeypatch
):
    store, root, path, t, _ = setup
    with store.db(True) as db:
        configure(db, {"receipts_enabled": False})
    monkeypatch.setattr(
        "amo.monitor_capture.logged_models", lambda *a: pytest.fail("read log")
    )
    monkeypatch.setattr(
        "amo.monitor_capture.receipts", lambda *a: pytest.fail("read receipt")
    )
    rows = turn(t)
    rows.insert(
        -1,
        line(
            "token_usage_record",
            t,
            thread_id="primary",
            turn_id="main",
            model="fixture",
            response_id="resp_no",
        ),
    )
    path.write_bytes(head(t) + b"".join(rows))
    BackgroundMonitor(store, root).tick()
    with store.db() as db:
        record = json.loads(db.execute("SELECT record FROM replies").fetchone()[0])
    assert record["metadata"]["rollout_audited"]
    assert "receipt_audited" not in record["metadata"]
    assert "response_model" not in record
    assert record["metadata"]["configured_model"] == "fixture"


def test_main_scope_pause_and_epoch(setup):
    store, root, path, t, sent = setup
    for i, meta in enumerate(
        [
            {"source": {"subagent": {}}},
            {"forked_from_id": "old"},
            {"thread_source": "agent_created_thread"},
            {"source": "unknown"},
        ]
    ):
        path.with_name(f"rollout-other-{i}.jsonl").write_bytes(
            head(t, **meta) + b"".join(turn(t))
        )
    path.write_bytes(head(t) + b"".join(turn(t, prompt=PREFIX + "question")))
    worker = BackgroundMonitor(store, root)
    worker.tick()
    assert status(store)["coverage"]["turns"] == 0
    with store.db(True) as db:
        configure(db, {"save_raw": True})
        paused_epoch = epoch_from(db)
    with path.open("ab") as f:
        f.write(b"".join(turn(t, "paused", reroute=True)))
    worker.tick()
    assert status(store)["reason"] == "privacy_settings"
    with store.db(True) as db:
        configure(db, {"save_raw": False})
        assert epoch_from(db) != paused_epoch
    worker.tick()
    assert status(store)["coverage"]["turns"] == 0 and sent == []


def test_old_file_size_change_with_stale_mtime_after_restart(setup):
    store, root, path, t, _ = setup
    old = t - timedelta(days=3)
    path.write_bytes(head(old))
    os.utime(path, (old.timestamp(), old.timestamp()))
    service = BackgroundMonitor(store, root)
    service.tick()
    with path.open("ab") as f:
        f.write(b"".join(turn(t)))
    os.utime(path, (old.timestamp(), old.timestamp()))
    BackgroundMonitor(store, root).tick()
    assert status(store)["coverage"]["turns"] == 1


def test_second_header_and_malformed_turn_do_not_leak(setup):
    store, root, path, t, _ = setup
    rows = turn(t)
    path.write_bytes(
        head(t)
        + rows[0]
        + b"bad json\n"
        + b"".join(rows[1:])
        + head(t, id="other-user")
        + b"".join(turn(t, "after-boundary"))
    )
    worker = BackgroundMonitor(store, root)
    worker.tick()
    with path.open("ab") as f:
        f.write(b"".join(turn(t, "later")))
    BackgroundMonitor(store, root).tick()
    assert status(store)["coverage"]["turns"] == 0


def test_same_path_rewrite_and_missing_model_tag(setup):
    store, root, path, t, sent = setup
    worker = BackgroundMonitor(store, root)
    old = t - timedelta(days=2)
    path.write_bytes(head(old) + b"".join(turn(t, "first")))
    worker.tick()
    # An in-place rewrite can retain inode and header and exceed the old size.
    path.write_bytes(head(old) + b"".join(turn(t, "second", prompt="zz" * 512)))
    BackgroundMonitor(store, root).tick()
    result = status(store)
    assert result["coverage"]["background_turns"] == 2 and sent == []
    with store.db() as db:
        for row in db.execute("SELECT record FROM replies"):
            sample = json.loads(row[0])
            assert sample["metadata"]["configured_model"] == "fixture"
            assert sample["reported_model"] is None


def test_worker_attestation_cannot_enter_through_public_event():
    from pydantic import ValidationError

    from amo.schema import Metadata

    with pytest.raises(ValidationError):
        Metadata(background_main=True)


def test_monitor_endpoint_permissions_and_wipe(setup, monkeypatch):
    store, root, path, t, _ = setup
    monkeypatch.setenv("CODEX_HOME", str(root.parent))
    path.write_bytes(head(t) + b"".join(turn(t, reroute=True)))
    worker = BackgroundMonitor(store, root)
    worker.tick()
    with TestClient(
        create_app(store, 18765), base_url="http://127.0.0.1:18765"
    ) as client:
        assert client.get("/api/codex-monitor").status_code == 401
        auth = (
            "Bearer "
            + client.post("/api/pair", json={"code": store.pairing()}).json()["token"]
        )
        client.headers["authorization"] = auth
        data = client.get("/api/codex-monitor").json()
        assert data["coverage"]["background_turns"] == 1
        with store.db() as db:
            rid = db.execute("SELECT id FROM replies").fetchone()[0]
        assert client.delete("/api/records/" + rid).is_success
        archived = root.parent / "archived_sessions"
        archived.mkdir()
        path.rename(archived / path.name)
        worker.tick()
        assert status(store)["coverage"]["turns"] == 0
        assert (
            client.get(
                "/api/codex-monitor",
                headers={"origin": "chrome-extension://" + "a" * 32},
            ).status_code
            == 403
        )
        assert client.delete("/api/data?confirm=CLEAR").is_success
        worker.tick()
        data = client.get("/api/codex-monitor").json()
        assert data["alerts"] == [] and data["coverage"]["turns"] == 0
        client.post("/api/settings", json={"monitor_enabled": False})
        assert client.get("/api/codex-monitor").json()["state"] == "disabled"


def test_branch_preference_preserves_old_cutoff_and_individual_grants(setup):
    from amo.monitor_policy import BRANCHES_SINCE, _branch_allowed

    store = setup[0]
    at = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    with store.db(True) as db:
        assert not store.settings(db)["monitor_new_branches"]
        db.execute("INSERT INTO settings VALUES (?,?)", (BRANCHES_SINCE, dump(at)))
        assert store.settings(db)["monitor_new_branches"]
        configure(db, {"monitor_new_branches": True})
        assert _branch_allowed(db, "new", at)
        db.execute("INSERT INTO settings VALUES ('granted','true')")
        configure(db, {"monitor_new_branches": False})
        assert not _branch_allowed(db, "new", at)
        assert _branch_allowed(db, "granted", at)
        configure(db, {"monitor_new_branches": True})
        assert not _branch_allowed(db, "new", at)
        assert _branch_allowed(db, "new", datetime.now(UTC).isoformat())


@pytest.mark.parametrize("automatic", [False, True], ids=["explicit", "automatic"])
def test_authorized_paginated_branch_collects_only_its_own_new_turns(setup, automatic):
    from uuid import uuid4

    from amo.monitor_policy import branch_setting
    from amo.reply_link import reply_id

    store, root, path, t, _ = setup
    parent, branch, sibling, current = (str(uuid4()) for _ in range(4))
    meta = {
        "source": "vscode",
        "thread_source": "user",
        "id": branch,
        "session_id": branch,
        "timestamp": t.isoformat(),
        "forked_from_id": parent,
        "history_mode": "paginated",
        "forked_from_ordinal_exclusive": 42,
        "history_base": {
            "thread_id": parent,
            "end_ordinal_exclusive": 42,
            "end_byte_offset": 1234,
        },
    }
    with store.db(True) as db:
        if automatic:
            db.execute(
                "INSERT INTO settings VALUES ('monitor_user_branches_since',?)",
                (dump(t.isoformat()),),
            )
        else:
            grant = branch_setting(store, meta)
            assert grant
            db.execute("INSERT INTO settings VALUES (?,?)", (grant, dump(True)))

    # A new turn on an older sibling must not opt that sibling in retroactively.
    # Keep the sibling's exact parent and boundary in the explicit-grant case.
    sibling_time = t - timedelta(seconds=1) if automatic else t
    for name, created, override in [
        ("sibling", sibling_time, {"id": sibling, "session_id": sibling}),
        ("agent", t, {"agent_role": "worker"}),
        ("unknown", t, {"source": "unknown"}),
        ("legacy", t, {"history_mode": "legacy"}),
    ]:
        path.with_name(f"rollout-{name}.jsonl").write_bytes(
            head(created, **(meta | override | {"timestamp": created.isoformat()}))
            + b"".join(turn(t + timedelta(seconds=1), str(uuid4())))
        )

    # Both inherited turns fall inside the monitoring epoch. The second
    # has a fresh context timestamp but no task_started in the branch.
    old = turn(t - timedelta(seconds=1), str(uuid4()))
    inherited = turn(t + timedelta(seconds=1), str(uuid4()))[1:]
    fresh = turn(t + timedelta(seconds=2), current)
    path.write_bytes(head(t, **meta) + b"".join(old + inherited + fresh[:-1]))
    BackgroundMonitor(store, root).tick()
    assert status(store)["coverage"]["turns"] == 0

    with path.open("ab") as stream:
        stream.write(fresh[-1])
    for _ in range(2):
        BackgroundMonitor(store, root).tick()
        assert status(store)["coverage"]["background_turns"] == 1
        with store.db() as db:
            assert [r[0] for r in db.execute("SELECT id FROM replies")] == [
                reply_id(store, branch, current)
            ]
            record = json.loads(db.execute("SELECT record FROM replies").fetchone()[0])
            assert "receipt_audited" not in record["metadata"]
