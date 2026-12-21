"""Shared session eligibility and read-only identity for Codex monitoring."""

import json
import os
import secrets
import sqlite3
from contextlib import nullcontext
from datetime import datetime
from pathlib import Path
from uuid import UUID

from .storage import BRANCHES_SINCE, DEFAULTS, Store

MAX_LINE = 16 * 1024 * 1024


def desktop_reminders_on(settings):
    return settings["reminders_enabled"] and settings["desktop_reminders"]


def reply_reminders_on(settings):
    # Older readers and recorded captions may only carry the master switch.
    return settings.get("reminders_enabled", True) and settings.get(
        "reply_reminders", True
    )


def session_root():
    return Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")) / "sessions"


def _session_path(path):
    # Desktop may supply a verbatim Windows path while CODEX_HOME uses a drive letter.
    path = Path(path)
    if os.name == "nt" and path.drive.startswith("\\\\?\\"):
        value = str(path)
        if value[:8].upper() == "\\\\?\\UNC\\":
            path = Path("\\\\" + value[8:])
        elif len(path.drive) == 6 and path.drive.endswith(":"):
            path = Path(value[4:])
    return path.resolve(strict=True)


def session_file(path, root):
    """Open only the same normalized path that passed the session directory check."""
    resolved = _session_path(path)
    return resolved if resolved.is_relative_to(_session_path(root)) else None


def classification(meta):
    if (
        not isinstance(meta, dict)
        or not isinstance(meta.get("id"), str)
        or not meta["id"]
    ):
        return "unknown_source"
    if any(
        meta.get(k)
        for k in (
            "forked_from_id",
            "forked_from",
            "forked_from_thread_id",
            "forkedFromId",
        )
    ):
        return "fork"
    source = meta.get("source")
    if (
        isinstance(source, dict)
        and ("subagent" in source or "sub_agent" in source)
        or source in ("subagent", "sub_agent")
        or meta.get("thread_source") in ("subagent", "sub_agent")
        or any(
            meta.get(k)
            for k in (
                "parent_thread_id",
                "parent_session_id",
                "agent_nickname",
                "agent_role",
                "agent_path",
            )
        )
    ):
        return "subagent"
    if source not in ("cli", "vscode") or (
        "thread_source" in meta and meta["thread_source"] != "user"
    ):
        return "unknown_source"
    return "main"


def branch_setting(index, meta):
    """An explicit local opt-in for one user branch with separate parent history."""
    if (
        not isinstance(meta, dict)
        or meta.get("thread_source") != "user"
        or meta.get("history_mode") != "paginated"
        or classification(meta | {"forked_from_id": None}) != "main"
    ):
        return None
    thread, parent = meta["id"], meta.get("forked_from_id")
    base = meta.get("history_base")
    ordinal = meta.get("forked_from_ordinal_exclusive")
    created = meta.get("timestamp")
    if (
        not isinstance(parent, str)
        or parent == thread
        or meta.get("session_id") != thread
        or not isinstance(base, dict)
        or base.get("thread_id") != parent
        or type(ordinal) is not int
        or ordinal < 0
        or type(base.get("end_ordinal_exclusive")) is not int
        or base["end_ordinal_exclusive"] != ordinal
        or type(base.get("end_byte_offset")) is not int
        or base["end_byte_offset"] < 0
        or not isinstance(created, str)
    ):
        return None
    try:
        if (
            str(UUID(thread)) != thread
            or str(UUID(parent)) != parent
            or datetime.fromisoformat(created).tzinfo is None
        ):
            return None
    except ValueError:
        return None
    return "monitor_branch:" + index.key(
        "user-branch-v1", thread, parent, created, ordinal, base["end_byte_offset"]
    )


def _branch_allowed(db, name, created):
    # Existing per-conversation grants keep working independently of the
    # opt-in date. Never enroll an older branch just because it became active.
    rows = dict(
        db.execute(
            "SELECT name,value FROM settings WHERE name IN (?,?)",
            (name, BRANCHES_SINCE),
        )
    )
    if rows.get(name) == "true":
        return True
    if BRANCHES_SINCE not in rows:
        return False
    try:
        since = datetime.fromisoformat(json.loads(rows[BRANCHES_SINCE]))
        return since.tzinfo is not None and datetime.fromisoformat(created) >= since
    except (TypeError, ValueError):
        return False


def main_header(stream, index=None):
    line = stream.readline(MAX_LINE + 1)
    if len(line) > MAX_LINE or not line.endswith(b"\n"):
        return None
    header = json.loads(line)
    if not isinstance(header, dict) or header.get("type") != "session_meta":
        return None
    meta = header.get("payload")
    kind = classification(meta)
    if kind == "main":
        return header
    # Keep forks excluded from general imports, audits and unscoped callers.
    if kind == "fork" and index is not None and (name := branch_setting(index, meta)):
        connection = index.db() if isinstance(index, Store) else nullcontext(index.db)
        with connection as db:
            if _branch_allowed(db, name, meta["timestamp"]):
                return header
    return None


def pause_reason(policy):
    if not policy["capture_enabled"]:
        return "capture_paused"
    if not policy["codex_enabled"]:
        return "codex_paused"
    if policy["save_raw"] or policy["store_vectors"]:
        return "privacy_settings"
    if not policy["features_enabled"]:
        return "features_paused"
    return None


class ReadOnlyIndex:
    key = Store.key

    def __init__(self, stack, root):
        self.db = None
        self.settings = DEFAULTS.copy()
        self.salt = secrets.token_bytes(32)
        path = root / "amo.sqlite3"
        if path.exists():
            self.db = sqlite3.connect(
                path.resolve().as_uri() + "?mode=ro", uri=True, timeout=15
            )
            stack.callback(self.db.close)
            self.settings = Store.settings(self.db)
            self.salt = json.loads(
                self.db.execute(
                    "SELECT value FROM settings WHERE name='salt'"
                ).fetchone()[0]
            ).encode()
