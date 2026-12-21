"""Local join between a short-lived, content-free receipt and a Codex usage record."""

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .monitor_policy import pause_reason
from .reply_transport import _identifier, _name, system_fingerprint
from .storage import Store, dump, home, local_key

PREFIX = "bg:receipt-v1:"
TTL = timedelta(minutes=15)


def enabled(db):
    flags = Store.settings(db)
    if (
        not flags["monitor_enabled"]
        or not flags["receipts_enabled"]
        or pause_reason(flags)
    ):
        return None
    row = db.execute("SELECT value FROM settings WHERE name='monitor_since'").fetchone()
    return json.loads(row[0]) if row else None


def save_event(data, *, root=None, now=None):
    """Only a hash of the response ID and allowlisted scalars reach SQLite."""
    stamp = now or datetime.now(UTC)
    path = (Path(root) if root else home()) / "amo.sqlite3"
    if not _identifier(data.get("id")) or not path.is_file():
        return False
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True, timeout=0.25)
    try:
        with db:
            db.execute("BEGIN IMMEDIATE")
            epoch = enabled(db)
            if not epoch or datetime.fromisoformat(epoch) > stamp:
                return False
            salt = json.loads(
                db.execute("SELECT value FROM settings WHERE name='salt'").fetchone()[0]
            )
            key = PREFIX + local_key(salt.encode(), "receipt", epoch, data["id"])
            state = {
                "updated": stamp.isoformat(),
                "model": _name(data.get("model")),
                "header": _name(data.get("header")),
                "final": data.get("final") is True,
                "terminal": data.get("terminal") is True,
                "conflict": data.get("routing_conflict") is True,
            }
            if state["terminal"] and not state["conflict"]:
                if data.get("fingerprint_conflict") is True:
                    state["fingerprint_conflict"] = True
                elif fp := system_fingerprint(data.get("system_fingerprint")):
                    state["system_fingerprint"] = fp
            if not any(
                state.get(k)
                for k in (
                    "model",
                    "header",
                    "conflict",
                    "system_fingerprint",
                    "fingerprint_conflict",
                )
            ):
                return False
            old = db.execute("SELECT state FROM cursors WHERE id=?", (key,)).fetchone()
            if old:
                previous = json.loads(old[0])
                if any(
                    previous.get(k) != state[k]
                    for k in ("model", "header", "terminal", "final")
                ):
                    state["conflict"] = True
                state["conflict"] |= previous.get("conflict") is True
                merge_fingerprints(state, previous)
                if state["conflict"]:
                    state.pop("system_fingerprint", None)
            db.execute(
                "INSERT OR REPLACE INTO cursors(id,state) VALUES (?,?)",
                (key, dump(state)),
            )
            prune(db, stamp)
            return True
    finally:
        db.close()


def prune(db, stamp):
    db.execute(
        "DELETE FROM cursors WHERE id GLOB 'bg:receipt-v1:*' AND json_extract(state,'$.updated')<?",
        ((stamp - TTL).isoformat(),),
    )


def observed(index, ids, since, until, *, final, witnessed=False):
    """Use only the last sampling ID in this turn. Never substitute a previous tool model."""
    if not ids or not _identifier(ids[-1]) or not since or not until or since > until:
        return {}
    db = index.db
    try:
        epoch = enabled(db)
        if not epoch or since < datetime.fromisoformat(epoch):
            return {}
        key = PREFIX + index.key("receipt", epoch, ids[-1])
        return _read_receipt(db, key, since, until, final=final, witnessed=witnessed)
    except (OSError, ValueError, KeyError, AttributeError, TypeError, sqlite3.Error):
        return {}


def _read_receipt(db, key, since, until, *, final, witnessed=False):
    row = db.execute("SELECT state FROM cursors WHERE id=?", (key,)).fetchone()
    if not row:
        return {}
    data = json.loads(row[0])
    at = datetime.fromisoformat(data["updated"])
    # The writes of the native usage record and the receipt run independently.
    if (
        at < since - timedelta(seconds=1)
        or at > until + timedelta(seconds=20)
        or datetime.now(UTC) - at > TTL
    ):
        return {}
    if data.get("conflict"):
        return {"routing_conflict": True}
    model = _name(data.get("model"))
    header = _name(data.get("header"))
    if not final:
        return {"step_model": header or model} if header or model else {}
    if not data.get("terminal") or not (data.get("final") or witnessed):
        return {}
    result = {
        k: v
        for k, v in (("response_model", model), ("response_header_model", header))
        if v
    }
    merge_fingerprints(result, data)
    return result


def preview_step(index, key, since, until):
    """Join the last observed request even when its receipt arrived after the scan."""
    if not isinstance(key, str) or not key.startswith(PREFIX):
        return {}
    try:
        epoch = enabled(index.db)
        if epoch and since >= datetime.fromisoformat(epoch):
            return _read_receipt(index.db, key, since, until, final=False)
    except (OSError, ValueError, KeyError, AttributeError, TypeError, sqlite3.Error):
        pass
    return {}


def merge_fingerprints(result, other):
    """Do not discard a verified model name if only the backend ID conflicts."""
    candidates = {
        fp
        for item in (result, other)
        if (fp := system_fingerprint(item.get("system_fingerprint")))
    }
    result.pop("system_fingerprint", None)
    if (
        len(candidates) > 1
        or result.get("fingerprint_conflict")
        or other.get("fingerprint_conflict")
    ):
        result["fingerprint_conflict"] = True
    elif candidates and not result.get("routing_conflict"):
        result["system_fingerprint"] = candidates.pop()


def combine(first, second):
    """Reconcile two sources for one generation without silently choosing a winner."""
    result = dict(first)
    for key in ("response_model", "response_header_model"):
        if value := second.get(key):
            if key in result and result[key].casefold() != value.casefold():
                result.pop(key)
                result["routing_conflict"] = True
            else:
                result[key] = value
    names = {
        result[k].casefold()
        for k in ("response_model", "response_header_model")
        if result.get(k)
    }
    if second.get("routing_conflict") or len(names) > 1:
        result["routing_conflict"] = True
    merge_fingerprints(result, second)
    return result
