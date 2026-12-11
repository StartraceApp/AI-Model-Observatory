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
