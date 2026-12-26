"""Short, isolated, subscription-only Codex threads for fixed station tasks."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import subprocess
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path

from . import probe_transport
from .probe_transport import ProbeError
from .receipt_bridge import _MAX_LINE, _TRACE
from .reply_evidence import _SPAN
from .reply_transport import _SOURCES, _identifier, transport_metadata

_READ = {
    "type": "function",
    "name": "read_fixture",
    "description": "Read exactly one of the in-memory exercise files by its exact name.",
    "inputSchema": {
        "type": "object",
        "properties": {"file": {"type": "string"}},
        "required": ["file"],
        "additionalProperties": False,
    },
}
_OPTIONS = (
    'approval_policy="never"',
    'sandbox_mode="read-only"',
    "project_doc_max_bytes=0",
    'model_reasoning_effort="low"',
    'history.persistence="none"',
    'web_search="disabled"',
    "skills.include_instructions=false",
    "include_apps_instructions=false",
    "memories.use_memories=false",
    "memories.generate_memories=false",
    "analytics.enabled=false",
    "feedback.enabled=false",
    "check_for_update_on_startup=false",
    "mcp_servers={}",
    "agents.enabled=false",
)
_BASE = (
    "Answer in the user's language. Use only this conversation and the supplied "
    "synthetic material. No external network, shell, or local files are available."
)
_TRACE_START = re.compile(r"^(?:\d{4}-\d\d-\d\dT[\d:.]+Z\s+)?TRACE\s+")


def _require(ok, code="invalid_response"):
    if not ok:
        raise ProbeError(code)


def _hash(value):
    return hashlib.sha256(value.strip().replace("\r\n", "\n").encode()).digest()


def _trace(line):
    # Some CLI builds ignore LOG_FORMAT. Accept a native TRACE prefix
    # followed only by known tracing spans and an exact inbound source.
    if not line.startswith(b"{"):
        raw = line.decode("utf8")
        start = _TRACE_START.match(raw)
        if not start:
            return None
        pos = start.end()
        for _ in range(24):
            for target, marker in _SOURCES.items():
                prefix = target + ": " + marker
                if raw.startswith(prefix, pos):
                    return json.loads(raw[pos + len(prefix) :])
            span = _SPAN.match(raw, pos)
            if not span:
                break
            pos = span.end()
            while raw.startswith(" ", pos):
                pos += 1
        return None
    record = json.loads(line)
    if not isinstance(record, dict) or record.get("level") != "TRACE":
        return None
    fields = record["fields"]
    target = record.get("target")
    if target == "log":
        target = fields.get("log.target")
    prefix = _SOURCES.get(target)
    message = fields["message"]
    if not prefix or not message.startswith(prefix):
        return None
    return json.loads(message[len(prefix) :])


def _answer_identity(event):
    """Only a completed assistant answer can identify its response body."""
    meta = transport_metadata(event)
    if not meta or meta["phase"] == "commentary" or meta["end_turn"] is False:
        return None
    parts = event["response"]["output"][-1]["content"]
    if not parts or any(p["type"] != "output_text" for p in parts):
        return None
    digest = _hash("".join(p["text"] for p in parts))
    return digest, None if meta.get("routing_conflict") else meta["model"]


def probe_receipt(stderr, answer):
    """One isolated exec per probe. Ambiguous or incomplete joins stay unknown."""
    wanted = _hash(answer)
    matches = {}
    for line in stderr.splitlines():
        if len(line) > _MAX_LINE or b"response.completed" not in line:
            continue
        try:
            event = _trace(line)
            if not isinstance(event, dict) or event.get("type") != "response.completed":
                continue
            body = event["response"]
            rid = _identifier(body.get("id"))
            if not rid or body.get("status") != "completed" or not body.get("output"):
                continue
            pair = _answer_identity(event)
            if not pair:
                continue
            if rid in matches and matches[rid] != pair:
                return None
            matches[rid] = pair
        except (
            ValueError,
            TypeError,
            AttributeError,
            KeyError,
            IndexError,
            RecursionError,
        ):
            continue
    if len(matches) == 1:
        digest, model = next(iter(matches.values()))
        if digest == wanted:
            return model
    return None


def _usage(data, keys):
    return tuple(
        v if type(v) is int and 0 <= v <= 10**8 else 0
        for v in (data.get(key) for key in keys)
    )


class _Session:
    def __init__(self, proc):
        self.proc = proc
        self.thread = None
        self.serial = 0
        self.turns = set()
        self.receipts = {}
        self.usage = {}
        self.previous = set()
        self.changed = asyncio.Event()
        self.pump = asyncio.create_task(self._consume())

    def _receive(self, line):
        if len(line) > _MAX_LINE or b"response.completed" not in line:
            return
        event = _trace(line)
        if not isinstance(event, dict) or event.get("type") != "response.completed":
            return
        body = event["response"]
        rid = _identifier(body.get("id"))
        if (
            not rid
            or rid in self.previous
            or body.get("status") != "completed"
            or not body.get("output")
        ):
            return
        self.usage[rid] = _usage(
            body.get("usage") or {}, ("input_tokens", "output_tokens")
        )
        evidence = _answer_identity(event)
        if not evidence:
            return
        # Only a response body can name the model. Never substitute a request
        # label, an intermediate call, a header or a model's self-description.
        if self.receipts.get(rid, evidence) != evidence:
            evidence = (evidence[0], None)
        self.receipts[rid] = evidence
        self.changed.set()

    async def _consume(self):
        while line := await self.proc.stderr.readline():
            try:
                self._receive(line)
            except (
                ValueError,
                TypeError,
                AttributeError,
                KeyError,
                IndexError,
                RecursionError,
            ):
                continue

    async def close(self):
        self.proc.stdin.close()
        # Closing the pipe keeps the CLI from sending further requests when a
        # task has been stopped. Never signal any user-owned Codex process.
        try:
            await asyncio.wait_for(self.proc.wait(), 3)
        except TimeoutError:
            if self.proc.returncode is None:
                self.proc.kill()
            await self.proc.wait()
        finally:
            self.pump.cancel()
            await asyncio.gather(self.pump, return_exceptions=True)
            self.receipts.clear()

    async def _send(self, obj):
        self.proc.stdin.write(json.dumps(obj, separators=(",", ":")).encode() + b"\n")
        await self.proc.stdin.drain()

    async def _read(self):
        line = await self.proc.stdout.readline()
        _require(line, "cli_failed")
        msg = json.loads(line)
        _require(not msg.get("error"), "cli_failed")
        return msg

    async def _rpc(self, method, params):
        self.serial += 1
        await self._send({"method": method, "id": self.serial, "params": params})
        while True:
            msg = await self._read()
            _require(not ("id" in msg and "method" in msg), "inconsistent")
            if msg.get("id") == self.serial:
                return msg["result"]

    async def initialize(self):
        await self._rpc(
            "initialize",
            {
                "clientInfo": {"name": "amo_station", "version": "1.0.0"},
                "capabilities": {"experimentalApi": True},
            },
        )
        await self._send({"method": "initialized", "params": {}})
        status = await self._rpc("account/read", {"refreshToken": False})
        _require(
            (status.get("account") or {}).get("type", "").lower() == "chatgpt",
            "unavailable",
        )

    async def start(self, model, tools):
        # Repeatability checks start a fresh thread per prompt, but
        # follow-up and recovery checks must carry over genuine context.
        args = {
            "modelProvider": "openai",
            "model": model,
            "environments": [],
            "selectedCapabilityRoots": [],
            "ephemeral": True,
            "isolatedDynamicTools": True,
            "baseInstructions": _BASE,
            "developerInstructions": (
                "Use read_fixture once per turn. If it fails, tell the user. "
                "Never invent file contents."
                if tools
                else "Answer directly without tools."
            ),
            "dynamicTools": [_READ] if tools else [],
        }
        setup = await self._rpc("thread/start", args)
        _require(
            setup.get("modelProvider") == "openai" and setup.get("model") == model,
            "inconsistent",
        )
        thread = setup["thread"]
        _require(
            thread.get("ephemeral") is not False
            and thread.get("id")
            and thread["id"] != self.thread,
            "inconsistent",
        )
        self.thread = thread["id"]

    async def _tool(self, msg, turn, files, events, cancelled):
        p = msg.get("params") or {}
        _require(
            files
            and not events
            and p.get("threadId") == self.thread
            and p.get("turnId") == turn
            and msg["method"] == "item/tool/call"
            and p.get("tool") == "read_fixture",
            "inconsistent",
        )
        _require(not cancelled(), "cancelled")
        name = (p.get("arguments") or {}).get("file")
        # The argument is a dictionary key only, never passed to a path API.
        value = files.get(name) if isinstance(name, str) else None
        ok = value is not None
        events.append("completed" if ok else "failed")
        await self._send(
            {
                "id": msg["id"],
                "result": {
                    "success": ok,
                    "contentItems": [
                        {
                            "type": "inputText",
                            "text": value
                            if ok
                            else "Fixture temporarily unavailable. Wait for the next turn.",
                        }
                    ],
                },
            }
        )

    async def _finish(self, text, ids):
        def matches():
            return [k for k, (digest, _) in self.receipts.items() if digest == wanted]

        wanted = _hash(text)
        try:
            async with asyncio.timeout(3):
                while not matches() and not self.pump.done():
                    self.changed.clear()
                    await self.changed.wait()
        except TimeoutError:
            pass
        hits = matches()
        model = None
        if len(hits) == 1 and (not ids or hits[0] == next(reversed(ids))):
            model = self.receipts[hits[0]][1]
        self.previous.update(ids)
        self.previous.update(self.usage)
        source = ids if len(ids) > len(self.usage) else self.usage
        return (
            model,
            sum(t[0] for t in source.values()),
            sum(t[1] for t in source.values()),
            len(source),
        )

    async def turn(self, prompt, files, before, cancelled):
        self.previous.update(self.usage)
        self.receipts.clear()
        self.usage.clear()
        _require(not cancelled(), "cancelled")
        before()
        msg = await self._rpc(
            "turn/start",
            {
                "threadId": self.thread,
                "effort": "low",
                "input": [{"type": "text", "text": prompt, "text_elements": []}],
            },
        )
        turn = msg["turn"]["id"]
        _require(turn and turn not in self.turns, "inconsistent")
        self.turns.add(turn)
        tools = []
        answer = None
        ids = {}
        while True:
            msg = await self._read()
            p = msg.get("params") or {}
            method = msg.get("method", "")
            if "id" in msg and method:
                await self._tool(msg, turn, files, tools, cancelled)
                continue
            if p.get("threadId") != self.thread:
                continue
            if "rerout" in method.lower():
                raise ProbeError("inconsistent")
            if method == "turn/completed" and p.get("turn", {}).get("id") == turn:
                _require(p["turn"].get("status") == "completed", "cli_failed")
                break
            if p.get("turnId") != turn:
                continue
            if method == "error":
                raise ProbeError("cli_failed")
            if method == "rawResponse/completed" and (
                rid := _identifier(p.get("responseId"))
            ):
                _require(rid not in self.previous, "inconsistent")
                ids[rid] = _usage(p.get("usage") or {}, ("inputTokens", "outputTokens"))
            if method == "item/completed":
                item = p.get("item") or {}
                if (
                    item.get("type") == "agentMessage"
                    and item.get("phase") != "commentary"
                ):
                    answer = item.get("text")
                _require(
                    item.get("type")
                    not in {
                        "commandExecution",
                        "fileChange",
                        "mcpToolCall",
                        "webSearch",
                        "collabAgentToolCall",
                    },
                    "inconsistent",
                )
        _require(isinstance(answer, str) and answer.strip() and len(answer) <= 32000)
        model, inp, out, steps = await self._finish(answer, ids)
        return answer, model, tools, inp, out, steps


def _command(cli, root):
    args = [str(cli), "app-server", "--listen", "stdio://", "--log-dir", str(root)]
    for flag in probe_transport._FLAGS:
        args += ["--disable", flag]
    for value in (
        *_OPTIONS,
        'model_provider="openai"',
        'forced_login_method="chatgpt"',
        "log_dir=" + json.dumps(root.as_posix()),
        "sqlite_home=" + json.dumps(root.as_posix()),
    ):
        args += ["-c", value]
    return args


@asynccontextmanager
async def session():
    cli = probe_transport.executable(refresh=True)
    _require(cli and os.name == "nt", "unavailable")
    binary = Path(cli).resolve()
    _require(
        binary.name.lower() == "codex.exe"
        and len(binary.parents) > 3
        and binary.parents[3] == Path(os.environ["PROGRAMFILES"]) / "WindowsApps"
        and binary.parents[2].name.startswith("OpenAI.Codex_")
        and binary.parents[2].name.endswith("__2p2nqsd0c76g0"),
        "unavailable",
    )
    with tempfile.TemporaryDirectory(prefix="startrace-task-") as directory:
        root = Path(directory).resolve()
        cwd = root / "work"
        cwd.mkdir()
        env = probe_transport._env()
        env.update(
            PATH=str(binary.parent)
            + os.pathsep
            + str(Path(os.environ["SYSTEMROOT"]) / "System32"),
            TEMP=directory,
            TMP=directory,
            NO_COLOR="1",
            NO_UPDATE_NOTIFIER="1",
            RUST_LOG=_TRACE,
            LOG_FORMAT="json",
        )
        child = await asyncio.create_subprocess_exec(
            *_command(binary, root),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=2 * _MAX_LINE,
            env=env,
            cwd=cwd,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        actor = _Session(child)
        try:
            async with asyncio.timeout(75):
                await actor.initialize()
            yield actor
        finally:
            cleanup = asyncio.create_task(actor.close())
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                await cleanup
                raise
