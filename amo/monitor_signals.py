"""New Codex model observations. Treat repeated text matches as hypotheses only."""

import json
import math
import re
import sqlite3
from collections import OrderedDict
from datetime import UTC, datetime
from threading import Lock
from types import SimpleNamespace
from uuid import UUID

from .fingerprint_trend import TRIO, trend
from .monitor_alerts import _instant, _label
from .monitor_policy import pause_reason
from .reply_display import _GRAY_MARKER
from .reply_similarity import _reference_path, _snapshot_for_reply, match_stored
from .storage import dump

# Only compact evidence from the existing authenticated background records. No
# message text, prompt, tool arguments, transcript, or stored credentials.
_COLUMNS = """r.id,r.conversation_id,r.phase,r.review,r.observed_at,r.updated_at,r.reported,
    json_extract(r.record,'$.timing.started_at','$.training_message','$.family_id',
    '$.metadata.configured_model','$.metadata.requested_model_slug','$.requested_models',
    '$.reported_models','$.response_model','$.conflicts','$.metadata.reroute_count',
    '$.metadata.error_code','$.metadata.mixed_configuration','$.metadata.assisted',
    '$.metadata.background_main','$.metadata.rollout_audited','$.metadata.branched_history',
    '$.features.usable_tokens','$.features.style_evidence','$.routing_conflict',
    '$.response_header_model','$.metadata.model_slug','$.metadata.resolved_model_slug',
    '$.fingerprint_conflict','$.metadata.receipt_audited','$.system_fingerprint') AS fields"""
_FIELDS = (
    "started",
    "turn",
    "family",
    "configured",
    "request",
    "requests",
    "reports",
    "response",
    "conflicts",
    "reroute",
    "error",
    "mixed",
    "assisted",
    "main",
    "audited",
    "branched",
    "tokens",
    "style",
    "routing_conflict",
    "header",
    "slug",
    "resolved",
    "fingerprint_conflict",
    "receipt_audited",
    "backend_id",
)
_LIMIT = 64
_RUN = 3
_KIND = "suspected_fingerprint_mismatch"
_TREND = "fingerprint_trend"
_REPORTED_TREND = "reported_fingerprint_trend"
_REPORTED_CURSOR = "bg:reported-fingerprint-trend-v1"
BACKEND_CURSOR = "bg:backend-fingerprint-v1"
BACKEND_CHANGE = "backend_fingerprint_change"
_WINDOW = 12
_CURSOR = "bg:fingerprint-trend-v1"
_cache = OrderedDict()
_lock = Lock()


def _model(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"[a-zA-Z0-9][a-zA-Z0-9_.+-]{0,63}", value
    ):
        return None
    if re.match(r"(?:sk-|gh[pousr]_|github_pat_|AKIA|eyJ)", value, re.IGNORECASE):
        return None
    return _label(value)


def _request(value, items):
    if items is None or items == []:
        return _model(value)
    if not isinstance(items, list) or len(items) != 1 or (value and items[0] != value):
        return None
    return _model(items[0])


def explicit_mismatch(checks, requested, reported, configured):
    """Only compare unambiguous evidence, retaining the provenance of each side."""
    (
        requests,
        reports,
        conflicts,
        mixed,
        error,
        assisted,
        conflict,
        body,
        slug,
        header,
    ) = json.loads(checks)
    if reports or conflicts or mixed or assisted or error or conflict:
        return None
    request = _request(requested, requests)
    if not request and (requested or requests):
        return None
    target = request or _model(configured)
    if not target:
        return None
    basis = "requested" if request else "configured"
    report = _model(reported)
    if reported or slug or header:
        # A configuration-only comparison requires an independently captured
        # per-turn server signal, even if a row has a derived display label.
        if not report or any(v and v != report for v in (slug, header, body)):
            return None
        if not request and not (slug or header):
            return None
        if target.casefold() != report.casefold():
            return "reported_mismatch", {
                "requested": target,
                "reported": report,
                "basis": basis,
            }
    elif (response := _model(body)) and target.casefold() != response.casefold():
        return "response_mismatch", {
            "requested": target,
            "response_model": response,
            "basis": basis,
        }
    return None


def _rows(db, suffix, params):
    cursor = db.cursor()
    cursor.row_factory = sqlite3.Row
    for row in cursor.execute(
        f"""SELECT {_COLUMNS} FROM replies r
            WHERE r.client='codex' AND r.source='live' AND {suffix}""",
        params,
    ):
        item = dict(row)
        item.update(zip(_FIELDS, json.loads(item.pop("fields")), strict=True))
        yield item


def _valid_turn(row, since, until):
    start = _instant(row["started"])
    end = _instant(row["updated_at"])
    return (
        row["main"] == 1
        and (row["audited"] == 1 or row["receipt_audited"] == 1)
        and row["turn"]
        and row["phase"] == "final"
        and row["review"] != "quarantined"
        and start
        and end
        and since <= start <= end <= until
    )


