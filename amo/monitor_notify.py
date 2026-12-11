"""Submit typed AMO evidence to Windows' desktop toast API."""

import hashlib
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from threading import Lock
from xml.etree import ElementTree as ET

HELPER = Path(__file__).with_name("windows_toast.ps1")
_TITLES = {
    "difference_observed": "同配置回复的周分布出现差异",
    "suspected_routing_change": "行为证据达到疑似路由变化阈值",
    "reported_reroute": "客户端报告了模型重路由",
    "reported_switch": "客户端报告的模型标识发生变化",
}
_PROBE_SECONDS = 30
_lock = Lock()
_probe = None
_errors = {}


def _port():
    try:
        value = int(os.environ.get("AMO_PORT", "18765"))
    except ValueError:
        value = 0
    if not 1 <= value <= 65535:
        raise ValueError("invalid_local_port")
    return value


def _count(value):
    return str(value) if type(value) is int and 0 <= value <= 10**12 else "未知"


def _significance(value):
    if type(value) in (int, float) and 0 <= value <= 1e12:
        return f"{value:.3g}"
    return "未知"


def _model(value):
    if (
        isinstance(value, str)
        and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.+-]{0,63}", value)
        and not re.match(
            r"(?:sk-|gh[pousr]_|github_pat_|AKIA|eyJ)", value, re.IGNORECASE
        )
    ):
        return value
    return "未显示"


def _body(kind, evidence):
    if kind == "difference_observed":
        return f"{_count(evidence.get('flagged_groups'))} / {_count(evidence.get('tested_groups'))} 个同配置组达到周检验阈值。"
    if kind == "suspected_routing_change":
        return (
            f"序贯证据 {_significance(evidence.get('e_value'))}，阈值 {_significance(evidence.get('threshold'))}。"
            f"参考样本 {_count(evidence.get('reference_n'))}，支持样本 {_count(evidence.get('support_n'))}。"
        )
    if kind == "reported_reroute":
        detail = ""
        if evidence.get("from_model") and evidence.get("to_model"):
            detail = (
                f"{_model(evidence['from_model'])} → {_model(evidence['to_model'])}。"
            )
        count = _count(evidence.get("reroute_count"))
        return detail + (
            f"本轮可见重路由事件 {count} 次。"
            if count != "未知"
            else "客户端已报告重路由。"
        )
    return (
        f"{_model(evidence.get('from_model'))} → {_model(evidence.get('to_model'))}。"
    )


def _xml(title, body):
    url = f"http://127.0.0.1:{_port()}/#codex-monitor"
    toast = ET.Element("toast", {"activationType": "protocol", "launch": url})
    binding = ET.SubElement(
        ET.SubElement(toast, "visual"), "binding", {"template": "ToastGeneric"}
    )
    for value in (title, body):
        ET.SubElement(binding, "text").text = value
    ET.SubElement(
        ET.SubElement(toast, "actions"),
        "action",
        {"content": "查看本机证据", "activationType": "protocol", "arguments": url},
    )
    return ET.tostring(toast, encoding="utf-8")


def _native(mode, xml=None, tag=None):
    executable = (
        Path(os.environ.get("SystemRoot", r"C:\Windows"))
        / "System32/WindowsPowerShell/v1.0/powershell.exe"
    )
    try:
        response = subprocess.run(
            [
                str(executable),
                "-NoLogo",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(HELPER),
                "-Mode",
                mode,
                *(["-Tag", tag] if tag is not None else []),
            ],
            input=xml if xml is not None else b"",
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            timeout=20 if mode == "Send" else 12,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return "notification_timeout"
    except OSError:
        return "windows_notification_error"
    code = response.stdout.strip().decode("ascii", errors="ignore")
    allowed = {
        "available",
        "submitted",
        "desktop_available",
        "desktop_shown",
        "desktop_session_unavailable",
        "quiet_mode",
        "quiet_status_unavailable",
        "not_registered",
        "registration_conflict",
        "notifications_disabled",
        "windows_notification_error",
    }
    return (
        code
        if response.returncode == 0 and code in allowed
        else "windows_notification_error"
    )


def _windows():
    return sys.platform == "win32"


def delivery_status(root):
    """Report native availability and the last local submission error."""
    global _probe
    if not _windows():
        return {
            "mode": "dashboard",
            "available": False,
            "last_error": "unsupported_platform",
        }
    try:
        _port()
    except ValueError:
        return {
            "mode": "dashboard",
            "available": False,
            "last_error": "invalid_local_port",
        }
    with _lock:
        current = time.monotonic()
        if _probe is None or current >= _probe[0]:
            _probe = (current + _PROBE_SECONDS, _native("Probe"))
        code = _probe[1]
        available = code in {"available", "desktop_available"}
        return {
            "mode": {
                "available": "windows_toast",
                "desktop_available": "windows_desktop",
            }.get(code, "dashboard"),
            "available": available,
            "last_error": _errors.get(Path(root)) if available else code,
        }


def notify(alert, root):
    """Confirm a WinRT submission or a displayed no-activate desktop reminder."""
    global _probe
    if not _windows():
        return {"delivered": False, "error": "unsupported_platform"}
    key = Path(root)
    kind = alert.get("kind") if isinstance(alert, dict) else None
    if (
        not isinstance(kind, str)
        or kind not in _TITLES
        or not isinstance(alert.get("evidence"), dict)
    ):
        error = "invalid_alert"
    else:
        try:
            xml = _xml(_TITLES[kind], _body(kind, alert["evidence"]))
        except ValueError:
            error = "invalid_local_port"
        else:
            uid = alert.get("id")
            tag = (
                hashlib.sha256(uid.encode()).hexdigest()[:16]
                if isinstance(uid, str) and 0 < len(uid) <= 256
                else None
            )
            code = _native("Send", xml, tag)
            error = None if code in {"submitted", "desktop_shown"} else code
    with _lock:
        _errors[key] = error
        _probe = None
    return {"delivered": error is None, "error": error}
