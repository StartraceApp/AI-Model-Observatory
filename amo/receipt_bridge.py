"""Opt-in diagnostic pipe for the locally installed Codex app-server.

The official executable keeps its own stdin/stdout. We never read either,
open network ports, request credentials, or forward or save diagnostic lines.
"""

import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
from collections import OrderedDict
from contextlib import ExitStack, contextmanager
from pathlib import Path
from queue import Full, Queue
from threading import Thread

from .receipt_cache import save_event
from .reply_transport import _SOURCES, _identifier, transport_metadata
from .storage import home

_TRACE = (
    "warn,tungstenite::protocol=trace,tungstenite::protocol::frame=off,"
    "codex_api::sse::responses=trace"
)
_MAX_LINE = 4 * 1024 * 1024


def event_metadata(line):
    """Read only inbound events from explicitly named native response transports."""
    if len(line) > _MAX_LINE or not any(
        k in line
        for k in (
            b"response.created",
            b"response.completed",
            b"response.output_item.done",
        )
    ):
        return None
    record = json.loads(line)
    if not isinstance(record, dict) or record.get("level") != "TRACE":
        return None
    fields = record.get("fields")
    if not isinstance(fields, dict):
        return None
    target = record.get("target")
    if target == "log":
        target = fields.get("log.target")
    prefix = _SOURCES.get(target)
    message = fields.get("message")
    if not prefix or not isinstance(message, str) or not message.startswith(prefix):
        return None
    event = json.loads(message[len(prefix) :])
    if not isinstance(event, dict):
        return None
    # Tool requests are useful for an explicitly labelled *intermediate*
    # indication, but cannot prove which model generated the terminal message.
    frame = event.get("response")
    intermediate = False
    if event.get("type") == "response.completed" and isinstance(frame, dict):
        output = frame.get("output")
        if (
            output
            and isinstance(output, list)
            and isinstance(output[-1], dict)
            and output[-1].get("type")
            in (
                "function_call",
                "custom_tool_call",
                "computer_call",
                "web_search_call",
                "file_search_call",
            )
        ):
            event = {**event, "response": {**frame, "output": [], "end_turn": False}}
            intermediate = True
    meta = transport_metadata(event)
    if meta and intermediate:
        meta["end_turn"] = False
    return meta


class Collector:
    def __init__(self, sink):
        self.sink = sink
        self.pending = OrderedDict()

    def feed(self, line):
        try:
            meta = event_metadata(line)
            if not meta:
                return
            rid = meta["id"]
            if not _identifier(rid):
                return
            pending = self.pending.setdefault(rid, {"id": rid})
            if len(self.pending) > 128:
                self.pending.popitem(last=False)
            if meta.get("routing_conflict"):
                pending["routing_conflict"] = True
            if value := meta.get("system_fingerprint"):
                if pending.get("system_fingerprint", value) != value:
                    pending["fingerprint_conflict"] = True
                pending["system_fingerprint"] = value
            for k in ("header", "model"):
                value = meta.get(k)
                if value:
                    if pending.get(k) and pending[k].casefold() != value.casefold():
                        pending["routing_conflict"] = True
                    pending[k] = value
            if meta.get("type") == "response.output_item.done":
                pending["saw_final"] = meta.get("phase") == "final_answer"
            if meta["type"] != "response.completed":
                return
            item = self.pending.pop(rid)
            if (
                item.get("model")
                and item.get("header")
                and item["model"].casefold() != item["header"].casefold()
            ):
                item["routing_conflict"] = True
            item["terminal"] = (
                meta.get("end_turn") is not False and meta.get("phase") != "commentary"
            )
            if (
                not item["terminal"]
                or item.get("routing_conflict")
                or item.get("fingerprint_conflict")
            ):
                item.pop("system_fingerprint", None)
            item["final"] = item["terminal"] and bool(
                meta.get("final") or item.pop("saw_final", False)
            )
            if any(
                item.get(k)
                for k in (
                    "header",
                    "model",
                    "routing_conflict",
                    "system_fingerprint",
                    "fingerprint_conflict",
                )
            ):
                self.sink(item)
        except (
            ValueError,
            TypeError,
            KeyError,
            OverflowError,
            RecursionError,
            AttributeError,
            Full,
        ):
            return


def consume(stream, send):
    collector = Collector(send)
    while True:
        chunk = stream.readline(_MAX_LINE + 1)
        if not chunk:
            return
        if len(chunk) > _MAX_LINE:
            while chunk and not chunk.endswith(b"\n"):
                chunk = stream.readline(_MAX_LINE + 1)
            continue
        collector.feed(chunk)
        del chunk


