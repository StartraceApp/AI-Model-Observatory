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
    "same_name_change": "同一型号的固定题表现有变化",
    "digital_preference_change": "两次数字测试最像的模型不同",
    "digital_retest_mismatch": "数字复测与请求型号不符",
    "suspected_routing_change": "行为证据达到疑似路由变化阈值",
    "reported_reroute": "客户端报告了模型重路由",
    "reported_switch": "客户端报告的模型标识发生变化",
    "backend_fingerprint_change": "同一型号的后端指纹发生变化",
    "reported_mismatch": "服务端报告与请求或配置不符",
    "response_mismatch": "响应体标识与请求或配置不符",
    "suspected_fingerprint_mismatch": "连续回复的指纹偏向其他型号（推测）",
    "fingerprint_trend": "多轮指纹偏离，建议核对",
    "reported_fingerprint_trend": "回报与多轮指纹有差异",
    "gray_model_observed": "首次观察到灰测型号",
    "gray_catalog_added": "本机模型目录新增灰测标记",
    "gray_catalog_released": "本机模型目录显示灰测转正式",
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
    if kind == "digital_retest_mismatch":
        requested = _model(evidence.get("requested"))
        lead = _model(evidence.get("current_lead"))
        return f"请求 {requested}，三道数字题更像 {lead}。复测是独立请求，不能证明原回复换模。"
    if kind == "digital_preference_change":
        before = _model(evidence.get("prior_lead"))
        after = _model(evidence.get("current_lead"))
        return (
            f"上次更像 {before}，这次更像 {after}。仅反映数字题表现，不能确认聊天换模。"
        )
    if kind == "backend_fingerprint_change":
        action = "回到了之前见过的值" if evidence.get("returning") else "发生了变化"
        return f"{_model(evidence.get('model'))} 的后端指纹{action}。仅凭这一点无法确认换模或降级。"
    if kind == "gray_catalog_added":
        return f"本机目录已将 {_model(evidence.get('model'))} 标为灰测。"
    if kind == "gray_catalog_released":
        return f"本机目录已将 {_model(evidence.get('model'))} 从灰测标为正式。"
    basis = "请求" if evidence.get("basis") == "requested" else "配置"
    if kind == "reported_mismatch":
        return (
            f"{basis} {_model(evidence.get('requested'))}，"
            f"服务端报告 {_model(evidence.get('reported'))}。"
        )
    if kind == "response_mismatch":
        return (
            f"{basis} {_model(evidence.get('requested'))}，"
            f"响应体标识 {_model(evidence.get('response_model'))}。"
        )
    if kind == "reported_fingerprint_trend":
        return (
            f"最终响应体回报 {_model(evidence.get('requested'))}。"
            f"最近 {_count(evidence.get('reference_n'))} 轮中有 {_count(evidence.get('support_n'))} 轮"
            f"的回复特征偏向 {_model(evidence.get('candidate'))}。"
            "仅供核对，无法据此判断实际路由。"
        )
    if kind == "fingerprint_trend":
        return (
            f"{basis} {_model(evidence.get('requested'))}，"
            f"最近 {_count(evidence.get('reference_n'))} 轮中有 {_count(evidence.get('support_n'))} 轮"
            f"的回复特征偏向 {_model(evidence.get('candidate'))}。"
            "缺少最终回报，仅供核对。"
        )
    if kind == "suspected_fingerprint_mismatch":
        return (
            f"{basis} {_model(evidence.get('requested'))}，"
            f"连续 {_count(evidence.get('support_n'))} 条更像 {_model(evidence.get('candidate'))}。"
            "仅据回复特征推测，尚无服务端确认。"
        )
    if kind == "gray_model_observed":
        basis = {
            "reported": "服务端报告",
            "response_body": "响应体",
            "requested": "请求",
            "configured": "配置",
        }.get(
            evidence.get("basis") if isinstance(evidence.get("basis"), str) else "",
            "本轮",
        )
        return f"{basis}型号 {_model(evidence.get('model'))} 带有明确灰测标记。"
    if kind == "same_name_change":
        if evidence.get("risk") == "early":
            return f"{_model(evidence.get('model'))} 连续两份固定题答卷都偏向另一组指纹。请核对整组结果，尚不能确认换模。"
        return f"{_model(evidence.get('model'))} 的答题偏好与历史参照不同。可能是版本或路由变化，建议复测。"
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
    if (
        mode in ("Validate", "ValidateDesktop")
        and response.returncode == 0
        and code == "valid"
    ):
        return code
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