def _models(row):
    return (
        (_model(row["reported"]), "reported"),
        (_request(row["request"], row["requests"]), "requested"),
        (_model(row["configured"]), "configured"),
    )


def _gray_sources(row):
    reported, requested, configured = _models(row)
    if not (row["routing_conflict"] or row["conflicts"] or row["reports"]):
        yield reported
        yield _model(row["response"]), "response_body"
    yield requested
    yield configured


def _lexical(tokens, style):
    if type(tokens) is not int or tokens < 32 or not isinstance(style, dict):
        return False
    values = style.get("values")
    key = style.get("id")
    return bool(
        isinstance(key, str)
        and re.fullmatch("[0-9a-f]{64}", key)
        and isinstance(values, list)
        and 2 <= len(values) <= 128
        and all(type(x) in (int, float) and math.isfinite(x) for x in values)
    )


def _reference(index, style):
    path = _reference_path(index)
    if path is None:
        return None
    # An old lexical identifier must never be mistaken for five-way text
    # evidence after the scorer silently falls back to structure alone.
    _, artifact = _snapshot_for_reply(path, {"style_evidence": style})
    if (
        not artifact
        or artifact.get("ensemble", {}).get("terms", {}).get("id") != style["id"]
        or len(artifact.get("labels", ())) != len(style["values"])
    ):
        return None
    return artifact


def _score(index, row, requested):
    """Cache only compact, keyed outcomes. Retire them following reference changes."""
    from .reply_compare import fingerprint_score

    style = row["style"]
    artifact = _reference(index, style)
    if not artifact:
        return None
    key = index.key(
        "monitor-verdict",
        row["id"],
        row["updated_at"],
        requested,
        style,
        artifact.get("artifact_sha256"),
    )
    with _lock:
        if key in _cache:
            return _cache[key]
    match = match_stored(index, row["id"])
    if not match or match.get("version") != artifact.get("source_version"):
        return None
    signal = fingerprint_score(match, requested)
    if signal and set(signal["shares"]) != set(artifact["labels"]):
        return None
    with _lock:
        _cache[key] = signal
        if len(_cache) > 256:
            _cache.popitem(last=False)
    return signal


def _observation(index, row, since, until):
    from .reply_compare import strong_signal

    if not _valid_turn(row, since, until) or not row["family"]:
        return None
    if any(
        row[k]
        for k in (
            "reports",
            "conflicts",
            "routing_conflict",
            "fingerprint_conflict",
            "reroute",
            "mixed",
            "error",
            "assisted",
            "branched",
        )
    ):
        return None
    if not _lexical(row["tokens"], row["style"]):
        return None
    _, (request, _), (configured, _) = _models(row)
    if not request and (row["requests"] or row["request"]):
        return None
    if request and configured and request != configured:
        return None
    expected = request or configured
    if not expected:
        return None
    # Never mix completed response evidence with the no-receipt path.
    # Partial or contradictory identifiers break either sequence.
    body = row["response"]
    basis = "requested" if request else "configured"
    if body:
        if (
            expected not in TRIO
            or _model(body) != expected
            or (row["configured"] and configured != expected)
        ):
            return None
        basis = "response_body"
    if any(
        row[key] and (not body or _model(row[key]) != expected)
        for key in ("reported", "header", "slug", "resolved")
    ):
        return None
    score = _score(index, row, expected)
    if score:
        return {
            "name": expected,
            "basis": basis,
            "score": score,
            "strong": strong_signal(score, expected)
            if not body and row["tokens"] >= 96
            else None,
            "style": row["style"],
            "row": row,
        }
    return None


def _prior(index, conversation, current_id, at, since, limit):
    # A terminal-only intake may first observe an overlapping turn at its end.
    # Sort on its start so that an unfinished predecessor breaks the sequence.
    started = "coalesce(julianday(json_extract(r.record,'$.timing.started_at')),julianday(r.observed_at))"
    records = _rows(
        index.db,
        f"""r.conversation_id=? AND r.id!=? AND r.observed_at>=? AND {started}<=julianday(?)
               ORDER BY {started} DESC,r.id DESC LIMIT ?""",
        (conversation, current_id, since.isoformat(), at.isoformat(), limit),
    )
    for row in records:
        prior = _observation(index, row, since, at)
        if not prior or _instant(row["updated_at"]) >= at:
            break
        yield prior
        at = _instant(row["started"])


