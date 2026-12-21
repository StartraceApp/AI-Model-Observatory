"""Incremental, terminal-only collection from explicitly identified Codex main sessions."""

import json
import os
import re
from collections import Counter
from datetime import UTC, datetime, timedelta
from time import monotonic

from .codex import PARSER_VERSION, Reader
from .codex_history import candidates, records, timestamp
from .engine import ingest
from .monitor_policy import MAX_LINE, classification, main_header  # noqa: F401 - preserve existing imports
from .preview_context import DesktopResumes
from .preview_context import checkpoint as preview_checkpoint
from .reply_evidence import MODEL_IDENTIFIER, logged_models
from .reply_transport import receipts
from .schema import Event, safe_name
from .storage import dump, now

BATCH_BYTES = 8 * 1024 * 1024
IDLE_SECONDS = 300
# Only recent, newly completed turns can benefit from the optional sampling log.
# Never scan logs while importing or displaying historical records.
REPORT_AGE = timedelta(minutes=10)


class MainTail(Reader):
    def __init__(self, store, path, epoch, log_root=None):
        super().__init__(store, path, "live")
        self.epoch = epoch
        self.log_root = log_root
        self.key = "bg:" + store.key("monitor", PARSER_VERSION, epoch, str(path))
        self.current = None
        self.identity = None
        self.anchor = None
        self.branch = False
        self.resumes = DesktopResumes()
        self.last_used = monotonic()

    def begin(self, tid, stamp, offset):
        super().begin(tid, stamp, offset)
        self.started = None
        self.preview_owned = True
        self.requests = set()
        self.response_ids = []
        self.saw_final = False

    def emit(self, offset, stamp):
        from .codex_test import PREFIX

        if not self.turn or self.turn["phase"] == "partial":
            return 0
        if self.turn["prompt"].lstrip().replace("\r\n", "\n").startswith(PREFIX):
            return 0
        start = timestamp(self.turn["timing"]["started_at"])
        end = timestamp(stamp)
        if not self.lower <= start <= end <= self.upper:
            return 0
        event = Event(
            **self.turn,
            sequence=PARSER_VERSION * 10**15 + offset,
            observed_at=stamp,
            event_id=self.store.key(
                "codex-background",
                self.thread,
                self.turn["message_id"],
                self.turn["phase"],
            ),
        )
        reports = set(self.rerouted_models)
        receipt = {}
        if (
            event.phase == "final"
            and self.receipts_enabled
            and self.log_root is not None
            and self.started is not None
            and self.lower <= self.started <= end
            and self.upper - end <= REPORT_AGE
        ):
            # The same bounded, read-only verifier as the per-turn footer.
            # Never use a configured/requested model as a server report.
            try:
                names = logged_models(
                    self.log_root, self.owner, event.message_id, self.started, end
                )
            except (ValueError, TypeError, OverflowError):
                # Malformed optional trace rows must not discard the final turn.
                names = []
            sampled = {name for name in names if safe_name(name)}
            if self.response_ids:
                from .receipt_bridge import bridge_active
                from .receipt_cache import combine, observed

                receipt = receipts(
                    self.log_root, self.owner, self.response_ids, self.started, end
                )
                from types import SimpleNamespace

                def lookup():
                    with self.store.db() as db:
                        return observed(
                            SimpleNamespace(db=db, key=self.store.key),
                            self.response_ids,
                            self.started,
                            end,
                            final=True,
                            witnessed=self.saw_final and bool(event.text),
                        )

                live = lookup()
                # A fresh task_complete can precede the collector's SQLite commit.
                # Keep the delay bounded and outside any open DB transaction.
                if (
                    not live
                    and (datetime.now(UTC) - end).total_seconds() < 0.4
                    and bridge_active(self.store.root)
                ):
                    from time import sleep

                    for seconds in (0.06, 0.18):
                        sleep(seconds)
                        live = lookup()
                        if live:
                            break
                receipt = combine(receipt, live)
                if header := receipt.get("response_header_model"):
                    sampled.add(header)
            reports.update(sampled)
            if len(sampled) == 1:
                event.metadata.model_slug = next(iter(sampled))
        if len(self.requests) == 1 and not event.metadata.reroute_count:
            event.metadata.requested_model_slug = next(iter(self.requests))
        result = ingest(
            self.store,
            event,
            private_only=True,
            background_epoch=self.epoch,
            background_reports=sorted(reports),
            background_requests=sorted(self.requests),
            response_receipt=receipt,
            receipt_audited=self.receipts_enabled and self.main_session,
        )
        return int(result["accepted"])

    def consume_record(self, obj, start, end):
        if obj is None:
            self.resumes = DesktopResumes()
            self.turn = None
            return 0
        if self.desktop:
            try:
                self.resumes.observe(self, obj)
            except (KeyError, ValueError, TypeError, AttributeError, OverflowError):
                # A malformed continuation must never affect terminal capture.
                self.resumes = DesktopResumes()
        outer, payload = obj.get("type"), obj.get("payload")
        if outer is None and obj.get("method") == "model/rerouted" and self.turn:
            params = obj.get("params")
            if (
                isinstance(params, dict)
                and params.get("threadId") == self.owner
                and params.get("turnId") == self.turn["message_id"]
            ):
                obj = {
                    "type": "event_msg",
                    "timestamp": obj.get("timestamp") or self.last_stamp,
                    "payload": {**params, "type": "model/rerouted"},
                }
                outer, payload = obj["type"], obj["payload"]
        if obj.get("method") == "thread/started" and outer is None:
            return super().consume(obj, start, end) if self.turn else 0
        if not isinstance(payload, dict) or outer not in (
            "event_msg",
            "turn_context",
            "response_item",
            "compacted",
            "token_usage_record",
        ):
            return 0
        kind = payload.get("type")
        if outer == "response_item" and kind not in (
            "message",
            "function_call",
            "custom_tool_call",
            "function_call_output",
            "custom_tool_call_output",
        ):
            return 0
        if outer == "event_msg" and kind == "turn_context":
            self.turn = None
            return 0
        tid = payload.get("turn_id")
        opening = outer == "turn_context" or (
            outer == "event_msg" and kind == "task_started"
        )
        if opening:
            if not isinstance(tid, str) or not tid:
                self.turn = None
                return 0
            # A branch can reference prior context. Only its own task_started
            # may open a turn, never a standalone replayed turn_context.
            if self.branch and (
                payload.get("thread_id", self.owner) != self.owner
                or outer == "turn_context"
                and (not self.turn or tid != self.turn["message_id"])
            ):
                self.turn = None
                return 0
            identity = self.store.key("turn", tid)
            if identity != self.current:
                self.turn = None
                self.current = identity
                when = timestamp(obj.get("timestamp"))
                if self.lower <= when <= self.upper:
                    self.begin(tid, obj["timestamp"], start)
        if not self.turn:
            return 0
        if opening and payload.get("thread_id", self.owner) != self.owner:
            self.preview_owned = False
        if outer == "response_item" and kind in (
            "function_call",
            "custom_tool_call",
            "message",
        ):
            self.saw_final = (
                kind == "message"
                and payload.get("role") == "assistant"
                and payload.get("phase") == "final_answer"
            )
        if tid == self.turn["message_id"]:
            if outer == "event_msg" and kind == "task_started":
                self.started = timestamp(obj["timestamp"])
            elif outer == "token_usage_record":
                from .reply_transport import _identifier

                requested = payload.get("model")
                rid = _identifier(payload.get("response_id"))
                if payload.get("thread_id") == self.owner:
                    # A missing final ID must not inherit an earlier tool receipt.
                    if not self.response_ids or rid != self.response_ids[-1]:
                        self.response_ids.append(rid)
                    if (
                        rid
                        and isinstance(requested, str)
                        and re.fullmatch(MODEL_IDENTIFIER, requested)
                        and safe_name(requested)
                    ):
                        self.requests.add(requested)
        if (
            outer == "event_msg"
            and kind
            in (
                "task_complete",
                "turn_failed",
                "turn_aborted",
            )
            and tid != self.turn["message_id"]
        ):
            self.turn = None
            return 0
        return super().consume(obj, start, end)

    def read(self, settings, upper):
        """Persist a replay offset. The unfinished reply is only ever kept in memory."""
        self.last_used = monotonic()
        self.upper = upper
        self.lower = timestamp(self.epoch)
        if days := settings["retention_days"]:
            self.lower = max(self.lower, upper - timedelta(days=days))
        self.rollout_enabled = settings["rollouts_enabled"]
        self.receipts_enabled = settings["receipts_enabled"]
        with self.path.open("rb") as stream:
            stat = os.fstat(stream.fileno())
            self.upper = max(self.upper, datetime.now(UTC))
            signature = (stat.st_ino, stat.st_mtime_ns, stat.st_size)
            header = main_header(stream, self.store)
            if header is None:
                return 0, signature
            # Retain the raw identifier only in memory, never in checkpoints.
            self.owner = header["payload"]["id"]
            self.branch = bool(header["payload"].get("forked_from_id"))
            self.desktop = header["payload"].get("originator") == "Codex Desktop"
            session_started = timestamp(
                header["payload"].get("timestamp") or header.get("timestamp")
            )
            self.lower = max(self.lower, session_started)
            header_end = stream.tell()
            identity = self.store.key(
                stat.st_dev,
                stat.st_ino,
                header["payload"]["id"],
                header.get("timestamp"),
            )
            if (
                self.identity != identity
                or self.scan_offset > stat.st_size
                or self.anchor != self._anchor(stream, self.scan_offset)
            ):
                self.turn = self.current = None
                self.resumes = DesktopResumes()
                super().consume(header, 0, header_end)
                with self.store.db() as db:
                    row = db.execute(
                        "SELECT state FROM cursors WHERE id=?", (self.key,)
                    ).fetchone()
                checkpoint = json.loads(row[0]) if row else {}
                if (
                    checkpoint.get("identity") == identity
                    and checkpoint["end"] <= stat.st_size
                    and checkpoint.get("anchor")
                    == self._anchor(stream, checkpoint["resume"])
                ):
                    if checkpoint.get("blocked"):
                        self.identity = None
                        return 0, signature
                    self.scan_offset = checkpoint["resume"]
                    self.current = checkpoint.get("current")
                    self.resumes = DesktopResumes(checkpoint.get("preview"))
                else:
                    self.scan_offset = header_end
                self.identity = identity
            if not self.rollout_enabled and self.turn:
                from .rollout_fields import METADATA_FIELDS

                for key in METADATA_FIELDS:
                    self.turn["metadata"].pop(key, None)
            stream.seek(self.scan_offset)
            initial = self.scan_offset
            accepted = 0
            for start, obj in records(stream, stat.st_size, Counter()):
                if obj and obj.get("type") == "session_meta":
                    # A concatenated/forked history has no trustworthy ownership beyond this point.
                    self.turn = None
                    self.current = None
                    self.scan_offset = stat.st_size
                    self.identity = None
                    self._checkpoint(identity, stream, blocked=True)
                    return accepted, signature
                try:
                    accepted += self.consume_record(obj, start, stream.tell())
                except (
                    ValueError,
                    TypeError,
                    AttributeError,
                    OverflowError,
                    RecursionError,
                ):
                    self.turn = None
                    self.resumes = DesktopResumes()
                    self.ignored += 1
                self.scan_offset = stream.tell()
                if self.scan_offset - initial >= BATCH_BYTES:
                    self._checkpoint(identity, stream)
                    return (
                        accepted,
                        signature if self.scan_offset >= stat.st_size else None,
                    )
            if (
                self.scan_offset != initial
                or self.turn
                and self.scan_offset < stat.st_size
            ):
                self._checkpoint(identity, stream)
            else:
                self.anchor = self._anchor(stream, self.scan_offset)
            return accepted, signature

    def _anchor(self, stream, offset):
        size = min(64, offset)
        stream.seek(offset - size)
        return self.store.key("cursor-anchor", stream.read(size).hex())

    def _checkpoint(self, identity, stream, blocked=False):
        self.anchor = self._anchor(stream, self.scan_offset)
        resume = self.begin_offset if self.turn else self.scan_offset
        with self.store.db(True) as db:
            if epoch_from(db) != self.epoch:
                raise PermissionError("监控设置已变更")
            state = {
                "identity": identity,
                "end": self.scan_offset,
                "resume": resume,
                "anchor": self._anchor(stream, resume),
                "current": None if self.turn else self.current,
                "blocked": blocked,
                "updated": now(),
            }
            # An incomplete tail may hide a terminal event or a new user prompt.
            if (
                not blocked
                and self.scan_offset == os.fstat(stream.fileno()).st_size
                and (preview := preview_checkpoint(self))
            ):
                state["preview"] = preview
            db.execute(
                "INSERT OR REPLACE INTO cursors VALUES (?,?)", (self.key, dump(state))
            )


