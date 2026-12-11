"""Preview or explicitly backfill terminal turns from selected Codex rollouts."""

import argparse
import json
import os
import re
import secrets
import sqlite3
import warnings
from collections import Counter
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .codex import MAX_LINE, PARSER_VERSION, Reader, session_root
from .engine import evidence, ingest
from .rollout_fields import METADATA_FIELDS
from .schema import Event
from .storage import DEFAULTS, Store, dump, home


def timestamp(value):
    if not isinstance(value, str):
        raise TypeError("timestamp")
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        raise ValueError("timezone")
    return dt.astimezone(UTC)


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


def label(value):
    # Audit labels must be compact identifiers. Do not echo arbitrary strings or paths.
    return (
        value
        if value and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}", value)
        else "unavailable"
    )


class Index:
    """Read only the local deduplication keys and policy. Never initialize on preview."""

    key = Store.key

    def __init__(self, stack, root, apply):
        self.writer = Store(root) if apply else None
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
        self.seen = set()

    def duplicate(self, event):
        key = self.key("turn", event.message_id)
        if key in self.seen:
            return True
        self.seen.add(key)
        if self.db is None:
            return False
        for source in ("live", "import"):
            message = self.key(
                self.key("codex", source, event.conversation_id), event.message_id
            )
            previous = self.db.execute(
                "SELECT phase,sequence FROM replies WHERE id=?", (message,)
            ).fetchone()
            if previous and (
                source == "live"
                or previous[0] != "partial"
                or previous[1] >= event.sequence
            ):
                return True
        return False

    def backfill_rollout(self, event):
        """Add only newly audited fields to matching terminal records."""
        if not self.writer or not event.metadata.rollout_audited:
            return 0
        fields = event.metadata.model_dump(
            include=METADATA_FIELDS,
            exclude_none=True,
        )
        ids = [
            self.key(self.key("codex", src, event.conversation_id), event.message_id)
            for src in ("live", "import")
        ]
        with self.writer.db(True) as db:
            policy = Store.settings(db)
            if not policy["rollouts_enabled"]:
                return 0
            if (
                not policy["codex_enabled"]
                or not policy["capture_enabled"]
                or policy["save_raw"]
                or policy["store_vectors"]
            ):
                raise PermissionError("history policy")
            return db.execute(
                """UPDATE replies SET record=json_patch(record,?) WHERE id IN (?,?)
                AND client='codex' AND source IN ('live','import') AND phase=?
                AND json_type(record,'$.metadata.rollout_audited') IS NULL""",
                (dump({"metadata": fields}), *ids, event.phase),
            ).rowcount


def records(stream, end, counts):
    # Bound each allocation and stop at the initial file size even if a writer appends.
    while stream.tell() < end:
        start = stream.tell()
        line = stream.readline(min(MAX_LINE + 1, end - start))
        if len(line) > MAX_LINE:
            while line and not line.endswith(b"\n") and stream.tell() < end:
                line = stream.readline(min(MAX_LINE, end - stream.tell()))
            counts["oversized_lines"] += 1
            yield start, None
            continue
        if not line or not line.endswith(b"\n"):
            counts["unfinished_tail"] += 1
            break
        try:
            obj = json.loads(line)
            if not isinstance(obj, dict):
                raise TypeError("record")
        except (ValueError, TypeError, RecursionError):
            counts["invalid_lines"] += 1
            obj = None
        yield start, obj


