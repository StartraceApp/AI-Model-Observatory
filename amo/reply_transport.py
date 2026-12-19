"""Optional same-response receipts; no traffic interception, trace setup or storage of frames."""

import json
import re
import sqlite3
from collections import defaultdict
from contextlib import closing
from pathlib import Path
from time import monotonic

from .reply_evidence import _stamp
from .schema import safe_name

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}")
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
_SYSTEM_FP = re.compile(
    r"(?:fp_[A-Za-z0-9][A-Za-z0-9_.-]{0,95}|[a-fA-F0-9]{32}|[a-fA-F0-9]{64})"
)
_EVENTS = ("response.created", "response.completed", "response.output_item.done")
_SOURCES = {
    "codex_api::sse::responses": "SSE event: ",
    "tungstenite::protocol": "Received message ",
}


def system_fingerprint(value):
    """Supported backend identifiers only, never hashes computed from text."""
    if not isinstance(value, str) or not _SYSTEM_FP.fullmatch(value):
        return None
    if value.startswith("fp_") and (
        re.search(
            r"(?:sk-|gh[pousr]_|github_pat_|akia|eyj|bearer|secret|password|api[_-]?key|token)",
            value[3:],
            re.IGNORECASE,
        )
        or not safe_name(value[3:])
    ):
        return None
    return value


def _name(value):
    if (
        isinstance(value, str)
        and _MODEL.fullmatch(value)
        and not value.lower().startswith("sk-")
        and safe_name(value)
    ):
        return value
    return None


def _identifier(value):
    if (
        isinstance(value, str)
        and _ID.fullmatch(value)
        and value != "resp_"
        and not value.lower().startswith("sk-")
    ):
        return value
    return None


def _headers(mapping):
    if not isinstance(mapping, dict):
        return set()
    models = set()
    for key, value in mapping.items():
        if not isinstance(key, str) or key.lower() not in (
            "openai-model",
            "x-openai-model",
        ):
            continue
        for candidate in value if isinstance(value, list) else (value,):
            if model := _name(candidate):
                models.add(model)
                break
    return models


def _metadata(event):
    if not isinstance(event, dict) or event.get("type") not in _EVENTS:
        return None
    kind = event["type"]
    response = event.get("response", {})
    if not isinstance(response, dict):
        return None
    rid = _identifier(response.get("id", event.get("response_id")))
    if not rid or event.get("response_id", rid) != rid:
        return None

    item = None
    if kind == "response.output_item.done":
        item = event.get("item")
        if not isinstance(item, dict):
            return None
    elif kind == "response.completed":
        if response.get("status", "completed") != "completed":
            return None
        output = response.get("output")
        if output is not None and not isinstance(output, list):
            return None
        if output:
            # A tool call after an assistant message is not a terminal answer.
            item = output[-1]
            if not isinstance(item, dict):
                return None

    phase = None
    item_id = event.get("item_id")
    if item_id is not None and not _identifier(item_id):
        return None
    if item is not None:
        if (
            item.get("type") != "message"
            or item.get("role") != "assistant"
            or item.get("status", "completed") != "completed"
        ):
            return None
        phase = item.get("phase")
        if phase not in (None, "commentary", "final_answer"):
            return None
        item_id = item.get("id", item_id)
        if item_id is not None and not _identifier(item_id):
            return None
        if event.get("item_id", item_id) != item_id:
            return None

    # A negative marker at any level vetoes the terminal interpretation.
    markers = [x.get("end_turn") for x in (event, response, item or {})]
    if any(m is not None and not isinstance(m, bool) for m in markers):
        return None
    end_turn = False if False in markers else True if True in markers else None
    final = (
        item is not None
        and end_turn is not False
        and (phase == "final_answer" or (phase is None and end_turn is True))
    )
    headers = _headers(response.get("headers")) or _headers(event.get("headers"))
    model = _name(response.get("model"))
    result = {
        "id": rid,
        "type": kind,
        "model": model,
        "header": next(iter(headers)) if len(headers) == 1 else None,
        "final": final,
        "phase": phase,
        "end_turn": end_turn,
        "item_id": item_id,
    }
    if len(headers) > 1 or (model and headers and model not in headers):
        result["routing_conflict"] = True
    if kind in ("response.created", "response.completed") and (
        fingerprint := system_fingerprint(response.get("system_fingerprint"))
    ):
        result["system_fingerprint"] = fingerprint
    return result, headers


