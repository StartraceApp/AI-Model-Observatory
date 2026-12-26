"""Read a single monitored Codex turn just before composing its chat footer."""

import argparse
import json
import mmap
import os
import re
import sqlite3
import sys
from contextlib import ExitStack, closing
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from uuid import UUID

from .codex import REROUTE_TYPES, reroute_models
from .monitor_policy import (
    MAX_LINE,
    ReadOnlyIndex,
    main_header,
    pause_reason,
    reply_reminders_on,
    session_file,
    session_root,
)
from .reply_compare import (
    behavior_summary,
    comparison_caption,
    prefer_prediction,
    preview,
    stale_monitor,
)
from .reply_display import model_caption, model_summary
from .reply_evidence import MODEL_IDENTIFIER, logged_models
from .reply_link import record_url, reply_id, reply_url
from .reply_transport import receipts
from .schema import safe_name
from .storage import home

EVENTS = re.compile(
    rb'"(?:turn_context|task_started|task_complete|turn_failed|turn_aborted|model_rerouted?|model/rerouted|token_usage_record|SubAgentActivity)"'
)
END_STATES = {
    "task_complete": "final",
    "turn_aborted": "cancelled",
    "turn_failed": "error",
}
_BOUNDARIES = re.compile(
    rb'"(?:task_started|turn_context|turn_aborted|turn_failed|task_complete|user_message|session_meta)"'
)
MODEL = re.compile(MODEL_IDENTIFIER)


def _valid_model(name):
    return isinstance(name, str) and MODEL.fullmatch(name) and safe_name(name)


def _merge_reports(result, reports):
    # The sampling log may rotate after capture. Neither source supersedes
    # a different verified name from another request in this same turn.
    names = set(result.get("reported_models", ()))
    if result.get("reported_model"):
        names.add(result["reported_model"])
    names.update(name for name in reports if _valid_model(name))
    result["reported_model"] = next(iter(names)) if len(names) == 1 else None
    if len(names) > 1:
        result["reported_models"] = sorted(names)


def rollout_path(root, thread):
    indexes = [p for p in root.parent.glob("state_*.sqlite") if p.stem[6:].isdigit()]
    if indexes:
        path = max(indexes, key=lambda p: int(p.stem[6:]))
        with closing(
            sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)
        ) as db:
            row = db.execute(
                "SELECT rollout_path FROM threads WHERE id=?", (thread,)
            ).fetchone()
            if row and row[0] and Path(row[0]).is_file():
                return Path(row[0])
    matches = list(root.glob(f"*/*/*/rollout-*-{thread}.jsonl"))
    return matches[0] if len(matches) == 1 else None


def _turn_start(view, turn):
    # Locate the exact start from the tail. A read-only mapping fixes the file size
    # for this read and avoids copying a large historical chat into Python.
    pos = len(view)
    while (marker := view.rfind(b'"task_started"', 0, pos)) >= 0:
        pos = view.rfind(b"\n", 0, marker) + 1
        end = view.find(b"\n", marker)
        if end == -1 or end - pos > MAX_LINE:
            continue
        event = json.loads(view[pos:end])
        data = event.get("payload")
        if (
            event.get("type") == "event_msg"
            and isinstance(data, dict)
            and data.get("type") == "task_started"
            and data.get("turn_id") == turn
        ):
            return datetime.fromisoformat(event["timestamp"]), end + 1
    return None


