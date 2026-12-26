"""Windows recovery tests use fresh local profiles and no production service."""

import json
import os
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest

from amo import cli, github_update, recovery
from amo.background import configure
from amo.storage import Store, now


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    if os.name != "nt":
        pytest.skip("Windows service")
    codex = tmp_path / "codex"
    (codex / "sessions").mkdir(parents=True)
    (codex / "archived_sessions").mkdir()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    assert port != 18765
    monkeypatch.setenv("AMO_PORT", str(port))
    monkeypatch.setenv("AMO_HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_HOME", str(codex))
    monkeypatch.setattr(cli, "PORT", port)
    monkeypatch.setattr(cli, "URL", f"http://127.0.0.1:{port}")
    store = Store()
    assert store.root == tmp_path
    with store.db(True) as db:
        configure(db, {"monitor_enabled": True, "reminders_enabled": False})
    try:
        yield store
    finally:
        cli.stop()


def eventually(check, timeout=35):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if result := check():
            return result
        time.sleep(0.1)
    pytest.fail(f"timed out waiting for {check}")


def crash(store):
    info = json.loads((store.root / "process.json").read_bytes())
    worker = cli.managed()
    assert worker and worker.pid == info["pid"] and info["port"] == cli.PORT
    assert worker.cmdline()[-3:] == ["-m", "amo", "serve"]
    worker.kill()
    worker.wait(5)
    return worker.pid


def test_adopt_then_recover_once_and_respect_stop(isolated):
    store = isolated
    worker = cli._launch(store.root)
    assert not cli._watching(store.root)
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(cli.start, [store, store]))
    started = recovery.registered(store.root)
    assert started["worker"][0] == worker.pid
    guardian = psutil.Process(started["watcher"][0])
    prior = crash(store)

    def changed():
        state = recovery.registered(store.root)
        return state if state and state["worker"][0] != prior else None

    new = eventually(changed)
    assert cli.managed().pid == new["worker"][0]
    assert cli.running() and new["generation"] == started["generation"]
    with store.db() as db:
        assert store.settings(db)["monitor_enabled"]
        assert not store.settings(db)["reminders_enabled"]
    cli.stop()
    guardian.wait(10)
    assert not cli.managed() and not cli._watching(store.root)
    assert (store.root / "service.log").read_bytes().count(b"worker exited") == 1


