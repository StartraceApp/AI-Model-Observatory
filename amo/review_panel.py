"""Render the already locked three-turn review rule without notifying or sending probes."""

import json
import sqlite3

from .monitor_alerts import _instant
from .multiturn import N, _history, diagnostics, review, signal
from .reply_similarity import _load_snapshot, _reference_path


def panel(index, rid, record):
    result = diagnostics(index, rid)
    if not result or result.get("turns") != N or not result.get("consensus"):
        return result
    # This is a comparison only. The classifier never receives any of the
    # request labels. Mixed claims and explicit routing conflicts take priority.
    meta = record.get("metadata") or {}
    requested = record.get("requested_models") or []
    if not isinstance(requested, list) or len(requested) > 1:
        return result
    claims = [
        meta.get("configured_model"),
        meta.get("requested_model_slug"),
        *requested,
    ]
    target = next((k for k in claims if isinstance(k, str) and k), None)
    if (
        not target
        or any(x and x != target for x in claims)
        or record.get("routing_conflict")
        or record.get("conflicts")
        or record.get("reported_models")
        or any(
            record.get(k) and record[k] != target
            for k in ("reported_model", "response_model", "response_header_model")
        )
    ):
        return result
    try:
        since = index.db.execute(
            "SELECT value FROM settings WHERE name='monitor_since'"
        ).fetchone()
        epoch = _instant(json.loads(since[0])) if since else None
        if not epoch:
            return result
        _, artifact = _load_snapshot(_reference_path(index))
        frames = [signal(artifact, ev) for ev, _ in _history(index.db, rid, epoch)]
        alternative = review(frames, target)
        if alternative and alternative == result["consensus"]:
            return {**result, "review_suggested": True}
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        IndexError,
        ArithmeticError,
        sqlite3.Error,
    ):
        pass
    return result