def _desktop_preview_turn(view, thread, turn, since, now):
    """Follow only an unbroken chain of explicit Desktop resumes, never a new prompt."""
    start = _turn_start(view, turn)
    if not start or not since <= start[0] <= now:
        return turn
    stamp, pos = start
    if view.find(b'"task_started"', pos) < 0:
        return turn
    current = turn
    seen = {turn}
    interrupted = False
    while (end := view.find(b"\n", pos)) >= 0:
        offset, pos = pos, end + 1
        if end - offset > MAX_LINE:
            return turn
        if not _BOUNDARIES.search(view, offset, end):
            continue
        event = json.loads(view[offset:end])
        outer = event.get("type")
        if outer == "session_meta":
            return turn
        data = event.get("payload")
        if outer not in ("event_msg", "turn_context") or not isinstance(data, dict):
            continue
        owner = data.get("turn_id")
        if outer == "turn_context":
            if (
                interrupted
                or owner != current
                or data.get("thread_id", thread) != thread
            ):
                return turn
            continue
        kind = data.get("type")
        if kind == "user_message" and (interrupted or current != turn):
            return turn
        if kind not in END_STATES and kind != "task_started":
            continue
        when = datetime.fromisoformat(event["timestamp"])
        if not stamp <= when <= now or data.get("thread_id", thread) != thread:
            return turn
        stamp = when
        if not interrupted:
            if (
                kind != "turn_aborted"
                or owner != current
                or data.get("reason") != "interrupted"
            ):
                return turn
            interrupted = True
            continue
        attribution = data.get("turn_attribution")
        if (
            kind != "task_started"
            or not isinstance(owner, str)
            or not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", owner)
            or owner in seen
            or not isinstance(attribution, dict)
            or attribution.get("turn_trigger") != "resume_interrupted_task"
            or attribution.get("turn_id") != owner
            or "parent_turn_id" not in attribution
            or attribution["parent_turn_id"] is not None
            or attribution.get("initiating_agent_path") is not None
            or attribution.get("root_turn_id") != owner
            or data.get("root_turn_id", owner) != owner
        ):
            return turn
        seen.add(owner)
        current, interrupted = owner, False
    return turn if interrupted or pos != len(view) else current


def read_turn(
    view,
    turn,
    since,
    now,
    *,
    thread=None,
    read_logged_models=None,
    read_receipts=None,
    read_current=None,
):
    start = _turn_start(view, turn)
    if not start:
        return None
    started, pos = start
    if started < since or started > now:
        return None
    result = {
        "state": "active",
        "started_at": started.isoformat(),
        "configured_model": None,
        "reported_model": None,
    }
    reports = []
    requests = set()
    context = None
    ids = []
    ended = now
    while (end := view.find(b"\n", pos)) >= 0:
        start, pos = pos, end + 1
        if end - start > MAX_LINE or not EVENTS.search(view, start, end):
            continue
        event = json.loads(view[start:end])
        data = event.get("payload")
        outer = event.get("type")
        if outer is None and event.get("method") == "model/rerouted" and thread:
            params = event.get("params")
            if (
                isinstance(params, dict)
                and params.get("threadId") == thread
                and params.get("turnId") == turn
            ) and (pair := reroute_models(params, thread, turn)):
                reports.append(pair[1])
            continue
        if not isinstance(data, dict):
            continue
        if outer == "token_usage_record":
            from .reply_transport import _identifier

            requested = data.get("model")
            rid = _identifier(data.get("response_id"))
            if (
                thread
                and data.get("thread_id") == thread
                and data.get("turn_id") == turn
            ):
                if not ids or rid != ids[-1]:
                    ids.append(rid)
                if rid and _valid_model(requested):
                    requests.add(requested)
            continue
        if outer not in ("turn_context", "event_msg"):
            continue
        kind = data.get("type") if outer == "event_msg" else outer
        owner = data.get("turn_id")
        if kind in ("task_started", "turn_context") and owner and owner != turn:
            return None
        if owner and owner != turn:
            continue
        if outer == "turn_context" and owner == turn:
            next_context = data.get("model"), data.get("effort")
            if context is not None and context != next_context:
                result["mixed_configuration"] = True
            context = next_context
            result["configured_model"] = data.get("model")
        elif kind == "item_completed" and isinstance(data.get("item"), dict):
            if data["item"].get("type") == "SubAgentActivity":
                result["assisted"] = True
        elif outer == "event_msg" and kind in REROUTE_TYPES:
            if models := reroute_models(data, thread, turn):
                reports.append(models[1])
        elif kind in END_STATES and owner == turn:
            result["state"] = END_STATES[kind]
            ended = min(now, datetime.fromisoformat(event["timestamp"]))
            duration = data.get("duration_ms")
            if type(duration) in (float, int) and 0 <= duration <= 604800000:
                result["total_ms"] = duration
            break
    if result["state"] == "active":
        result["elapsed_ms"] = int((now - started).total_seconds() * 1000)
        # Only explicit reroutes are in this list before we merge other logs.
        # Completed replies use the decision frozen by the background worker.
        if reports:
            result["reroute_count"] = len(reports)
    configured = result["configured_model"]
    if not _valid_model(configured):
        result["configured_model"] = None
    if read_logged_models:
        reports.extend(read_logged_models(started, ended))
    if read_receipts and ids and result["state"] == "final":
        receipt = read_receipts(ids, started, ended)
        result.update(receipt)
        if header := receipt.get("response_header_model"):
            reports.append(header)
    if read_current and ids and result["state"] in {"active", "final"}:
        live = read_current(ids, started, ended, final=result["state"] == "final")
        if live.get("step_model"):
            result["step_model"] = live["step_model"]
        if live.get("response_header_model"):
            reports.append(live["response_header_model"])
            if result["state"] == "final":
                result["response_header_model"] = live["response_header_model"]
        if live.get("response_model"):
            if result.get("response_model") not in (None, live["response_model"]):
                result["routing_conflict"] = True
            else:
                result["response_model"] = live["response_model"]
        if live.get("routing_conflict"):
            result["routing_conflict"] = True
        if result["state"] == "final":
            from .receipt_cache import merge_fingerprints

            merge_fingerprints(result, live)
    _merge_reports(result, reports)
    if requests:
        result["requested_models"] = sorted(requests)
    return result