def _run(current, previous):
    group = [current]
    first = current["strong"]
    if not first:
        return None
    candidate = _model(first.get("name"))
    version = _label(first.get("version"))
    if not candidate or not version or candidate == current["name"]:
        return None
    for item in previous:
        score = item["strong"]
        if (
            not score
            or item["name"] != current["name"]
            or item["basis"] != current["basis"]
            or score["name"] != candidate
            or score["version"] != version
            or item["style"]["id"] != current["style"]["id"]
        ):
            break
        group.append(item)
    if len(group) != _RUN:
        return None
    # Repeating a prompt or a reply is not independent support.
    if len({tuple(w["style"]["values"]) for w in group}) != _RUN:
        return None
    rows = [w["row"] for w in group if "row" in w]
    if any(len({r[k] for r in rows}) != len(rows) for k in ("family", "turn")):
        return None
    details = {
        "requested": current["name"],
        "candidate": candidate,
        "basis": current["basis"],
        "classifier_version": version,
        "support_n": _RUN,
        "reference_n": _RUN,
        "min_share": min(w["strong"]["share"] for w in group),
        "min_margin": min(w["strong"]["margin"] for w in group),
    }
    return details, [r["id"] for r in reversed(rows)]


def prime_reported_trend(db, start):
    prime_trend(db, start, _REPORTED_CURSOR)


def reported_trend_since(db):
    return trend_since(db, _REPORTED_CURSOR)


def prime_trend(db, start, cursor=_CURSOR):
    db.execute(
        "INSERT OR REPLACE INTO cursors(id,state) VALUES (?,?)",
        (cursor, dump({"since": start})),
    )


def trend_since(db, cursor=_CURSOR):
    row = db.execute(
        "SELECT json_extract(state,'$.since') FROM cursors WHERE id=?", (cursor,)
    ).fetchone()
    return _instant(row[0]) if row else None


def _warning(index, current, conversation, rid, at, since, activation, pending=()):
    """The live footer and final alert use the same contiguous preceding turns."""
    eligible = (
        activation is not None and at >= activation and current["score"] is not None
    )
    if not eligible and not current["strong"]:
        return None
    history = list(
        _prior(index, conversation, rid, at, since, _WINDOW if eligible else _RUN)
    )
    # The strict rule owns the entire streak, including the fourth and later
    # observations. Do not downgrade its duplicate suppression to a weak alert.
    if run := _run(current, history[:_RUN]):
        return _KIND, *run
    if not eligible or _run(current, history[: _RUN - 1]):
        return None
    result = trend([current, *history[: _WINDOW - 1]])
    if not result:
        return None
    details, refs = result
    if not _label(details["classifier_version"]) or not _model(details["candidate"]):
        return None
    # Suppress sustained drift beyond the width of a window, and also brief
    # dips followed by a second crossing on overlapping evidence.
    if _instant(history[0]["row"]["started"]) >= activation and trend(history):
        return None
    if (
        any(ref in pending for ref in refs)
        or index.db.execute(
            f"""SELECT 1 FROM monitor_alert_dependencies d
             JOIN monitor_alerts a ON a.id=d.alert_id
             WHERE a.epoch=? AND a.time>=? AND a.time<? AND a.kind IN (?,?,?)
             AND d.reply_id IN ({",".join("?" for _ in refs)}) LIMIT 1""",
            (
                since.isoformat(),
                activation.isoformat(),
                at.isoformat(),
                _KIND,
                _TREND,
                _REPORTED_TREND,
                *refs,
            ),
        ).fetchone()
    ):
        return None
    kind = _REPORTED_TREND if current["basis"] == "response_body" else _TREND
    return kind, details, refs


def _backend_changes(rows, since, until):
    """Compare terminal IDs within one uninterrupted conversation and request.

    No style score or probe is involved. A missing ID on an otherwise
    compatible turn is a gap. It establishes neither a switch nor a return.
    """
    from .reply_transport import system_fingerprint

    streams = {}
    for row in rows:
        thread = row["conversation_id"]
        model = _request(row["request"], row["requests"])
        if (
            not thread
            or not _valid_turn(row, since, until)
            or not model
            or any(
                row[k]
                for k in (
                    "conflicts",
                    "reports",
                    "routing_conflict",
                    "fingerprint_conflict",
                    "reroute",
                    "error",
                    "mixed",
                    "branched",
                )
            )
            or any(
                row[k] and row[k] != model
                for k in (
                    "configured",
                    "reported",
                    "header",
                    "response",
                    "slug",
                    "resolved",
                )
            )
        ):
            streams.pop(thread, None)
            continue
        previous, known = streams.get(thread, (None, set()))
        if previous and previous["model"] != model:
            streams.pop(thread, None)
            previous, known = None, set()
        value = system_fingerprint(row["backend_id"])
        if not value or not (row["response"] or row["header"]):
            continue
        if previous and (
            previous["turn"] == row["turn"]
            or previous["end"] >= _instant(row["started"])
        ):
            streams.pop(thread, None)
            continue
        if previous and previous["value"] != value:
            yield (
                BACKEND_CHANGE,
                row["turn"],
                row["updated_at"],
                "response_metadata",
                {
                    "model": model,
                    "returning": value in known,
                    "from_fingerprint": previous["value"],
                    "to_fingerprint": value,
                },
                [previous["id"], row["id"]],
            )
        known.add(value)
        streams[thread] = (
            {
                "model": model,
                "value": value,
                "end": _instant(row["updated_at"]),
                "turn": row["turn"],
                "id": row["id"],
            },
            known,
        )