def epoch_from(db):
    row = db.execute("SELECT value FROM settings WHERE name='monitor_since'").fetchone()
    return json.loads(row[0]) if row else None


class SessionTails:
    def __init__(self, store, root, epoch):
        self.store, self.root, self.epoch = store, root, epoch
        self.seen = {}
        self.readers = {}
        self.backlog = False
        # A writer can hold a Windows file open without updating its mtime.
        # Compare sizes even for older paths, including after the service restarts.
        self.inventory_key = "bg:" + store.key("monitor-inventory", epoch)
        with store.db() as db:
            row = db.execute(
                "SELECT state FROM cursors WHERE id=?", (self.inventory_key,)
            ).fetchone()
        self.prior = json.loads(row[0]) if row else {}
        self.inventoried = row is not None

    def scan(self, settings, stop):
        upper = datetime.now(UTC)
        earliest = timestamp(self.epoch).timestamp()
        accepted = failed = 0
        present = set()
        inventory = {}
        self.backlog = False
        # A hot conversation can live under an old date or be archived before the next poll.
        roots = [self.root] if self.root.is_dir() else []
        archived = self.root.parent / "archived_sessions"
        if archived.is_dir():
            roots.append(archived)
        if not roots:
            raise FileNotFoundError("Codex session directory unavailable")
        for folder in roots:
            if folder.is_symlink() or folder.is_junction():
                raise OSError("redirected session directory")
            for path in candidates(None, folder, Counter()):
                if stop.is_set():
                    return accepted, failed
                present.add(path)
                try:
                    stat = path.stat()
                    sig = (stat.st_ino, stat.st_mtime_ns, stat.st_size)
                    if stat.st_mtime < earliest:
                        key = self.store.key("file-entry", str(path))
                        # A size baseline is retained only for confirmed main files.
                        entry = [stat.st_ino, stat.st_size]
                        previous = self.prior.get(key)
                        if self.seen.get(path) != sig:
                            with path.open("rb") as stream:
                                if main_header(stream, self.store) is None:
                                    self.seen[path] = sig
                                    continue
                        elif previous is None:
                            continue
                        if previous is None:
                            # For a new arrival after initial discovery, read its
                            # turn timestamps even if the file's mtime is stale.
                            previous = [-1, -1] if self.inventoried else entry
                        inventory[key] = previous
                        if previous == entry:
                            self.seen[path] = sig
                            continue
                    if self.seen.get(path) == sig:
                        continue
                    if path not in self.readers:
                        self.readers[path] = MainTail(
                            self.store, path, self.epoch, self.root.parent
                        )
                    count, complete = self.readers[path].read(settings, upper)
                    accepted += count
                    self.seen[path] = complete
                    if complete is None:
                        self.backlog = True
                except PermissionError:
                    self.readers.pop(path, None)
                    failed += 1
                except (OSError, ValueError, TypeError, RecursionError):
                    self.readers.pop(path, None)
                    failed += 1
        for path in self.seen.keys() - present:
            self.seen.pop(path)
        self.readers = {
            p: r
            for p, r in self.readers.items()
            if p in present and monotonic() - r.last_used < IDLE_SECONDS
        }
        if not self.inventoried or self.prior != inventory:
            with self.store.db(True) as db:
                if epoch_from(db) == self.epoch:
                    db.execute(
                        "INSERT OR REPLACE INTO cursors VALUES (?,?)",
                        (self.inventory_key, dump(inventory)),
                    )
            self.prior = inventory
            self.inventoried = True
        return accepted, failed