def snapshot(
    thread,
    turn,
    transcript=None,
    *,
    draft=None,
    data_root=None,
    stop_receipt=False,
    desktop_preview=False,
):
    thread, turn = str(UUID(thread)), str(UUID(turn))
    with ExitStack() as stack:
        index = ReadOnlyIndex(stack, data_root if data_root is not None else home())
        if (
            not index.db
            or not index.settings["monitor_enabled"]
            or pause_reason(index.settings)
        ):
            return None
        epoch = index.db.execute(
            "SELECT value FROM settings WHERE name='monitor_since'"
        ).fetchone()
        if not epoch:
            return None
        since = datetime.fromisoformat(json.loads(epoch[0]))
        root = session_root().resolve()
        path = transcript or rollout_path(root, thread)
        path = session_file(path, root) if path else None
        if not path:
            return None
        stream = stack.enter_context(path.open("rb"))
        header = main_header(stream, index)
        if not header or header["payload"]["id"] != thread:
            return None
        if header["payload"].get("forked_from_id"):
            since = max(since, datetime.fromisoformat(header["payload"]["timestamp"]))
        view = stack.enter_context(
            mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ)
        )
        now = datetime.now(UTC)
        if days := index.settings["retention_days"]:
            since = max(since, now - timedelta(days=days))
        from .receipt_cache import merge_fingerprints, observed

        if stop_receipt:
            # Stop runs before task_complete. Only accept an independently
            # terminal response with this exact turn's last usage ID.
            if not index.settings["receipts_enabled"] or not reply_reminders_on(
                index.settings
            ):
                return None

            verified = {}

            def final_receipt(ids, start, end, *, final):
                verified.update(observed(index, ids, start, end, final=True))
                return {}

            terminal = read_turn(
                view, turn, since, now, thread=thread, read_current=final_receipt
            )
            if terminal and terminal["state"] in {"active", "final"}:
                terminal["detail_url"] = reply_url(index, thread, turn)
                # A reroute notice may belong to an earlier generation.
                from .catalog_scope import annotate

                if index.settings["inference_enabled"] and (
                    verified.get("response_model") or verified.get("response_header_model")
                ):
                    checked = terminal | verified
                    annotate(data_root or home(), checked, None, receipts=True, terminal=True)
                    if "catalog_scope" in checked:
                        terminal["catalog_scope"] = checked["catalog_scope"]
                terminal["reported_model"] = verified.pop("response_header_model", None)
                terminal.update(verified)
                return terminal
            return None

        # A resumed task can inherit the interrupted prompt's local hook command.
        # Resolve before reading any evidence so the two attempts never mix.
        # HTTP grants, historical queries and Stop stay bound to their exact ID.
        if (
            desktop_preview
            and draft
            and header["payload"].get("originator") == "Codex Desktop"
        ):
            turn = _desktop_preview_turn(view, thread, turn, since, now)
        result = read_turn(
            view,
            turn,
            since,
            now,
            thread=thread,
            read_logged_models=partial(logged_models, root.parent, thread, turn)
            if index.settings["receipts_enabled"]
            else None,
            read_current=partial(observed, index)
            if index.settings["receipts_enabled"]
            else None,
            read_receipts=partial(receipts, root.parent, thread)
            if index.settings["receipts_enabled"]
            else None,
        )
        if result is not None:
            result["detail_url"] = reply_url(index, thread, turn)
            frozen_probe = None
            if (
                result["state"] == "active"
                and header["payload"].get("originator") == "Codex Desktop"
                and index.settings["receipts_enabled"]
                and not (
                    result.get("step_model")
                    or result.get("reported_model")
                    or result.get("reported_models")
                )
            ):
                from .receipt_setup import connection_state

                result["receipt_connection"] = connection_state(data_root or home())
            if result["state"] == "final":
                row = index.db.execute(
                    """SELECT json_extract(record,'$.reported_model'),
                              CASE WHEN json_type(record,'$.reported_models')='array'
                                   THEN json_extract(record,'$.reported_models') END,
                              json_extract(record,'$.response_model'),
                              json_extract(record,'$.routing_conflict'),
                              json_extract(record,'$.metadata.selected_model'),
                              json_extract(record,'$.requested_models'),
                              json_extract(record,'$.system_fingerprint'),
                              json_extract(record,'$.fingerprint_conflict'),
                              json_extract(record,'$.text_check.recent'),
                              json_extract(record,'$.response_header_model'),
                              review, json_extract(record,'$.metadata.reroute_count')
                       FROM replies
                       WHERE id=? AND client='codex' AND source='live' AND phase='final'
                         AND json_extract(record,'$.metadata.background_main')=1""",
                    (reply_id(index, thread, turn),),
                ).fetchone()
                if row:
                    if row[8]:
                        frozen_probe = json.loads(row[8])
                    if row[10] == "quarantined":
                        result["review"] = row[10]
                    if row[11]:
                        result["reroute_count"] = row[11]
                    if index.settings["receipts_enabled"]:
                        stored = json.loads(row[1]) if row[1] else []
                        _merge_reports(result, [row[0], *stored, row[9]])
                        if _valid_model(row[9]):
                            result["response_header_model"] = row[9]
                        if _valid_model(row[2]):
                            if result.get("response_model") not in (None, row[2]):
                                result["routing_conflict"] = True
                            result["response_model"] = row[2]
                        if row[3]:
                            result["routing_conflict"] = True
                        merge_fingerprints(
                            result,
                            {
                                "system_fingerprint": row[6],
                                "fingerprint_conflict": row[7],
                            },
                        )
                    if _valid_model(row[4]):
                        result["selected_model"] = row[4]
                    if row[5]:
                        models = set(result.get("requested_models", []))
                        models.update(n for n in json.loads(row[5]) if _valid_model(n))
                        result["requested_models"] = sorted(models)
            return _decorate(
                index,
                thread,
                turn,
                reply_id(index, thread, turn),
                result,
                draft,
                since,
                data_root,
                branch=bool(header["payload"].get("forked_from_id")),
                frozen_probe=frozen_probe,
            )
        return None