class HistoryReader(Reader):
    """Reuse the rollout parser, without its live partial emissions or cursors."""

    def emit(self, offset, stamp):
        if not self.turn or self.turn["phase"] == "partial":
            self.counts["unfinished_turns"] += 1
            return 0
        finish = timestamp(stamp)
        if not self.start <= finish <= self.until:
            self.counts["outside_or_invalid_time"] += 1
            return 0
        event = Event(
            **self.turn,
            observed_at=finish,
            sequence=PARSER_VERSION * 10**15 + offset,
            event_id=self.store.key(
                "history", PARSER_VERSION, self.thread, self.turn["message_id"], offset
            ),
        )
        if self.store.duplicate(event):
            self.counts["duplicates"] += 1
            self.counts["rollout_backfilled"] += self.store.backfill_rollout(event)
            return 0
        self.counts["eligible"] += 1
        self.counts[event.phase] += 1
        meta = event.metadata.model_dump(exclude_none=True)
        self.audit["configured_models"][label(meta.get("configured_model"))] += 1
        self.audit["reported_models"][label(evidence(meta)[0])] += 1
        if self.store.writer:
            result = ingest(self.store.writer, event, private_only=True)
            self.counts["written" if result["accepted"] else "unchanged"] += 1
        return 0

    def history(self, audit, since, until):
        self.audit = audit
        self.counts = counts = audit["counts"]
        self.until = until
        self.rollout_enabled = self.store.settings["rollouts_enabled"]
        with self.path.open("rb") as stream:
            rows = records(stream, os.fstat(stream.fileno()).st_size, counts)
            _, header = next(rows, (0, None))
            meta = (
                header.get("payload")
                if header and header.get("type") == "session_meta"
                else None
            )
            kind = classification(meta)
            if kind != "main":
                counts[kind] += 1
                return
            session_start = timestamp(meta.get("timestamp") or header.get("timestamp"))
            self.consume(header, 0, stream.tell())
            if not getattr(self, "thread", None):
                counts["invalid_header"] += 1
                return
            counts["main_files"] += 1
            current = None
            for start, obj in rows:
                if obj is None:
                    # The lost record could change attribution or contain a turn boundary.
                    self.turn = None
                    continue
                outer = obj.get("type")
                if outer == "session_meta":
                    counts["additional_session_boundary"] += 1
                    break
                p = obj.get("payload")
                if obj.get("method") == "thread/started" and "type" not in obj:
                    if self.turn:
                        self.consume(obj, start, stream.tell())
                    continue
                if not isinstance(p, dict):
                    continue
                tid = p.get("turn_id")
                if outer == "event_msg" and p.get("type") == "turn_context":
                    counts["invalid_lines"] += 1
                    self.turn = None
                    continue
                if outer == "response_item" and p.get("type") not in (
                    "message",
                    "function_call",
                    "custom_tool_call",
                    "function_call_output",
                    "custom_tool_call_output",
                ):
                    continue
                opening = outer == "turn_context" or (
                    outer == "event_msg" and p.get("type") == "task_started"
                )
                try:
                    if opening and (not isinstance(tid, str) or not tid):
                        self.turn = None
                        counts["invalid_turns"] += 1
                        continue
                    if opening and isinstance(tid, str) and tid and tid != current:
                        if self.turn:
                            counts["unfinished_turns"] += 1
                        self.turn = None
                        current = tid
                        self.start = timestamp(obj.get("timestamp"))
                        if self.start < session_start:
                            counts["before_session"] += 1
                            continue
                        if not since <= self.start <= until:
                            counts["outside_or_invalid_time"] += 1
                            continue
                    elif not self.turn:
                        continue
                    # Only accept a terminal marker that explicitly names the active turn.
                    if (
                        outer == "event_msg"
                        and p.get("type")
                        in ("task_complete", "turn_aborted", "turn_failed")
                        and tid != current
                    ):
                        counts["unmatched_terminal"] += 1
                        self.turn = None
                        continue
                    self.consume(obj, start, stream.tell())
                except (
                    ValueError,
                    TypeError,
                    AttributeError,
                    OverflowError,
                    RecursionError,
                ):
                    counts["invalid_turns"] += 1
                    self.turn = None
            if self.turn:
                counts["unfinished_turns"] += 1


