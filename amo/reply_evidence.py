"""Read only server-model notices emitted inside a main Codex sampling request."""

import re
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic
from uuid import UUID

MODEL_IDENTIFIER = r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}"
_MESSAGE = re.compile(
    rf"(?P<model>{MODEL_IDENTIFIER}) (?:\(matches requested model\)|while requested model was (?P<requested>{MODEL_IDENTIFIER}))"
)
# Spans are emitted outermost first. Consuming the whole prefix keeps messages
# quoting an earlier trace, compact requests, and tool or subagent spans out.
_SPAN = re.compile(r'([\w.]+)(?:\{((?:[^"{}]|"(?:[^"\\]|\\.)*")*)\})?(?::|$)')
_FIELD = re.compile(r'(?:^| )([\w.-]+)=("(?:[^"\\]|\\.)*"|[^ "{}]+)(?= |$)')
_SCOPE = (
    "session_loop",
    "submission_dispatch",
    "codex.turn_input",
    "turn",
    "session_task.run",
    "run_turn",
    "run_sampling_request",
    "try_run_sampling_request",
)


def _model(body, level, thread, turn):
    scope, sep, message = body.rpartition(": server reported model ")
    match = _MESSAGE.fullmatch(message) if sep else None
    if not match or level != ("WARN" if match["requested"] else "INFO"):
        return None
    expected = (
        {"thread_id": thread},
        {"codex.op": "turn_input"},
        {"conversation.id": thread, "turn.id": turn},
        {"thread.id": thread, "turn.id": turn},
        {},
        {"conversation.id": thread, "turn.id": turn},
        {"turn_id": turn},
        {"turn_id": turn},
    )
    pos = 0
    for name, required in zip(_SCOPE, expected, strict=True):
        span = _SPAN.match(scope, pos)
        if not span or span[1] != name:
            return None
        values = {key: value.strip('"') for key, value in _FIELD.findall(span[2] or "")}
        if any(values.get(key) != value for key, value in required.items()):
            return None
        pos = span.end()
    return match["model"] if pos == len(scope) else None


def _stamp(value):
    delta = value - datetime(1970, 1, 1, tzinfo=UTC)
    return delta.days * 86400 + delta.seconds, delta.microseconds * 1000


def logged_models(root, thread, turn, since, until):
    """Return ordered, distinct model IDs reported during this turn's sampling."""
    if not since or not until or not since.tzinfo or not until.tzinfo or since > until:
        return []
    try:
        thread, turn = str(UUID(str(thread))), str(UUID(str(turn)))
        paths = [
            p
            for p in Path(root).glob("logs_*.sqlite")
            if re.fullmatch(r"logs_[0-9]+", p.stem)
        ]
    except (ValueError, OSError, TypeError):
        return []
    events = []
    deadline = monotonic() + 0.15
    for path in paths:
        if monotonic() >= deadline:
            break
        try:
            # Without shared memory, an active WAL cannot be safely read without
            # potentially creating sidecars. A checkpointed file needs neither.
            has_wal = Path(str(path) + "-wal").exists()
            if has_wal and not Path(str(path) + "-shm").exists():
                continue
            uri = path.resolve().as_uri() + (
                "?mode=ro" if has_wal else "?mode=ro&immutable=1"
            )
            with closing(sqlite3.connect(uri, uri=True, timeout=0.02)) as db:
                db.set_progress_handler(lambda: int(monotonic() >= deadline), 1000)
                rows = db.execute(
                    """SELECT ts,ts_nanos,id,level,feedback_log_body FROM logs
                       WHERE thread_id=? AND (ts,ts_nanos)>=(?,?) AND (ts,ts_nanos)<=(?,?)
                         AND target='codex_core::session' AND level IN ('INFO','WARN')
                         AND length(feedback_log_body) <= 16384
                         AND feedback_log_body GLOB '*: server reported model *'""",
                    (thread, *_stamp(since), *_stamp(until)),
                )
                for sec, ns, row_id, level, body in rows:
                    if isinstance(body, str) and (
                        model := _model(body, level, thread, turn)
                    ):
                        events.append((sec, ns, row_id, model))
        except (OSError, sqlite3.Error):
            continue
    return list(dict.fromkeys(model for *_, model in sorted(events)))