def test_disabled_monitor_does_not_restart(isolated):
    # Use the actual argument vector and windowless interpreter from Startup.
    python = Path(sys.executable).with_name("pythonw.exe")
    subprocess.run(
        [python, "-m", "amo", "start"],
        cwd=cli.ROOT,
        timeout=40,
        check=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    guardian = psutil.Process(recovery.registered(isolated.root)["watcher"][0])
    assert cli.running()
    with isolated.db(True) as db:
        configure(db, {"monitor_enabled": False})
    crash(isolated)
    guardian.wait(15)
    assert not cli.managed() and not cli._watching(isolated.root)


def test_stop_during_backoff(isolated):
    cli.start(isolated)
    guardian = psutil.Process(recovery.registered(isolated.root)["watcher"][0])
    crash(isolated)
    cli.stop()
    guardian.wait(10)
    assert not cli.managed() and not cli._watching(isolated.root)
    assert b"worker exited" not in (isolated.root / "service.log").read_bytes()


def test_skip_shutdown_updates_and_capture_pause(isolated, monkeypatch):
    root = isolated.root
    user32 = SimpleNamespace(GetSystemMetrics=lambda flag: flag == 0x2000)
    monkeypatch.setattr(recovery.ctypes, "windll", SimpleNamespace(user32=user32))
    assert not recovery._allowed(root)
    user32.GetSystemMetrics = lambda flag: 0
    assert recovery._allowed(root)
    updates = github_update.Updates(root)
    updates._write({"state": "installing", "began": now()})
    assert not recovery._allowed(root)
    updates._write({"state": "installed"})
    assert recovery._allowed(root)
    with isolated.db(True) as db:
        configure(db, {"capture_enabled": False})
    assert not recovery._allowed(root)


def test_backoff_cap_and_generation(monkeypatch, tmp_path):
    from itertools import count

    pids = count(100)
    sleeps = []
    launches = []

    def launch(root):
        proc = SimpleNamespace(pid=next(pids), create_time=lambda: 1, wait=lambda: 1)
        launches.append(proc.pid)
        return proc

    record = {"generation": "current"}
    monkeypatch.setattr(recovery, "lifecycle", lambda root: nullcontext())
    monkeypatch.setattr(recovery, "registered", lambda root: record.copy())
    monkeypatch.setattr(recovery, "_allowed", lambda root: True)
    monkeypatch.setattr(recovery, "_save", lambda root, state: record.update(state))
    monkeypatch.setattr(recovery.time, "sleep", sleeps.append)
    monkeypatch.setattr(cli, "running", lambda: False)
    monkeypatch.setattr(cli, "managed", lambda: None)
    monkeypatch.setattr(cli, "_launch", launch)
    recovery.supervise(tmp_path, "previous")
    assert not launches and not sleeps
    recovery.supervise(tmp_path, "current")
    assert sleeps == [2, 10, 30] and launches == [100, 101, 102]


@pytest.fixture
def lost_pair(tmp_path, monkeypatch):
    from datetime import UTC, datetime

    from amo import setup_options

    if os.name != "nt":
        pytest.skip("Windows shell")
    monkeypatch.delenv("AMO_HOME", raising=False)
    monkeypatch.setattr(recovery, "home", lambda: tmp_path)
    monkeypatch.setattr(cli, "PORT", 18765)
    monkeypatch.setattr(psutil, "pid_exists", lambda pid: False)
    monkeypatch.setattr(psutil, "boot_time", lambda: time.time() - 3600)
    monkeypatch.setattr(recovery, "_allowed", lambda root: True)
    monkeypatch.setattr(setup_options, "_supported", lambda: True)
    shell = []
    monkeypatch.setattr(setup_options, "_shell", lambda *args: shell.append(args))
    monkeypatch.setattr(
        recovery.socket,
        "socket",
        lambda: nullcontext(SimpleNamespace(bind=lambda address: None)),
    )
    started = time.time() - 900
    registration = {
        "port": 18765,
        "worker": [111, started],
        "watcher": [222, started + 1],
        "generation": "old",
    }
    recovery._save(tmp_path, registration)
    (tmp_path / "process.json").write_text(
        json.dumps({"port": 18765, "pid": 111, "created": started})
    )
    last = datetime.fromtimestamp(time.time() - 100, UTC).isoformat()
    (tmp_path / "monitor-status.json").write_text(
        json.dumps({"state": "running", "last_scan_at": last})
    )
    return tmp_path, registration, shell


def test_concurrent_activity_asks_verified_login_shortcut_once(lost_pair):
    root, _, shell = lost_pair
    with ThreadPoolExecutor(max_workers=4) as pool:
        answers = list(pool.map(recovery.recover_on_activity, [root] * 8))
    assert sum(answers) == 1
    assert shell == [("Start", "Startup")]
    assert not recovery.recover_on_activity(root)


@pytest.mark.parametrize(
    "condition",
    [
        "stop",
        "clean",
        "worker",
        "watcher",
        "young",
        "unrelated",
        "paused",
        "lock",
        "port",
        "missing",
        "fresh",
        "retrying",
        "busy",
        "custom_home",
        "wrong_install",
        "corrupt",
    ],
)
def test_activity_does_not_override_explicit_or_ambiguous_states(
    lost_pair, monkeypatch, condition
):
    from amo import setup_options

    root, record, shell = lost_pair
    if condition == "stop":
        recovery.disarm(root)
    elif condition == "clean":
        (root / "process.json").unlink()
    elif condition in {"worker", "watcher"}:
        monkeypatch.setattr(
            psutil, "pid_exists", lambda pid: pid == record[condition][0]
        )
    elif condition == "young":
        (root / "monitor-status.json").write_text(
            json.dumps(
                {"state": "running", "last_scan_at": "2001-01-01T00:00:00+00:00"}
            )
        )
    elif condition == "unrelated":
        recovery._save(root, dict(record, worker=[113, record["worker"][1]]))
    elif condition == "paused":
        monkeypatch.setattr(recovery, "_allowed", lambda root: False)
    elif condition == "lock":
        with recovery.lifecycle(root):
            assert not recovery.recover_on_activity(root)
            assert not shell
            return
    elif condition == "port":
        monkeypatch.setattr(cli, "PORT", 19765)
    elif condition == "missing":
        (root / "monitor-status.json").unlink()
    elif condition == "fresh":
        (root / "monitor-status.json").write_text(
            json.dumps({"state": "running", "last_scan_at": now()})
        )
    elif condition == "retrying":
        recovery._save(root, dict(record, retrying=True))
    elif condition == "busy":

        def busy(address):
            raise OSError("in use")

        monkeypatch.setattr(
            recovery.socket, "socket", lambda: nullcontext(SimpleNamespace(bind=busy))
        )
    elif condition == "custom_home":
        monkeypatch.setenv("AMO_HOME", str(root))
    elif condition == "wrong_install":
        monkeypatch.setattr(setup_options, "_supported", lambda: False)
    else:
        (root / recovery.REGISTRY).write_text("[]")
    assert not recovery.recover_on_activity(root)
    assert not shell
