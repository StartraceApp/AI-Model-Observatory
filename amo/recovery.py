"""Windows only. Observe one AMO process and honour the operator's stop command."""

import ctypes
import json
import os
import socket
import sqlite3
import subprocess
import sys
import time
from contextlib import closing, contextmanager
from datetime import datetime

import psutil

from . import cli
from .storage import Store, dump, home, now

DELAYS = (2, 10, 30)
STABLE_SECONDS = 300
REGISTRY = "recovery.json"


@contextmanager
def lifecycle(root, *, timeout=35):
    """Serialize start, stop and recovery. Windows releases the lock on exit."""
    import msvcrt

    with (root / "lifecycle.lock").open("a+b") as lock:
        lock.seek(0)
        deadline = time.monotonic() + timeout
        while True:
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except PermissionError:
                if time.monotonic() >= deadline:
                    raise SystemExit("服务正在启动或停止，请稍后再试")
                time.sleep(0.1)
        yield


def _identity(proc):
    return [proc.pid, proc.create_time()]


def registered(root):
    try:
        record = json.loads((root / REGISTRY).read_bytes())
        watcher = psutil.Process(record["watcher"][0])
        if record["port"] == cli.PORT and _identity(watcher) == record["watcher"]:
            return record
    except (OSError, ValueError, KeyError, IndexError, TypeError, psutil.Error):
        pass
    return None


def _save(root, record):
    temp = root / "recovery.tmp"
    temp.write_text(dump(record), encoding="utf8")
    temp.replace(root / REGISTRY)


def attach(root, worker):
    """Also upgrade a live, unsupervised installation without stopping it."""
    old = registered(root)
    if old and old.get("worker") == _identity(worker):
        return
    generation = str(time.time_ns())
    process = cli._spawn(root, "amo.recovery", generation)
    _save(
        root,
        {
            "generation": generation,
            "port": cli.PORT,
            "watcher": _identity(psutil.Process(process.pid)),
            "worker": _identity(worker),
        },
    )


def disarm(root):
    # Invalidate pending retries even if the worker has already exited. A
    # restart or update gets a new generation the old watcher cannot claim.
    path = root / REGISTRY
    # An explicit stop must also cancel recovery after BOTH processes died.
    try:
        record = json.loads(path.read_bytes())
    except (FileNotFoundError, ValueError):
        return
    if isinstance(record, dict) and record.get("port") == cli.PORT:
        path.unlink(missing_ok=True)


def _orphan(root):
    """Require the two independent registrations and a stable heartbeat to agree."""
    info = json.loads((root / "process.json").read_bytes())
    record = json.loads((root / REGISTRY).read_bytes())
    status = json.loads((root / "monitor-status.json").read_bytes())
    last = datetime.fromisoformat(status["last_scan_at"])
    if (
        not last.tzinfo
        or status.get("state") != "running"
        or time.time() - last.timestamp() <= 60
        or not record.get("generation")
        or record.get("prompt_recovery_at")
        or record.get("retrying")
        or record["port"] != cli.PORT
        or info["port"] != cli.PORT
        or record["worker"] != [info["pid"], info["created"]]
        or record["watcher"][0] == info["pid"]
        or not psutil.boot_time()
        <= info["created"]
        <= last.timestamp() - STABLE_SECONDS
    ):
        return None
    for pid, stamp in (record["worker"], record["watcher"]):
        # Even an unrelated process that reused the PID is a reason to abstain.
        if (
            type(pid) is not int
            or pid <= 0
            or not 0 < stamp <= time.time()
            or psutil.pid_exists(pid)
        ):
            return None
    return record


def recover_on_activity(root):
    """One Windows shell hand-off after an unclean loss of both processes."""
    if (
        os.name != "nt"
        or cli.PORT != 18765
        or os.environ.get("AMO_HOME")
        or root != home()
    ):
        return False
    try:
        with lifecycle(root, timeout=0):
            record = _orphan(root)
            if not record or not _allowed(root):
                return False
            from . import setup_options

            if not setup_options._supported():
                return False
            # Never send a health request to some other listener, or replace it.
            with socket.socket() as guard:
                guard.bind(("127.0.0.1", cli.PORT))
            # Mark the generation before a potentially ambiguous shell timeout.
            # A verified new worker will receive a fresh registration.
            _save(root, {**record, "prompt_recovery_at": now()})
            setup_options._shell("Start", "Startup")
            return True
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        IndexError,
        AttributeError,
        OverflowError,
        sqlite3.Error,
        psutil.Error,
        subprocess.SubprocessError,
        SystemExit,
    ):
        return False


def _allowed(root):
    from .github_update import Updates
    from .monitor_policy import pause_reason

    # SM_SHUTTINGDOWN covers the current session's logoff as well as shutdown.
    if ctypes.windll.user32.GetSystemMetrics(0x2000) or (root / "stop").exists():
        return False
    if Updates(root).status()["state"] == "installing":
        return False
    uri = (root / "amo.sqlite3").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        settings = Store.settings(db)
    return (
        settings["recovery_enabled"] is True
        and settings["monitor_enabled"] is True
        and not pause_reason(settings)
    )


def _log(message):
    print(now(), "AMO recovery:", message, flush=True)


def supervise(root, generation):
    # The launcher publishes the registration before releasing this lock.
    with lifecycle(root):
        record = registered(root)
        if not record or record.get("generation") != generation:
            return
        worker = cli.managed()
        if worker and _identity(worker) != record["worker"]:
            return

    attempts = 0
    while True:
        started = time.monotonic()
        if worker:
            try:
                if worker.wait() == 0:
                    return
            except psutil.NoSuchProcess:
                pass
            if time.monotonic() - started >= STABLE_SECONDS:
                attempts = 0
        worker = None
        if attempts >= len(DELAYS):
            _log("retry limit reached")
            return
        # No lock during backoff. A stop, update or replacement invalidates
        # this generation even if it happens between the wait and the retry.
        time.sleep(DELAYS[attempts])
        with lifecycle(root):
            if registered(root) != record or cli.managed() or not _allowed(root):
                return
            if cli.running():
                return
            attempts += 1
            _log(f"worker exited, restarting (attempt {attempts})")
            record["retrying"] = True
            _save(root, record)
            try:
                worker = cli._launch(root)
            except (OSError, SystemExit):
                _log("launch failed")
                continue
            record["worker"] = _identity(worker)
            record["retrying"] = False
            _save(root, record)
            _log("service ready")


if __name__ == "__main__" and os.name == "nt" and len(sys.argv) == 2:
    supervise(home(), sys.argv[1])
