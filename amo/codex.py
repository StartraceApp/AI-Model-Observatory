"""Read selected Codex rollouts. Checkpoints contain offsets, never unfinished text."""

import json
import os
import re
import time
from pathlib import Path

from .engine import ingest
from .schema import Event, safe_name
from .storage import dump, now

COUNTS = (
    "input_tokens",
    "cached_input_tokens",
    "output_tokens",
    "reasoning_output_tokens",
    "total_tokens",
)
MAX_LINE = 16 * 1024 * 1024
PARSER_VERSION = 3


def session_root():
    return Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")) / "sessions"


def test_counts(output):
    # Recognize an explicit pytest summary at the end of an actual test invocation.
    for line in reversed(output[-1000:].splitlines()):
        clean = line.strip("= ")
        if re.fullmatch(
            r"\d+ (?:passed|failed|skipped|warnings?|errors?)(?:, \d+ (?:passed|failed|skipped|warnings?|errors?))* in [\d.]+s(?: .*)?",
            clean,
        ):
            counts = {
                k: int(n)
                for n, k in re.findall(r"(\d+) (passed|failed|errors?)", clean)
            }
            return counts.get("passed", 0), sum(
                counts.get(k, 0) for k in ("failed", "error", "errors")
            )
    return None


class Reader:
    def __init__(self, store, path, source="import"):
        self.store = store
        self.path = Path(path).resolve(strict=True)
        if self.path.suffix != ".jsonl" or not self.path.name.startswith("rollout-"):
            raise ValueError("请选择 Codex rollout-*.jsonl 会话记录")
        self.source = source
        self.key = store.key("rollout", PARSER_VERSION, source, str(self.path))
        self.scan_offset = None
        self.turn = None
        self.calls = {}
        self.ignored = 0

    def begin(self, tid, stamp, offset):
        self.begin_offset = offset
        self.turn = {
            "client": "codex",
            "source": self.source,
            "conversation_id": self.thread,
            "message_id": tid,
            "phase": "partial",
            "metadata": {
                "client_version": self.version,
                "parser_version": PARSER_VERSION,
            },
            "timing": {"started_at": stamp},
            "tools": [],
            "text": "",
            "prompt": "",
        }
        self.calls = {}
        self.test_calls = set()
        self.deltas = set()
        self.completed_items = set()
        self.scored = set()
        self.dirty = True

    def completed(self, payload):
        item = payload.get("item") or {}
        kind = item.get("type")
        if kind not in {
            "UserMessage",
            "AgentMessage",
            "CommandExecution",
            "FileChange",
            "McpToolCall",
            "SubAgentActivity",
        }:
            return
        cid = item.get("id")
        if cid and (kind, cid) in self.completed_items:
            return
        if cid:
            self.completed_items.add((kind, cid))
        t = self.turn
        meta = t["metadata"]
        if kind == "UserMessage" or (
            kind == "AgentMessage" and item.get("phase") == "final_answer"
        ):
            value = "\n".join(
                c["text"]
                for c in item.get("content", [])
                if isinstance(c, dict)
                and c.get("type") in ("text", "Text", "output_text")
                and isinstance(c.get("text"), str)
            )
            if value:
                if kind == "UserMessage":
                    t["prompt"] = value[:150000]
                else:
                    t["text"] = value[:500000]
        elif kind == "SubAgentActivity":
            meta["assisted"] = True
        elif kind in ("CommandExecution", "FileChange", "McpToolCall"):
            status = {
                "completed": "ok",
                "failed": "failed",
                "declined": "declined",
            }.get(item.get("status"), "unknown")
            if kind == "CommandExecution":
                code = item.get("exit_code")
                if type(code) is int:
                    status = "ok" if code == 0 else "failed"
                meta["command_count"] = meta.get("command_count", 0) + 1
                meta["failed_commands"] = meta.get("failed_commands", 0) + int(
                    status == "failed"
                )
                args = item.get("command")
                if isinstance(args, list) and all(isinstance(v, str) for v in args):
                    cmd = (
                        args[-1]
                        if len(args) > 1
                        and args[-2].lower() in ("-command", "-c", "-lc")
                        else " ".join(args)
                    )
                    if re.fullmatch(
                        r"\s*(?:[\w./\\-]*python(?:\.exe)?\s+-m\s+)?[\w./\\-]*pytest(?:\.exe)?(?:[ \t]+[\w./\\:= -]+)?\s*",
                        cmd,
                        re.IGNORECASE,
                    ):
                        self.record_tests(cid, item.get("aggregated_output"))
            elif kind == "FileChange" and status == "ok":
                meta["file_changes"] = meta.get("file_changes", 0) + 1
            tool = self.calls.get(cid)
            if tool is None and len(t["tools"]) < 2048:
                tool = {
                    "name": {
                        "CommandExecution": "command",
                        "FileChange": "file_change",
                        "McpToolCall": "mcp",
                    }[kind]
                }
                t["tools"].append(tool)
                if cid:
                    self.calls[cid] = tool
            if tool is not None:
                tool["status"] = status
                duration = item.get("duration") or {}
                if (
                    isinstance(duration, dict)
                    and type(duration.get("secs")) is int
                    and type(duration.get("nanos", 0)) is int
                ):
                    ms = duration["secs"] * 1000 + duration.get("nanos", 0) / 1e6
                    if 0 <= ms <= 604800000:
                        tool["duration_ms"] = ms
        self.dirty = True

    def record_tests(self, cid, output):
        if not isinstance(output, str) or (cid and cid in self.scored):
            return
        scores = test_counts(output)
        if scores:
            self.scored.add(cid)
            meta = self.turn["metadata"]
            for suffix, n in zip(("passed", "failed"), scores, strict=True):
                for prefix in (
                    ["tests_", "tests_after_change_"]
                    if meta.get("file_changes")
                    else ["tests_"]
                ):
                    key = prefix + suffix
                    meta[key] = meta.get(key, 0) + n

    def emit(self, offset, stamp):
        if not self.turn or not self.dirty:
            return 0
        event = Event(
            **self.turn,
            sequence=PARSER_VERSION * 10**15 + offset,
            event_id=self.store.key(self.key, offset),
            observed_at=stamp,
        )
        result = ingest(self.store, event)
        self.dirty = False
        return int(result["accepted"])

    def consume(self, o, start, end):
        p = o.get("payload")
        outer = o.get("type")
        stamp = o.get("timestamp")
        if not isinstance(p, dict) or not isinstance(stamp, str):
            return 0
        if outer == "session_meta":
            if p.get("id"):
                self.thread = self.store.key(p["id"])
            self.version = safe_name(p.get("cli_version"))
            return 0
        if outer not in (
            "event_msg",
            "response_item",
            "turn_context",
            "compacted",
            "token_usage_record",
        ):
            return 0
        kind = p.get("type") if outer in ("event_msg", "response_item") else outer
        tid = p.get("turn_id")
        count = 0
        if (
            kind in ("task_started", "turn_context")
            and tid
            and (not self.turn or tid != self.turn["message_id"])
        ):
            if self.turn:
                count += self.emit(start, self.last_stamp)
            self.begin(tid, stamp, start)
        if not self.turn or tid and tid != self.turn["message_id"]:
            return count
        t = self.turn
        meta = t["metadata"]
        self.last_stamp = stamp
        if kind == "turn_context":
            if meta.get("configured_model") and (
                meta["configured_model"],
                meta.get("reasoning_effort"),
            ) != (p.get("model"), p.get("effort")):
                meta["mixed_configuration"] = True
            meta.update(
                configured_model=p.get("model"), reasoning_effort=p.get("effort")
            )
        elif kind == "item_completed":
            self.completed(p)
            return count
        elif kind == "thread_settings_applied":
            settings = p.get("thread_settings") or {}
            if isinstance(settings.get("service_tier"), str):
                meta["service_tier"] = settings["service_tier"]
        elif kind == "task_started":
            meta["context_window"] = p.get("model_context_window")
        elif kind in ("model_rerouted", "model/rerouted"):
            meta["reroute_count"] = meta.get("reroute_count", 0) + 1
            meta.update(
                requested_model_slug=p.get("from_model"),
                resolved_model_slug=p.get("to_model"),
            )
        elif kind in ("context_compacted", "compacted"):
            meta["compact_count"] = meta.get("compact_count", 0) + 1
        elif kind == "token_usage_record":
            if p.get("response_id") and p["response_id"] in self.deltas:
                return count
            meta["usage_records"] = meta.get("usage_records", 0) + 1
            usage = p.get("turn_token_usage")
            if isinstance(usage, dict) and any(k in usage for k in COUNTS):
                if p.get("response_id"):
                    self.deltas.add(p["response_id"])
                meta.update(
                    {k: usage[k] for k in COUNTS if isinstance(usage.get(k), int)}
                )
            elif p.get("response_id") and p["response_id"] not in self.deltas:
                self.deltas.add(p["response_id"])
                for k, v in (p.get("usage") or {}).items():
                    if k in COUNTS and isinstance(v, int):
                        meta[k] = meta.get(k, 0) + v
        elif kind == "token_count":
            limits = p.get("rate_limits") or {}
            for name, key in (
                ("primary", "quota_used_pct"),
                ("secondary", "secondary_used_pct"),
            ):
                window = limits.get(name) or {}
                if (
                    isinstance(window.get("used_percent"), (int, float))
                    and 0 <= window["used_percent"] <= 100
                ):
                    meta[key] = window["used_percent"]
                if name == "primary" and isinstance(window.get("resets_at"), int):
                    meta["quota_reset_at"] = window["resets_at"]
            if limits.get("rate_limit_reached_type"):
                meta["error_code"] = "rate_limit"
        elif kind == "user_message" and isinstance(p.get("message"), str):
            t["prompt"] = p["message"][:150000]
        elif (
            kind == "message"
            and p.get("role") == "assistant"
            and p.get("phase") == "final_answer"
        ):
            t["text"] = "".join(
                c.get("text", "")
                for c in p.get("content", [])
                if c.get("type") == "output_text"
            )[:500000]
        elif kind in ("function_call", "custom_tool_call"):
            cid = p.get("call_id")
            if cid in self.calls or len(t["tools"]) >= 2048:
                return count
            tool = {"name": safe_name(p.get("name")) or "unknown", "status": "started"}
            self.calls[cid] = tool
            t["tools"].append(tool)
            if tool["name"] == "exec_command":
                try:
                    cmd = json.loads(p.get("arguments", "{}")).get("cmd", "")
                    if re.match(
                        r"^\s*(?:[\w./\\-]*python(?:\.exe)?\s+-m\s+)?[\w./\\-]*pytest(?:\.exe)?(?:\s|$)",
                        cmd,
                    ):
                        self.test_calls.add(cid)
                except (ValueError, TypeError, AttributeError):
                    pass
        elif kind in (
            "function_call_output",
            "custom_tool_call_output",
            "exec_command_end",
        ):
            cid = p.get("call_id")
            tool = self.calls.get(cid)
            if not tool:
                return count
            output = p.get("output") or p.get("aggregated_output") or ""
            code = p.get("exit_code")
            if isinstance(output, str):
                match = re.search(
                    r"(?m)^Process exited with code (-?\d+)\s*$", output[:1000]
                )
                if code is None and match:
                    code = int(match[1])
                if cid in self.test_calls:
                    self.record_tests(cid, output)
            if isinstance(code, int):
                tool["status"] = "ok" if code == 0 else "failed"
            elif tool["status"] == "started":
                tool["status"] = "returned"
            if isinstance(p.get("duration_ms"), (int, float)):
                tool["duration_ms"] = p["duration_ms"]
        elif kind in ("task_complete", "turn_aborted", "turn_failed"):
            t["phase"] = {
                "task_complete": "final",
                "turn_aborted": "cancelled",
                "turn_failed": "error",
            }[kind]
            if isinstance(p.get("last_agent_message"), str):
                t["text"] = p["last_agent_message"][:500000]
            for src, dst in (
                ("duration_ms", "total_ms"),
                ("time_to_first_token_ms", "ttft_ms"),
            ):
                if isinstance(p.get(src), (float, int)) and 0 <= p[src] <= 604800000:
                    t["timing"][dst] = p[src]
            self.dirty = True
            count += self.emit(end, stamp)
            self.turn = None
            return count
        elif kind == "error":
            meta["error_code"] = "runtime_error"
        else:
            return count
        self.dirty = True
        return count

    def scan(self):
        stat = self.path.stat()
        with self.store.db() as db:
            flags = self.store.settings(db)
            if not flags["codex_enabled"] or not flags["capture_enabled"]:
                return 0
            row = db.execute(
                "SELECT state FROM cursors WHERE id=?", (self.key,)
            ).fetchone()
        state = json.loads(row[0]) if row else {}
        identity = str(stat.st_ino)
        if (
            self.scan_offset is None
            or stat.st_size < self.scan_offset
            or identity != getattr(self, "identity", None)
            or not row
        ):
            self.turn = None
            self.identity = identity
            if (
                state.get("identity") != identity
                or state.get("offset", 0) > stat.st_size
            ):
                state = {}
            self.scan_offset = state.get("offset", 0)
            self.thread = state.get("thread", self.store.key(self.path.name))
            self.version = state.get("version")
        initial = self.scan_offset
        count = 0
        with self.path.open("rb") as f:
            f.seek(initial)
            while True:
                start = f.tell()
                line = f.readline(MAX_LINE + 1)
                if len(line) > MAX_LINE:
                    while line and not line.endswith(b"\n"):
                        line = f.readline(MAX_LINE)
                    self.ignored += 1
                    if line:
                        self.scan_offset = f.tell()
                        continue
                if not line or not line.endswith(b"\n"):
                    break
                try:
                    obj = json.loads(line)
                    if isinstance(obj, dict):
                        count += self.consume(obj, start, f.tell())
                except (ValueError, TypeError, AttributeError, OverflowError):
                    self.ignored += 1
                self.scan_offset = f.tell()
        if self.turn:
            count += self.emit(self.scan_offset, self.last_stamp)
        if initial != self.scan_offset:
            state = {
                "identity": identity,
                "offset": self.begin_offset if self.turn else self.scan_offset,
                "thread": self.thread,
                "version": self.version,
                "updated": now(),
            }
            with self.store.db(True) as db:
                db.execute(
                    "INSERT OR REPLACE INTO cursors VALUES (?,?)",
                    (self.key, dump(state)),
                )
        return count


