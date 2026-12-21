"""Verify local hook approvals without starting Codex in the user's profile."""

import json
import os
import re
import sqlite3
import subprocess
import tempfile
import threading
import time
import tomllib
from contextlib import contextmanager, suppress
from pathlib import Path

import psutil

from . import codex_hook, observed, receipt_setup

_EVENTS = {"hook": "user_prompt_submit", "terminal": "stop"}
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_UNKNOWN = dict.fromkeys(_EVENTS, "unknown")


def _request(process, message):
    process.stdin.write(json.dumps(message).encode() + b"\n")
    process.stdin.flush()
    if "id" not in message:
        return
    for _ in range(32):
        line = process.stdout.readline(262145)
        if not line or len(line) > 262144:
            break
        reply = json.loads(line, object_pairs_hook=codex_hook._unique)
        if not isinstance(reply, dict):
            break
        if "method" in reply and "id" not in reply:
            continue
        if (
            type(reply.get("id")) is int
            and reply["id"] == message["id"]
            and "error" not in reply
            and isinstance(reply.get("result"), dict)
        ):
            return reply["result"]
        break
    raise ValueError("Unexpected Codex reply")


def _inventory(process, cwd):
    info = _request(
        process,
        {
            "id": 1,
            "method": "initialize",
            "params": {"clientInfo": {"name": "startrace_review", "version": "1.0.0"}},
        },
    )
    if not isinstance(info.get("userAgent"), str) or not info["userAgent"].strip():
        raise ValueError("Invalid Codex handshake")
    _request(process, {"method": "initialized", "params": {}})
    rows = _request(
        process, {"id": 2, "method": "hooks/list", "params": {"cwds": [str(cwd)]}}
    )["data"]
    if not isinstance(rows, list) or len(rows) != 1:
        raise ValueError("Ambiguous hook inventory")
    row = rows[0]
    if (
        Path(row["cwd"]) != cwd
        or row["errors"]
        or row["warnings"]
        or not isinstance(row["hooks"], list)
    ):
        raise ValueError("Incomplete hook inventory")
    return row["hooks"]


def _list(binary, work, env):
    cwd = work / "empty"
    cwd.mkdir()
    args = [str(binary)]
    for option in (
        "analytics.enabled=false",
        "feedback.enabled=false",
        "check_for_update_on_startup=false",
        'cli_auth_credentials_store="file"',
        "mcp_servers={}",
        'web_search="disabled"',
        'sandbox_mode="read-only"',
    ):
        args.extend(("-c", option))
    args.append("app-server")
    with psutil.Popen(
        args,
        cwd=cwd,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ) as process:

        def abort():
            children = []
            with suppress(psutil.Error):
                children = process.children(recursive=True)
            for p in [process, *reversed(children)]:
                with suppress(psutil.Error):
                    p.kill()

        timer = threading.Timer(12, abort)
        timer.start()
        try:
            inventory = _inventory(process, cwd)
            process.stdin.close()
            if process.wait(timeout=4):
                raise ValueError("Codex check failed")
            return inventory
        finally:
            timer.cancel()
            timer.join()
            if process.poll() is None:
                abort()


@contextmanager
def _workspace():
    directory = tempfile.TemporaryDirectory(prefix="startrace-review-")
    try:
        yield Path(directory.name).resolve()
    finally:
        # Windows sometimes retains a handle just after app-server exits.
        for delay in (0.08, 0.2, 0.4):
            try:
                directory.cleanup()
                break
            except PermissionError as exc:
                if getattr(exc, "winerror", None) not in (5, 32):
                    raise
                time.sleep(delay)
        else:
            directory.cleanup()


def _hashes(groups):
    pair = observed.locate()
    if not pair:
        return {}
    with _workspace() as work:
        env = receipt_setup._isolated(work)
        source = Path(env["CODEX_HOME"]) / "hooks.json"
        # Recreate only our own exact definitions, never user commands, credentials
        # or a trust record. The normalized command identity excludes its location.
        source.write_text(json.dumps({"hooks": groups}), encoding="utf8")
        hooks = _list(pair[1], work, env)
        result = {}
        for event, entries in groups.items():
            handler = entries[0]["hooks"][0]
            event_key = "stop" if event == "Stop" else "user_prompt_submit"
            key = f"{source}:{event_key}:0:0"
            matches = [h for h in hooks if h["key"] == key]
            if len(matches) != 1:
                continue
            h = matches[0]
            if (
                h["source"] == "user"
                and Path(h["sourcePath"]) == source
                and h["eventName"] == event[:1].lower() + event[1:]
                and h["handlerType"] == "command"
                and h["command"] == handler.get("commandWindows", handler["command"])
                and h["statusMessage"] == handler["statusMessage"]
                and h["timeoutSec"] == handler["timeout"]
                and h.get("matcher") is None
                and h.get("pluginId") is None
                and h.get("environmentId") is None
                and h.get("async", False) is False
                and h["isManaged"] is False
                and h["enabled"] is True
                and h["trustStatus"] == "untrusted"
                and _DIGEST.fullmatch(h["currentHash"])
            ):
                result[event] = h["currentHash"]
        return result


