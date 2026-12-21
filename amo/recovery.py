"""Windows only. Observe one AMO process and honour the operator's stop command."""

import ctypes
import json
import os
import sqlite3
import sys
import time
from contextlib import closing, contextmanager

import psutil

from . import cli
from .storage import Store, dump, home, now

DELAYS = (2, 10, 30)
STABLE_SECONDS = 300
REGISTRY = "recovery.json"


@contextmanager
def lifecycle(root):
    """Serialize start, stop and recovery. Windows releases the lock on exit."""
    import msvcrt

    with (root / "lifecycle.lock").open("a+b") as lock:
        lock.seek(0)
        deadline = time.monotonic() + 35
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
    if registered(root):
        (root / REGISTRY).unlink(missing_ok=True)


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
            try:
                worker = cli._launch(root)
            except (OSError, SystemExit):
                _log("launch failed")
                continue
            record["worker"] = _identity(worker)
            _save(root, record)
            _log("service ready")


if __name__ == "__main__" and os.name == "nt" and len(sys.argv) == 2:
    supervise(home(), sys.argv[1])