def watch(store, root=None):
    from .codex_history import classification

    root = Path(root or session_root()).resolve(strict=True)
    with store.db() as db:
        tracked = {r[0] for r in db.execute("SELECT id FROM cursors")}
    existing = {
        f.resolve()
        for f in root.glob("*/*/*/rollout-*.jsonl")
        if not any(
            store.key("rollout", v, "live", str(f.resolve())) in tracked
            for v in range(2, PARSER_VERSION + 1)
        )
    }
    readers = {}
    print("正在只读观察新增会话及已跟踪会话。按 Ctrl+C 停止。", flush=True)
    while True:
        for file in root.glob("*/*/*/rollout-*.jsonl"):
            try:
                if (
                    not file.resolve().is_relative_to(root)
                    or file.resolve() in existing
                ):
                    continue
                if file not in readers:
                    with file.open("rb") as stream:
                        header = stream.readline(MAX_LINE + 1)
                    if not header.endswith(b"\n"):
                        continue
                    first = json.loads(header)
                    if (
                        not isinstance(first, dict)
                        or first.get("type") != "session_meta"
                        or classification(first.get("payload")) != "main"
                    ):
                        existing.add(file.resolve())
                        continue
                    readers[file] = Reader(store, file, "live")
                updated = readers[file].scan()
                if updated:
                    print(
                        f"{now()} 更新 {updated} 条，累计跳过 {readers[file].ignored} 条",
                        flush=True,
                    )
            except (OSError, ValueError):
                readers.pop(file, None)
                print("会话暂时不可读，稍后重试", flush=True)
        time.sleep(3)