def _status(state, digest):
    if (
        not isinstance(state, dict)
        or not digest
        or not state.keys() <= {"enabled", "trusted_hash"}
    ):
        return "unknown"
    if state.get("enabled") is False:
        return "disabled"
    if state.get("enabled", True) is not True:
        return "unknown"
    if "trusted_hash" not in state:
        # The isolated CLI starts untrusted by construction. Absence of an
        # on-disk decision cannot establish the state of a running thread.
        return "unknown"
    saved = state["trusted_hash"]
    if not isinstance(saved, str) or not _DIGEST.fullmatch(saved):
        return "unknown"
    return "trusted" if digest == saved else "modified"


def _unmatched(states, event, digest):
    """Distinguish a moved exact definition from approvals for unrelated events."""
    events = set()
    for key, state in states.items():
        parts = key.rsplit(":", 3)
        if len(parts) != 4 or not isinstance(state, dict):
            continue
        saved = state.get("trusted_hash")
        if not isinstance(saved, str) or not _DIGEST.fullmatch(saved):
            continue
        events.add(parts[1])
        if parts[1] == event and saved == digest:
            # Never transfer approval across source paths or indices.
            return "other_location"
    return "other_events" if events and event not in events else "no_record"


def _review(root, *, explain=False):
    if not root.is_absolute() or root.is_symlink() or root.is_junction():
        return _UNKNOWN.copy()
    source, config = root / "hooks.json", root / "config.toml"
    before, raw = codex_hook._read(source), codex_hook._read(config)
    doc = json.loads(
        before.decode("utf-8") if before is not None else "{}",
        object_pairs_hook=codex_hook._unique,
        parse_constant=codex_hook._invalid_constant,
    )
    cfg = tomllib.loads(raw.decode("utf-8-sig")) if raw is not None else {}
    features = cfg.get("features", {})
    settings = cfg.get("hooks", {})
    states = settings.get("state", {})
    if not isinstance(states, dict) or not isinstance(doc.get("hooks", {}), dict):
        return _UNKNOWN.copy()
    result = _UNKNOWN.copy()
    enabled = features.get("hooks", features.get("codex_hooks", True))
    if type(enabled) is not bool:
        return result
    groups, pending = {}, {}
    for name, event_key in _EVENTS.items():
        python, event, expected = codex_hook.current_definition(stop=name == "terminal")
        entries = doc.get("hooks", {}).get(event, [])
        # An existing dual-shell installation can still be checked. Accept only
        # our exact two launch commands, fixed timeout and a plain AMO label.
        if name == "hook" and isinstance(entries, list):
            legacy = [
                group
                for group in entries
                if codex_hook._existing_windows_group(group, python)
                and re.fullmatch(
                    r"AMO[ ·\u4e00-\u9fff…]{0,48}", group["hooks"][0]["statusMessage"]
                )
            ]
            if len(legacy) == 1:
                expected = legacy[0]
        try:
            codex_hook._inspect(settings.get(event, []), None)
            positions = codex_hook._inspect(entries, expected)
        except codex_hook.Conflict:
            continue
        if not positions:
            result[name] = "missing"
            continue
        if not enabled:
            result[name] = "disabled"
            continue
        # Persisted state is scoped to the source, event and both original indices.
        key = f"{source}:{event_key}:{positions[0]}:0"
        ambiguous = [
            k for k in states if k.strip().casefold() == key.casefold() and k != key
        ]
        if ambiguous:
            continue
        groups[event] = [expected]
        pending[name] = (event, states.get(key, {}))
    reasons = {}
    if groups:
        digests = _hashes(groups)
        for name, (event, state) in pending.items():
            digest = digests.get(event)
            result[name] = _status(state, digest)
            if (
                explain
                and digest
                and result[name] == "unknown"
                and state in ({}, {"enabled": True})
            ):
                reasons[name] = _unmatched(states, _EVENTS[name], digest)
    if before != codex_hook._read(source) or raw != codex_hook._read(config):
        return _UNKNOWN.copy()
    if reasons:
        result["reasons"] = reasons
    return result


def _last_footer(store):
    """Check the last eligible final only. No transcript, content or model is returned."""
    from .monitor_capture import epoch_from
    from .monitor_policy import pause_reason

    with store.db() as db:
        settings = store.settings(db)
        if not settings["monitor_enabled"] or pause_reason(settings):
            return "paused"
        epoch = epoch_from(db)
        if not epoch:
            return "none"
        row = db.execute(
            """SELECT json_type(record,'$.footer_present'),
                      json_type(record,'$.caption_models')
                 FROM replies
                WHERE client='codex' AND source='live' AND phase='final'
                  AND observed_at >= ?
                  AND json_extract(record,'$.metadata.background_main') = 1
                ORDER BY observed_at DESC, id DESC LIMIT 1""",
            (epoch,),
        ).fetchone()
        if row:
            if row[0] == "true" or (row[0] is None and row[1] == "array"):
                return "seen"
            if row[0] == "false":
                return "missing"
        # v0.3.6 stored ranked captions only. A missing ranking says nothing
        # about links that showed just the model or a service receipt.
        return "none"


def review(store=None):
    """Return only statuses, never paths, commands, digests or CLI errors."""
    try:
        result = _review(
            Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex"),
            explain=store is not None,
        )
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        RecursionError,
        psutil.Error,
        subprocess.SubprocessError,
        codex_hook.Conflict,
    ):
        result = _UNKNOWN.copy()
    if store is not None:
        with suppress(OSError, ValueError, TypeError, sqlite3.Error):
            result["footer"] = _last_footer(store)
    return result