def transport_metadata(event):
    """Allowlisted fields from one decoded inbound event, without any content.

    A final item still needs response completion. A bare completion can retain
    metadata for an independent, exact-ID join, but is not final on its own.
    """
    parsed = _metadata(event)
    return parsed[0] if parsed else None


def _frame(target, text, *, include_fingerprint=False):
    """Accept only the native inbound trace event, never quoted tool or prompt text."""
    if (
        not isinstance(target, str)
        or target not in _SOURCES
        or not isinstance(text, str)
    ):
        return None
    prefix = _SOURCES[target]
    if not text.startswith(prefix):
        # A native tracing prefix consists of span identifiers and their fields.
        # Never find the marker in the body of another event.
        from .reply_evidence import _SPAN

        pos = 0
        for _ in range(24):
            part = _SPAN.match(text, pos)
            if not part or part.end() <= pos:
                break
            pos = part.end()
            if text.startswith(" " + prefix, pos):
                text = text[pos + 1 :]
                break
    if not text.startswith(prefix):
        return None
    try:
        event = json.loads(text[len(prefix) :])
    except (ValueError, RecursionError):
        return None
    parsed = _metadata(event)
    if not parsed:
        return None
    meta, headers = parsed
    if meta["end_turn"] is False:
        return None
    if meta["type"] != "response.created" and not (
        meta["type"] == "response.completed" and meta["final"]
    ):
        return None
    frame = (meta["id"], meta["final"], meta["model"], headers)
    return frame + (meta.get("system_fingerprint"),) if include_fingerprint else frame


def receipts(root, thread, ids, since, until):
    """Join on response IDs from this turn only. Traffic can be absent or truncated."""
    if not isinstance(ids, (set, frozenset, list, tuple)) or not ids:
        return {}
    ordered = isinstance(ids, (list, tuple))
    valid = {rid for rid in ids if _identifier(rid)}
    if not valid or not thread or not since or not until or since > until:
        return {}
    by_id = defaultdict(lambda: (set(), set(), set()))
    completed = set()
    deadline = monotonic() + 0.18
    try:
        for p in Path(root).glob("logs_*.sqlite"):
            if not re.fullmatch("logs_[0-9]+", p.stem) or p.is_symlink():
                continue
            wal = Path(str(p) + "-wal").exists()
            if wal and not Path(str(p) + "-shm").exists():
                continue
            uri = p.resolve().as_uri() + ("?mode=ro" if wal else "?mode=ro&immutable=1")
            with closing(sqlite3.connect(uri, uri=True, timeout=0.02)) as db:
                db.set_progress_handler(lambda: int(monotonic() >= deadline), 1000)
                rows = db.execute(
                    """
                    SELECT target,feedback_log_body FROM logs
                    WHERE (ts,ts_nanos)>=(?,?) AND (ts,ts_nanos)<=(?,?)
                      AND (thread_id=? OR thread_id IS NULL)
                      AND level='TRACE' AND target IN (?,?)
                      AND length(feedback_log_body) BETWEEN 28 AND 2000000
                      AND (instr(feedback_log_body,'response.created')>0
                        OR instr(feedback_log_body,'response.completed')>0)
                    ORDER BY ts DESC,ts_nanos DESC LIMIT 512
                    """,
                    (*_stamp(since), *_stamp(until), thread, *_SOURCES),
                )
                for target, text in rows:
                    if monotonic() >= deadline:
                        return {}
                    event = _frame(target, text, include_fingerprint=True)
                    if event is None or event[0] not in valid:
                        continue
                    rid, final, model, headers, fingerprint = event
                    if final:
                        completed.add(rid)
                    names, seen, fingerprints = by_id[rid]
                    if model:
                        names.add(model)
                    seen.update(headers)
                    if fingerprint:
                        fingerprints.add(fingerprint)
    except (OSError, sqlite3.Error, ValueError, TypeError, OverflowError):
        return {}
    if len(completed) != 1:
        return {"routing_conflict": True} if completed else {}
    rid = completed.pop()
    if ordered and rid != ids[-1]:
        # An absent, truncated or unfinished last request must not inherit a
        # receipt from a previous sampling step in the same turn.
        return {}
    names, headers, fingerprints = by_id[rid]
    result = {}
    if len(names) == 1:
        result["response_model"] = next(iter(names))
    if len(headers) == 1:
        result["response_header_model"] = next(iter(headers))
    if len(names | headers) > 1:
        result["routing_conflict"] = True
    elif len(fingerprints) == 1:
        result["system_fingerprint"] = fingerprints.pop()
    elif len(fingerprints) > 1:
        result["fingerprint_conflict"] = True
    return result