def draft_snapshot(
    thread, turn, *, draft=None, data_root=None, desktop_preview=False, configured=None
):
    """Compute a footer from submitted text and AMO metadata, never a Codex transcript."""
    from .preview_context import read

    thread, turn = str(UUID(thread)), str(UUID(turn))
    data_root = data_root if data_root is not None else home()
    with ExitStack() as stack:
        index = ReadOnlyIndex(stack, data_root)
        if (
            not index.db
            or not index.settings["monitor_enabled"]
            or pause_reason(index.settings)
        ):
            return None
        if draft is not None and (
            not isinstance(draft, str)
            or not draft.strip()
            or len(draft) > 500_000
            or not index.settings["inference_enabled"]
        ):
            return None
        epoch = index.db.execute(
            "SELECT value FROM settings WHERE name='monitor_since'"
        ).fetchone()
        if not epoch:
            return None
        since, now = datetime.fromisoformat(json.loads(epoch[0])), datetime.now(UTC)
        if since.tzinfo is None or since > now:
            return None
        if days := index.settings["retention_days"]:
            since = max(since, now - timedelta(days=days))
        context = read(index, thread, turn, since, now, desktop_preview=desktop_preview)
        if context:
            result, record_id, branch = context
        else:
            # A short response can precede the first scan. Do not borrow evidence
            # from the previous request, or make a drift claim without a start time.
            record_id = reply_id(index, thread, turn)
            branch = False
            result = {
                "state": "active",
                "started_at": now.isoformat(),
                "configured_model": configured if _valid_model(configured) else None,
                "reported_model": None,
            }
        result["detail_url"] = record_url(record_id)
        if (
            desktop_preview
            and index.settings["receipts_enabled"]
            and not any(
                result.get(k)
                for k in ("reported_model", "reported_models", "step_model")
            )
        ):
            from .receipt_setup import connection_state

            result["receipt_connection"] = connection_state(data_root)
        return _decorate(
            index,
            thread,
            turn,
            record_id,
            result,
            draft,
            since,
            data_root,
            branch=branch,
            unbound=context is None,
        )


