"""Subscription-only, one-shot Codex probes, with no connection to the current chat."""

import json
import os
import subprocess
import tempfile
import threading
from contextlib import contextmanager
from time import monotonic

from .observed import locate

_FLAGS = (
    "hooks",
    "plugins",
    "apps",
    "memories",
    "shell_tool",
    "unified_exec",
    "code_mode",
    "js_repl",
    "multi_agent",
)
_ENV = {
    "PATH",
    "PATHEXT",
    "OS",
    "HOMEDRIVE",
    "HOMEPATH",
    "USERPROFILE",
    "APPDATA",
    "LOCALAPPDATA",
    "PROGRAMDATA",
    "SYSTEMDRIVE",
    "SYSTEMROOT",
    "WINDIR",
    "TMP",
    "TEMP",
    "CODEX_HOME",
    "COMSPEC",
    "HOME",
    "PROGRAMFILES",
    "PROGRAMFILES(X86)",
}
_lock = threading.Lock()
_checked = 0
_binary = None


class ProbeError(RuntimeError):
    pass


def _env():
    return {k: v for k, v in os.environ.items() if k.upper() in _ENV}


def _run(args, *, prompt=None, cwd=None, capture_receipt=False):
    env = _env()
    if capture_receipt:
        from .receipt_bridge import _TRACE

        env.update(RUST_LOG=_TRACE, LOG_FORMAT="json", NO_COLOR="1")
        root = json.dumps(os.path.abspath(cwd).replace(os.sep, "/"))
        args = [*args[:-1], "-c", "log_dir=" + root, "-c", "sqlite_home=" + root, "-"]
    try:
        return subprocess.run(
            args,
            input=prompt.encode("utf8") if prompt is not None else None,
            stdin=None if prompt is not None else subprocess.DEVNULL,
            capture_output=True,
            check=False,
            timeout=110 if prompt else 10,
            cwd=cwd,
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired:
        raise ProbeError("timeout") from None
    except OSError:
        raise ProbeError("cli_failed") from None


def executable(refresh=False):
    """Avoid silent API-key billing, custom gateways and project CLI shims."""
    global _checked, _binary
    with _lock:
        if not refresh and _checked and monotonic() - _checked < 90:
            return _binary
        _binary = None
        try:
            pair = locate() if os.name == "nt" else None
            if pair:
                result = _run([str(pair[1]), "login", "status"])
                auth = (result.stdout + result.stderr).lower()
                if (
                    result.returncode == 0
                    and b"chatgpt" in auth
                    and b"api key" not in auth
                ):
                    _binary = str(pair[1])
        except (OSError, ProbeError, KeyError):
            _binary = None
        _checked = monotonic()
        return _binary


def _parse(result):
    if result.returncode or len(result.stdout) > 2_000_000:
        raise ProbeError("cli_failed")
    answers = []
    usage = []
    try:
        for line in result.stdout.splitlines():
            if not line.strip():
                continue
            event = json.loads(line)
            kind = event["type"]
            item = event.get("item", {})
            if kind in ("error", "turn.failed") or "rerout" in kind.lower():
                raise ProbeError("inconsistent")
            if item and item.get("type") not in ("reasoning", "agent_message"):
                raise ProbeError("inconsistent")
            if kind == "item.completed" and item.get("type") == "agent_message":
                answers.append(item["text"])
            if kind == "turn.completed":
                usage.append(event.get("usage") or {})
        if (
            len(answers) != 1
            or len(usage) != 1
            or not isinstance(answers[0], str)
            or not 0 < len(answers[0]) <= 32000
        ):
            raise ProbeError("invalid_response")
        counts = tuple(usage[0].get(k) for k in ("input_tokens", "output_tokens"))
        if any(type(v) is not int or not 0 <= v <= 10**8 for v in counts):
            raise ProbeError("invalid_response")
        return answers[0], *counts
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        raise ProbeError("invalid_response") from None


@contextmanager
def subscription(model):
    cli = executable(refresh=True)
    if not cli:
        raise ProbeError("unavailable")
    with tempfile.TemporaryDirectory(prefix="startrace-") as directory:
        args = [
            cli,
            "exec",
            "--ignore-user-config",
            "--ephemeral",
            "--skip-git-repo-check",
            "--sandbox",
            "read-only",
            "-C",
            directory,
            "-m",
            model,
            "--json",
        ]
        for flag in _FLAGS:
            args += ["--disable", flag]
        for option in (
            'web_search="disabled"',
            "project_doc_max_bytes=0",
            'model_reasoning_effort="low"',
            'model_provider="openai"',
            'forced_login_method="chatgpt"',
        ):
            args += ["-c", option]
        args.append("-")

        def send(prompt):
            send.reported = None
            capture = send.capture_receipt
            result = _run(args, prompt=prompt, cwd=directory, capture_receipt=capture)
            parsed = _parse(result)
            if capture:
                from .station_session import probe_receipt

                send.reported = probe_receipt(result.stderr, parsed[0])
            return parsed

        from .same_history import protocol

        send.capture_receipt = False
        send.protocol = protocol(cli)
        yield send
