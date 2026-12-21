"""Allowlisted, turn-bound context for captions. No Codex files are opened here."""

import json
import re
from datetime import datetime
from uuid import UUID

from .codex_history import timestamp
from .monitor_policy import pause_reason
from .receipt_cache import PREFIX as RECEIPT_PREFIX
from .receipt_cache import preview_step
from .reply_evidence import MODEL_IDENTIFIER
from .reply_link import reply_id
from .schema import safe_name


def _model(value):
    if isinstance(value, str) and re.fullmatch(MODEL_IDENTIFIER, value):
        return safe_name(value)
    return None


def _resume(payload, tid):
    a = payload.get("turn_attribution")
    return (
        isinstance(tid, str)
        and str(UUID(tid)) == tid
        and isinstance(a, dict)
        and a.get("turn_trigger") == "resume_interrupted_task"
        and a.get("turn_id") == tid
        and "parent_turn_id" in a
        and a["parent_turn_id"] is None
        and a.get("initiating_agent_path") is None
        and a.get("root_turn_id") == tid
        and payload.get("root_turn_id", tid) == tid
    )


class DesktopResumes:
    """Track explicit interruptions while the existing background reader advances."""

    def __init__(self, replay=None):
        self.pending = None
        self.aliases = {}
        self.replay = replay

    def observe(self, tail, obj):
        outer = obj.get("type")
        p = obj.get("payload")
        if outer not in ("event_msg", "turn_context") or not isinstance(p, dict):
            return
        active = tail.turn and tail.turn["message_id"]
        tid = p.get("turn_id")
        kind = p.get("type") if outer == "event_msg" else outer
        if (
            kind == "turn_context"
            and tid == active
            and active
            and (p.get("thread_id", tail.owner) == tail.owner)
        ):
            return
        if kind not in (
            "turn_context",
            "user_message",
            "turn_aborted",
            "turn_failed",
            "task_complete",
            "task_started",
        ):
            return
        pending, aliases, replay = self.pending, self.aliases, self.replay
        self.pending, self.aliases, self.replay = None, {}, None
        if p.get("thread_id", tail.owner) != tail.owner:
            return
        if kind == "turn_aborted" and p.get("reason") == "interrupted":
            if (
                not active
                or tid != active
                or not tail.started
                or not tail.preview_owned
            ):
                return
            when = timestamp(obj["timestamp"])
            if tail.lower <= tail.started <= when <= tail.upper:
                rid = reply_id(tail.store, tail.owner, tid)
                self.pending = (when, {**aliases, rid: tail.started.isoformat()})
        elif kind == "task_started" and (pending or replay) and _resume(p, tid):
            when = timestamp(obj["timestamp"])
            rid = reply_id(tail.store, tail.owner, tid)
            if pending:
                previous, links = pending
                if previous <= when <= tail.upper and rid not in links:
                    self.aliases = links
            elif replay["id"] == rid and timestamp(replay["started_at"]) == when:
                # On service restart the validated cursor replays the current
                # attempt only. Restore links solely for that exact start.
                self.aliases = replay["aliases"]


def checkpoint(tail):
    """Only store model identifiers, times, flags and salted reply keys."""
    from .codex_test import PREFIX

    if (
        not tail.turn
        or not tail.started
        or not tail.preview_owned
        or not tail.lower <= tail.started <= tail.upper
        or tail.turn["prompt"].lstrip().replace("\r\n", "\n").startswith(PREFIX)
    ):
        return None
    try:
        rid = reply_id(tail.store, tail.owner, tail.turn["message_id"])
    except (TypeError, ValueError, AttributeError):
        return None
    meta = tail.turn["metadata"]
    preview = {
        "id": rid,
        "branch": tail.branch,
        "started_at": tail.started.isoformat(),
        "configured_model": _model(meta.get("configured_model")),
        "aliases": tail.resumes.aliases,
    }
    for key in ("mixed_configuration", "assisted"):
        if meta.get(key) is True:
            preview[key] = True
    if tail.requests:
        preview["requested_models"] = sorted(tail.requests)
    if tail.rerouted_models:
        preview["reports"] = sorted(tail.rerouted_models)
        preview["reroute_count"] = meta["reroute_count"]
    if tail.receipts_enabled and tail.response_ids and tail.response_ids[-1]:
        preview["receipt"] = RECEIPT_PREFIX + tail.store.key(
            "receipt", tail.epoch, tail.response_ids[-1]
        )
    return preview


def read(index, thread, turn, since, now, *, desktop_preview=False):
    """Read only the requested live attempt. Never select a recent unrelated chat."""
    if (
        not index.db
        or not index.settings["monitor_enabled"]
        or pause_reason(index.settings)
    ):
        return None
    rid = reply_id(index, thread, turn)
    rows = index.db.execute(
        """SELECT json_extract(state,'$.preview'), json_extract(state,'$.updated')
           FROM cursors WHERE id GLOB 'bg:[0-9a-f]*' AND length(id)=35
           AND json_type(state,'$.preview')='object'
           AND NOT EXISTS (
               SELECT 1 FROM replies r WHERE r.id=json_extract(state,'$.preview.id')
               AND r.phase!='partial'
           )
           AND (json_extract(state,'$.preview.id')=? OR
                (? AND json_type(state,?)='text')) LIMIT 2""",
        (rid, desktop_preview, f'$.preview.aliases."{rid}"'),
    ).fetchall()
    if len(rows) != 1:
        return None
    data = json.loads(rows[0][0])
    target = data["id"]
    started = datetime.fromisoformat(data["started_at"])
    updated = datetime.fromisoformat(rows[0][1])
    if (
        not re.fullmatch("[a-f0-9]{32}", target)
        or not since <= started <= updated <= now
    ):
        return None
    if target != rid and not (
        desktop_preview and since <= timestamp(data["aliases"][rid]) <= started
    ):
        return None
    result = {
        "state": "active",
        "started_at": started.isoformat(),
        "elapsed_ms": int((now - started).total_seconds() * 1000),
        "configured_model": _model(data.get("configured_model")),
        "reported_model": None,
    }
    for flag in ("mixed_configuration", "assisted"):
        if data.get(flag) is True:
            result[flag] = True
    requested = [m for m in data.get("requested_models", ()) if _model(m)]
    if requested:
        result["requested_models"] = requested
    reports = [m for m in data.get("reports", ()) if _model(m)]
    if reports:
        result["reroute_count"] = data["reroute_count"]
        if len(reports) == 1:
            result["reported_model"] = reports[0]
        else:
            result["reported_models"] = reports
    if index.settings["receipts_enabled"]:
        result.update(preview_step(index, data.get("receipt"), started, now))
    return result, target, data["branch"]