def _decorate(
    index,
    thread,
    turn,
    record_id,
    result,
    draft,
    since,
    data_root,
    *,
    branch,
    frozen_probe=None,
    unbound=False,
):
    reported = result.get("reported_model") or result.get("reported_models")
    prediction = match = None
    warning_features = {}
    if not reported:
        from .reply_prediction import reply_prediction

        prediction = reply_prediction(
            index, thread, turn, result, draft=draft, record_id=record_id
        )
        if prediction is not None:
            result["prediction"] = prediction
    if (
        index.settings["inference_enabled"]
        and (draft or result["state"] == "final")
        and (prediction or {}).get("reason") != "disabled"
    ):
        from .reply_similarity import historical_match

        # Do not pass service labels or an existing classifier's guess
        # into the content-only scorer.
        neutral = {k: result[k] for k in ("state", "started_at")}
        candidate = historical_match(
            index, thread, turn, neutral, draft=draft, record_id=record_id,
            warning_features=warning_features,
        )
        if reported:
            if candidate and candidate.get("pool") == "controlled_reference":
                match = candidate
        elif candidate and not prefer_prediction(candidate, prediction):
            match = candidate
            result["historical_match"] = match
    result["model_summary"] = model_summary(
        result, rollouts_enabled=index.settings["rollouts_enabled"]
    )
    result["behavior_summary"] = behavior_summary(
        match,
        result.get("prediction"),
        rollouts_enabled=index.settings["rollouts_enabled"],
    )
    if index.settings["inference_enabled"]:
        from .catalog_scope import annotate

        annotate(
            data_root or home(), result, match,
            receipts=index.settings["receipts_enabled"],
            terminal=result["state"] == "final",
        )
    if (
        match
        and (scores := match.get("catalog_shares"))
        and index.settings.get("probe_context_enabled", True)
    ):
        from .probe_context import preview as preview_check

        check = frozen_probe
        if result["state"] == "active" and draft and not unbound:
            check = preview_check(
                index.db,
                index.settings,
                result["started_at"],
                since,
                result,
                result.get("requested_models"),
                scores,
                match.get("weak"),
            )
        if check:
            result["probe_check"] = check
    if (
        result.get("configured_model")
        or result.get("selected_model")
        or result.get("response_model")
        or result.get("step_model")
        or result.get("catalog_scope")
        or (match or {}).get("catalog_shares")
    ):
        from .reply_display import gray_names

        result["show_comparison"] = True
        if not index.settings["receipts_enabled"]:
            result["receipt_connection"] = "disabled"
        if index.settings["rollouts_enabled"]:
            result["gray_names"] = gray_names(
                [
                    result.get(k)
                    for k in (
                        "configured_model",
                        "selected_model",
                        "reported_model",
                        "response_model",
                        "step_model",
                    )
                ]
                + [(result.get("probe_check") or {}).get("model")]
                + result.get("reported_models", [])
                + result.get("requested_models", [])
            )
        if not reply_reminders_on(index.settings):
            result["reminders_enabled"] = False
            return result
        if not branch and not unbound:
            warning = preview(
                index, thread, record_id, result, draft, measured=warning_features
            )
            if warning:
                result[warning] = True
        if draft and result["state"] == "active" and not unbound:
            from .reply_compare import catalog_hint, previous_warning

            hints = catalog_hint(index, result["started_at"])
            if hints:
                result["catalog_hints"] = hints

            warning = previous_warning(
                index,
                thread,
                record_id,
                result["started_at"],
            )
            if warning:
                result["previous_warning"] = warning
        if stale_monitor(data_root if data_root is not None else home()):
            result["monitor_offline"] = True
    return result


def format_snapshot(result):
    if not result:
        return ""
    line = (
        comparison_caption(result)
        if result.get("show_comparison")
        else model_caption(result.get("model_summary") or model_summary(result))
    )
    if url := result.get("detail_url"):
        label = line.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")
        return f"[{label}]({url})"
    return line