def _flush(queue):
    while (data := queue.get()) is not None:
        try:
            save_event(data)
        except (
            OSError,
            sqlite3.Error,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            OverflowError,
        ):
            # No logging of provider data, including for malformed or busy databases.
            pass


@contextmanager
def launch_event(nonce):
    """One ephemeral Windows event. No socket, files or message payload."""
    import ctypes
    from ctypes import wintypes

    if not re.fullmatch("[a-f0-9]{32}", nonce):
        raise ValueError("无效的启动标识。")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateEventW
    create.restype = wintypes.HANDLE
    create.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR)
    kernel.SetEvent.argtypes = (wintypes.HANDLE,)
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    handle = create(None, True, False, "Local\\AMOReceipt-" + nonce)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield kernel, handle
    finally:
        kernel.CloseHandle(handle)


def _signal_launch(nonce):
    if not nonce or os.name != "nt":
        return
    try:
        with launch_event(nonce) as (kernel, handle):
            kernel.SetEvent(handle)
    except (ValueError, OSError):
        pass


def _active_channel(root):
    # Separate, transient status event for this AMO profile. Its handle closes
    # with the bridge process. It cannot associate a response with a turn.
    return hashlib.sha256(
        ("active-v1:" + os.path.normcase(str(root))).encode()
    ).hexdigest()[:32]


def bridge_active(root):
    if os.name == "nt":
        try:
            with launch_event(_active_channel(root)) as (kernel, handle):
                return kernel.WaitForSingleObject(handle, 0) == 0
        except (OSError, ValueError):
            pass
    return False


def _mark_bridge(stack, root):
    if os.name == "nt":
        try:
            kernel, handle = stack.enter_context(launch_event(_active_channel(root)))
            kernel.SetEvent(handle)
        except (OSError, ValueError):
            pass


def _is_app_server(args):
    """The desktop may place global config flags before the subcommand."""
    if any(a in ("-h", "--help", "-V", "--version") for a in args):
        return False
    i = 0
    flags = ("-c", "--config", "--enable", "--disable")
    while i < len(args):
        flag = args[i]
        if flag in flags:
            i += 2
        elif flag.startswith(tuple(f + "=" for f in flags)):
            i += 1
        else:
            return flag == "app-server" and (
                i + 1 == len(args) or args[i + 1].startswith("-")
            )
    return False


def run(binary, args):
    """Pass the desktop's ordinary argv and protocol handles through unchanged."""
    path = Path(binary)
    if (
        not path.is_absolute()
        or path.name.lower() not in ("codex.exe", "codex")
        or not path.is_file()
    ):
        return 2
    env = os.environ.copy()
    nonce = env.pop("AMO_RECEIPT_LAUNCH", None)
    for key in ("AMO_RECEIPT_CLI", "CODEX_CLI_PATH", "CODEX_APP_SERVER_FORCE_CLI"):
        env.pop(key, None)
    command = [str(path), *args]
    if not _is_app_server(args):
        return subprocess.call(command, env=env)
    # The log level belongs only to this invocation, never the registry or the user's profile.
    env.update(LOG_FORMAT="json", RUST_LOG=_TRACE, NO_COLOR="1")
    q = Queue(maxsize=128)
    writer = Thread(target=_flush, args=(q,), daemon=True)
    writer.start()
    with subprocess.Popen(
        command,
        env=env,
        stderr=subprocess.PIPE,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ) as child:
        try:
            _signal_launch(nonce)
            with ExitStack() as stack:
                _mark_bridge(stack, home())
                consume(child.stderr, q.put_nowait)
        finally:
            try:
                q.put(None, timeout=1)
            except Full:
                pass
            writer.join(timeout=2)
        return child.wait()


def desktop_main():
    """Serve the standard desktop only if the opt-in and policy still apply.

    A non-signalled exit tells the independent Windows launcher to start the
    packaged CLI without diagnostics. Never answer on Codex's protocol stream.
    """
    args = sys.argv[2:]
    nonce = os.environ.get("AMO_RECEIPT_LAUNCH", "")
    if (
        os.name != "nt"
        or sys.argv[1:2] != ["--desktop"]
        or not re.fullmatch("[a-f0-9]{32}", nonce)
        or not _is_app_server(args)
        or "--analytics-default-enabled" not in args
        or os.environ.get("CODEX_APP_SERVER_WS_URL")
    ):
        return 2
    from .observed import readiness

    if not readiness():
        return 2
    return run(os.environ.get("AMO_RECEIPT_CLI", ""), args)


if __name__ == "__main__":
    raise SystemExit(desktop_main())