def prepare_alerts(store, db, since, current, allowed, catalog):
    """Bound work to recent anchors. Read direct predecessors, even if ineligible."""
    index = SimpleNamespace(db=db, key=store.key, settings=store.settings(db))
    rows = _rows(
        db,
        """r.observed_at>=? AND r.observed_at<=? AND r.phase='final'
                AND json_type(r.record,'$.metadata.background_main')='true'
                AND (json_type(r.record,'$.metadata.rollout_audited')='true'
                     OR json_type(r.record,'$.metadata.receipt_audited')='true')
                ORDER BY r.observed_at DESC,r.id DESC LIMIT ?""",
        (since.isoformat(), current.isoformat(), _LIMIT),
    )
    pending = []
    seen = set()
    fingerprints = set()
    activation = trend_since(db) if _TREND in allowed else None
    reported_activation = (
        reported_trend_since(db) if _REPORTED_TREND in allowed else None
    )
    rows = list(rows)[::-1]
    if BACKEND_CHANGE in allowed and (active := trend_since(db, BACKEND_CURSOR)):
        pending.extend(_backend_changes(rows, max(since, active), current))
    for row in rows:
        if not _valid_turn(row, since, current):
            continue
        check_gray = "gray_model_observed" in allowed and row["audited"] == 1
        for model, basis in _gray_sources(row) if check_gray else ():
            if model in catalog and (
                not catalog[model] or row["started"] < catalog[model]
            ):
                continue
            if (
                model
                and model not in seen
                and (model in catalog or _GRAY_MARKER.search(model))
            ):
                seen.add(model)
                pending.append(
                    (
                        "gray_model_observed",
                        (since.isoformat(), model),
                        row["updated_at"],
                        "model_catalog",
                        {"model": model, "basis": basis},
                        [row["id"]],
                    )
                )
        if _KIND not in allowed:
            continue
        try:
            candidate = _observation(index, row, since, current)
            if not candidate:
                continue
            run = _warning(
                index,
                candidate,
                row["conversation_id"],
                row["id"],
                _instant(row["started"]),
                since,
                reported_activation
                if candidate["basis"] == "response_body"
                else activation,
                fingerprints,
            )
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            OverflowError,
        ):
            # A broken optional model must never suppress an explicit reroute.
            continue
        if run:
            kind, details, refs = run
            fingerprints.update(refs)
            pending.append(
                (
                    kind,
                    row["turn"],
                    row["updated_at"],
                    "reply_fingerprint",
                    details,
                    refs,
                )
            )
    return pending


def preview_warning(
    index,
    thread,
    current_id,
    requested,
    signal,
    features,
    *,
    started_at=None,
    score=None,
    basis="requested",
):
    """Read-only preview; the caller excludes current reports and ambiguous requests."""
    try:
        settings = index.settings
        if (
            not index.db
            or not settings["monitor_enabled"]
            or pause_reason(settings)
            or not all(
                settings[k]
                for k in ("receipts_enabled", "drift_enabled", "inference_enabled")
            )
            or not _model(requested)
            or not (signal or score)
            or not _lexical(
                features.get("usable_tokens"), features.get("style_evidence")
            )
        ):
            return None
        epoch = index.db.execute(
            "SELECT value FROM settings WHERE name='monitor_since'"
        ).fetchone()
        since = _instant(json.loads(epoch[0])) if epoch else None
        at = _instant(started_at) if started_at else datetime.now(UTC)
        if since is None or at is None or at < since:
            return None
        conversation = index.key("codex", "live", index.key(str(UUID(thread))))
        if score:
            artifact = _reference(index, features["style_evidence"])
            if (
                not artifact
                or score["version"] != artifact.get("source_version")
                or set(score["shares"]) != set(artifact["labels"])
            ):
                return None
        current = {
            "name": requested,
            "basis": basis,
            "score": score,
            "strong": signal if features["usable_tokens"] >= 96 else None,
            "style": features["style_evidence"],
        }
        run = _warning(
            index, current, conversation, current_id, at, since, trend_since(index.db)
        )
        return run[1] | {"kind": run[0]} if run else None
    except (
        OSError,
        sqlite3.Error,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        OverflowError,
    ):
        return None