def _console_label(label, columns):
    # Windows ConPTY inserts a real space when a double-width glyph falls
    # in the last column. The console hook already joins CR/LF, so break
    # earlier, allowing up to two cells per character. Avoid breaking on
    # either side of spaces, which a terminal may erase at line boundaries.
    size = max(1, (columns - 1) // 2)
    lines = []
    while len(label) > size:
        cut = size
        while cut > 1 and (label[cut - 1].isspace() or label[cut].isspace()):
            cut -= 1
        lines.append(label[:cut])
        label = label[cut:]
    lines.append(label)
    return "\n".join(lines)


def _read_console_line(console, timeout=60):
    """Read a JSON string from a Windows console without echo or an EOF gesture."""
    import io
    import time
    import zlib

    deadline = time.monotonic() + timeout
    buf = io.StringIO()
    # JSON can use two six-character escapes for a single non-BMP character.
    while buf.tell() <= 6_000_002 + 14:
        if not console.kbhit():
            if time.monotonic() >= deadline:
                raise TimeoutError
            time.sleep(0.02)
            continue
        char = console.getwch()
        if char in ("\r", "\n"):
            # getwch delivers UTF-16 code units in pairs for emoji.
            text = (
                buf.getvalue().encode("utf-16-le", "surrogatepass").decode("utf-16-le")
            )
            # Old hooks submit a bare JSON string. A damaged new frame must
            # never silently turn into a different, still well-formed draft.
            if text.startswith("A1:"):
                checksum, separator, text = text[3:].partition(":")
                if (
                    not separator
                    or not text.isascii()
                    or checksum != str(zlib.adler32(text.encode("ascii")))
                ):
                    raise ValueError("invalid console frame")
            value = json.loads(text)
            if not isinstance(value, str) or len(value) > 500_000:
                raise ValueError
            return value.encode("utf-8")
        if char in ("\0", "\x03", "\x1a"):
            raise ValueError
        buf.write(char)
    raise ValueError


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("turn_id", type=UUID)
    parser.add_argument(
        "--thread", default=os.environ.get("CODEX_THREAD_ID"), type=UUID
    )
    parser.add_argument("--transcript", type=Path)
    parser.add_argument(
        "--preview", action="store_true", help="只读星鉴本机指标，不查会话文件"
    )
    parser.add_argument("--configured", help="钩子提供的配置型号，仅用于显示")
    parser.add_argument(
        "--draft-stdin",
        action="store_true",
        help="从 UTF-8 标准输入读取本轮拟发送正文，仅在内存中提取行为特征",
    )
    parser.add_argument(
        "--console-json",
        action="store_true",
        help="在 Windows 终端中通过不回显的单行 JSON 字符串读取正文",
    )
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    if args.transcript and (args.preview or args.draft_stdin):
        parser.error("正文评分不接受会话文件")
    if args.console_json and not (
        args.draft_stdin and os.name == "nt" and sys.stdin.isatty()
    ):
        parser.error("--console-json requires --draft-stdin and a Windows console")
    try:
        draft = None
        if args.draft_stdin:
            # Codex capture accepts at most 500,000 text characters.
            if args.console_json:
                import msvcrt

                print("AMO_READY", flush=True)
                try:
                    data = _read_console_line(msvcrt)
                except (ValueError, OSError):
                    parser.exit(1, "AMO input unavailable\n")
            else:
                data = sys.stdin.buffer.read(2_000_001)
            if len(data) <= 2_000_000:
                try:
                    text = data.decode("utf-8-sig").strip()
                except UnicodeDecodeError:
                    text = ""
                if 0 < len(text) <= 500_000:
                    draft = text
        if args.draft_stdin and not draft:
            result = None
        elif args.draft_stdin or args.preview:
            result = draft_snapshot(
                str(args.thread),
                str(args.turn_id),
                draft=draft,
                configured=args.configured,
                desktop_preview=args.console_json
                and not args.json
                and os.environ.get("CODEX_THREAD_ID") == str(args.thread),
            )
        else:
            result = snapshot(str(args.thread), str(args.turn_id), args.transcript)
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, AttributeError):
        result = None
    line = (
        json.dumps(result, ensure_ascii=False) if args.json else format_snapshot(result)
    )
    if args.console_json and not args.json and sys.stdout.isatty():
        try:
            width = os.get_terminal_size().columns
        except OSError:
            width = 80
        line = _console_label(line, width)
    print(line)


if __name__ == "__main__":
    main()