def candidates(file, root, counts):
    if file is not None:
        p = Path(file)
        if not p.is_file() or p.is_symlink() or not p.match("rollout-*.jsonl"):
            raise ValueError("invalid rollout")
        yield p.resolve(strict=True)
        return
    root = Path(root or session_root()).resolve(strict=True)
    if not root.is_dir():
        raise ValueError("invalid root")

    # Follow the Codex date layout only. Do not descend into redirected directories.
    def walk(parent, depth):
        for p in sorted(parent.iterdir()):
            if p.is_symlink() or p.is_junction():
                counts["redirected_paths"] += 1
                continue
            if (
                depth == 0
                and parent.name == "archived_sessions"
                and p.match("rollout-*.jsonl")
                and p.is_file()
            ):
                yield p.resolve(strict=True)
            elif depth < 3:
                if (
                    re.fullmatch(r"\d{4}" if depth == 0 else r"\d{2}", p.name)
                    and p.is_dir()
                ):
                    yield from walk(p, depth + 1)
            elif p.match("rollout-*.jsonl") and p.is_file():
                real = p.resolve(strict=True)
                if real.is_relative_to(root):
                    yield real

    yield from walk(root, 0)


def run(*, file=None, days=None, root=None, apply=False, db_root=None, as_of=None):
    if (
        (file is None) == (days is None)
        or file is not None
        and root is not None
        or days is not None
        and days < 1
    ):
        raise ValueError("choose file or positive days")
    until = as_of or datetime.now(UTC)
    if until.tzinfo is None:
        raise ValueError("timezone required")
    counts = Counter(files=0, eligible=0, written=0)
    audit = {
        "mode": "apply" if apply else "preview",
        "counts": counts,
        "configured_models": Counter(),
        "reported_models": Counter(),
    }
    with ExitStack() as stack:
        index = Index(stack, Path(db_root or home()), apply)
        settings = index.settings
        if not settings["capture_enabled"] or not settings["codex_enabled"]:
            counts["capture_disabled"] = 1
            return audit
        if settings["save_raw"] or settings["store_vectors"]:
            counts["privacy_settings_blocked"] = 1
            if apply:
                return audit
        retention = settings["retention_days"]
        counts["retention_days"] = retention
        if days is not None:
            counts["requested_days"] = days
        limits = [d for d in (days, retention) if d]
        since = (
            until - timedelta(days=min(limits))
            if limits
            else datetime.min.replace(tzinfo=UTC)
        )
        for path in candidates(file, root, counts):
            counts["files"] += 1
            try:
                HistoryReader(index, path, "import").history(audit, since, until)
            except PermissionError:
                counts["permission_or_policy_blocked"] += 1
                break
            except (OSError, ValueError, TypeError, OverflowError):
                counts["invalid_or_unreadable_files"] += 1
    return audit


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, '{"counts":{"invalid_arguments":1}}\n')


def main():
    parser = Parser(description=__doc__)
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument("--file", type=Path, help="one rollout-*.jsonl")
    scope.add_argument("--days", type=int, help="rolling N x 24 h ending now")
    parser.add_argument("--root", type=Path, help="sessions directory for --days")
    parser.add_argument(
        "--apply",
        action="store_true",
        help="write eligible terminal turns to local AMO",
    )
    args = parser.parse_args()
    try:
        # Local encoders/parsers can emit diagnostics containing fragments or paths.
        with (
            warnings.catch_warnings(),
            open(os.devnull, "w", encoding="utf8") as sink,
            redirect_stdout(sink),
            redirect_stderr(sink),
        ):
            warnings.simplefilter("ignore")
            result = run(**vars(args))
    except Exception:  # noqa: BLE001 -- redact all failure details at the CLI boundary
        # Paths, payloads and validation details must not appear in the audit stream.
        print('{"counts":{"failed":1}}')
        raise SystemExit(2) from None
    print(json.dumps(result, sort_keys=True))
    if any(
        result["counts"].get(k)
        for k in (
            "capture_disabled",
            "privacy_settings_blocked",
            "permission_or_policy_blocked",
            "invalid_or_unreadable_files",
            "invalid_turns",
            "invalid_lines",
            "oversized_lines",
            "additional_session_boundary",
            "invalid_header",
        )
    ):
        raise SystemExit(2)


if __name__ == "__main__":
    main()
