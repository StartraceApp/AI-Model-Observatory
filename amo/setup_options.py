"""Explicit local setup for individual integrations or the monitoring preset."""

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from threading import Lock
from typing import Literal

from fastapi import HTTPException, Request
from pydantic import BaseModel, ConfigDict, StrictBool

from . import codex_hook, probe_queue, receipt_setup, recovery
from .storage import Store, home

ROOT = Path(__file__).resolve().parents[1]
OPTIONS = {
    "startup": "登录 Windows 自动启动星鉴",
    "notifications": "注册 Windows 通知",
    "receipts": "用普通图标接收 Codex 回执",
    "hook": "在回复旁显示指标链接",
    "terminal": "在终稿后提示型号",
}
# Do not expand this from DEFAULTS. Remote calls, raw storage, import, branches,
# update preferences and data retention are never part of the local preset.
RECOMMENDED = {
    "monitor_enabled": True,
    "recovery_enabled": True,
    "capture_enabled": True,
    "codex_enabled": True,
    "features_enabled": True,
    "receipts_enabled": True,
    "rollouts_enabled": True,
    "inference_enabled": True,
    "probe_context_enabled": True,
    "drift_enabled": True,
    "reminders_enabled": True,
    "desktop_reminders": True,
    "reply_reminders": True,
    "save_raw": False,
    "store_vectors": False,
}
_lock = Lock()
_errors = (
    OSError,
    KeyError,
    ValueError,
    RecursionError,
    subprocess.SubprocessError,
    receipt_setup.SetupError,
    codex_hook.Conflict,
)


class ComponentChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    component: Literal["startup", "notifications", "receipts", "hook", "terminal"]
    enabled: StrictBool
    confirm: StrictBool


class HookReview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm: StrictBool


class RecommendedSetup(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm: StrictBool
    stop_storage: StrictBool = False
    resume_retests: StrictBool = False


def _supported():
    if os.name != "nt":
        return False
    # Never install a user hook or startup entry for a different checkout.
    scripts = ROOT / ".venv" / "Scripts"
    python = Path(sys.executable)
    return (
        python.name.lower() in ("python.exe", "pythonw.exe")
        and python.parent == scripts
        and (scripts / "python.exe").is_file()
    )


def _shell(action="Status", component="All"):
    """The audited helper knows who owns each shortcut and registry entry."""
    powershell = (
        Path(os.environ["SystemRoot"])
        / "System32/WindowsPowerShell/v1.0/powershell.exe"
    )
    script = ROOT / "scripts" / "windows-autostart.ps1"
    if not powershell.is_absolute() or script.resolve() != script:
        raise ValueError("Invalid Windows integration path")
    result = subprocess.run(
        [
            str(powershell),
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(script),
            "-Action",
            action,
            "-Component",
            component,
        ],
        cwd=ROOT,
        check=True,
        # A cold Windows shell hand-off can take longer than three seconds.
        # Leave four seconds of the prompt hook's ten for the hook itself.
        timeout=6 if action == "Start" else 25,
        creationflags=subprocess.CREATE_NO_WINDOW,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    values = json.loads(result.stdout)
    if action == "Start":
        if component != "Startup" or values != {
            "Startup": "installed",
            "request": "submitted",
        }:
            raise ValueError("Invalid startup response")
        return {"startup": "installed"}
    if not isinstance(values, dict) or values.get("staged") is not False:
        raise ValueError("Invalid setup response")
    states = {}
    for key in ("Startup", "Notifications") if component == "All" else (component,):
        parts = [values[key]]
        if key == "Notifications":
            parts.append(values["AUMID"])
        if any(p not in ("installed", "absent", "conflict") for p in parts):
            raise ValueError("Invalid shortcut status")
        states[key.lower()] = (
            "conflict"
            if "conflict" in parts
            else "repair"
            if len(set(parts)) > 1
            else parts[0]
        )
    return states


def _component(name, enabled=None):
    if name in ("startup", "notifications"):
        return _shell(
            "Status" if enabled is None else "Enable" if enabled else "Disable",
            name.title(),
        )[name]
    if name == "receipts":
        state = receipt_setup.configure(
            "status" if enabled is None else "enable" if enabled else "disable",
            receipt_setup.WindowsEnvironment(),
            receipt_setup._root(),
            repair=enabled is True,
        )
    elif name in ("hook", "terminal"):
        state = codex_hook.manage(
            "status" if enabled is None else "install" if enabled else "uninstall",
            stop=name == "terminal",
        )
    else:
        raise ValueError("Unknown Windows integration")
    # Legacy command pairs are usable but deliberately read-only in codex_hook.
    return {"enabled": "installed", "removed": "absent", "existing": "legacy"}.get(
        state, state
    )


def _state(store):
    info = dict.fromkeys(OPTIONS, "unavailable")
    info.update(
        windows=os.name == "nt",
        supported=_supported(),
        connection="unattached",
        supervised=False,
    )
    if not info["supported"]:
        return info
    with store.db() as db:
        info["auto_retest"] = probe_queue.options(db)["auto"]
    record = recovery.registered(store.root)
    worker = record.get("worker") if record else None
    info["supervised"] = isinstance(worker, list) and worker[:1] == [os.getpid()]
    try:
        info.update(_shell())
    except _errors:
        pass
    for name in ("hook", "terminal", "receipts"):
        try:
            info[name] = _component(name)
        except (codex_hook.Conflict, json.JSONDecodeError):
            info[name] = "conflict"
        except _errors:
            pass
    try:
        info["connection"] = receipt_setup.connection_state(store.root) or "unattached"
    except _errors:
        pass
    return info


def _supervise(store):
    from . import cli

    if os.name != "nt" or store.root != home():
        return
    with recovery.lifecycle(store.root):
        worker = cli.managed()
        if worker and worker.pid == os.getpid():
            recovery.attach(store.root, worker)


def _recommended(store, body):
    from .background import configure

    before = _state(store)
    with store.db(True) as db:
        old = store.settings(db)
        if (old["save_raw"] or old["store_vectors"]) and not body.stop_storage:
            raise HTTPException(409, "请先核对原文和语义向量的保存方式。")
        if probe_queue.options(db)["auto"] and not body.resume_retests:
            raise HTTPException(409, "请先核对已授权的自动复测。")
        updates = {k: v for k, v in RECOMMENDED.items() if old[k] != v}
        if updates:
            configure(db, updates)

    # A conflict in one Windows integration must not prevent independent work.
    issues = {}
    for name in OPTIONS:
        if before[name] in ("absent", "repair"):
            try:
                _component(name, True)
            except receipt_setup.SetupError as exc:
                # These are the same operator-facing messages used for single changes.
                issues[name] = str(exc)
            except PermissionError:
                issues[name] = "系统拒绝访问。请检查本机权限或联系设备管理员。"
            except subprocess.TimeoutExpired:
                issues[name] = "启动检查超时，请在「启动与接入」核对。"
            except _errors:
                issues[name] = "未能完成设置，请在「启动与接入」检查此项。"
    if not before["supervised"]:
        try:
            _supervise(store)
        except (OSError, SystemExit, ValueError):
            pass
    after = _state(store)
    with store.db() as db:
        settings = store.settings(db)
    return {
        "settings": settings,
        "setup": after,
        "issues": issues,
        "changed": [
            k for k in OPTIONS if after[k] == "installed" and before[k] != "installed"
        ],
    }


def register_setup(app, store, origin):
    """Use create_app's local host, dashboard pairing and extension restrictions."""

    @app.get("/api/setup/options")
    def get_setup():
        return _state(store)

    def require_local(request, confirm):
        if (
            not confirm
            or request.headers.get("origin") != origin
            or not request.client
            or request.client.host != "127.0.0.1"
        ):
            raise HTTPException(403, "请在本机设置页确认此项操作。")
        if not _supported():
            raise HTTPException(409, "仅支持当前 Windows 安装目录。")

    @app.post("/api/setup/hook-review")
    def check_hook_review(request: Request, body: HookReview):
        from .hook_review import review

        require_local(request, body.confirm)
        with _lock:
            return review(store)

    @app.post("/api/setup/recommended")
    def enable_setup(request: Request, body: RecommendedSetup):
        require_local(request, body.confirm)
        with _lock:
            return _recommended(store, body)

    @app.post("/api/setup/options")
    def set_setup(request: Request, body: ComponentChange):
        require_local(request, body.confirm)
        with _lock:
            try:
                state = _component(body.component, body.enabled)
            except receipt_setup.SetupError as exc:
                raise HTTPException(409, str(exc)) from None
            except _errors:
                # System errors can include file contents, command lines or user paths.
                raise HTTPException(
                    409, "操作未完成，请检查安装目录、权限或配置冲突。"
                ) from None
            if state != ("installed" if body.enabled else "absent"):
                raise HTTPException(409, "检测到其他配置或文件变动，请刷新后核对。")
            return _state(store)


def _open_panel(store, *, review_hooks=False):
    from . import cli

    cli.start(store)
    cli.open_panel(store, review_hooks=review_hooks)


def first_run():
    """Offer the local preset once. Upgrades never re-enable an opted-out feature."""
    if not _supported():
        print("请使用本目录的 Windows 安装程序。")
        return 1
    root = home()
    if (root / "amo.sqlite3").exists():
        print("已保留现有监控偏好、授权和 Windows 设置。可在「数据与设置」中单独调整。")
        return 0
    store = Store(root)
    print("推荐配置仅作用于当前用户。日常评分在本机完成，不自动发题或调用收费 API。")
    print("· 监控之后的 Codex 主会话，保存特征与型号，不保存原文或语义向量。")
    print("· 登录 Windows 时启动星鉴，允许异常恢复，注册桌面通知和开始菜单入口。")
    print(
        "· 将用户变量 CODEX_CLI_PATH 设为本机启动器，其他使用该变量的程序也会受影响。"
    )
    print("  桌面诊断流可能含对话内容，仅在内存处理，保留型号、服务端指纹和关联摘要。")
    print(
        "· 在当前用户的 hooks.json 添加回复指标链接和终稿型号，可在本机分析最终答复。需要在 Codex 审核。"
    )
    try:
        accepted = input(
            "输入 Y 启用并打开星鉴，直接回车仅安装。稍后均可在设置中调整。 "
        ).strip()
    except EOFError:
        accepted = ""
    if accepted.lower() != "y":
        print("已仅安装，未开启监控或更改系统设置。")
        return 0
    from .background import configure

    with store.db(True) as db:
        # If another installer or the dashboard wrote preferences during the
        # prompt, respect those choices instead of applying a stale preset.
        if db.execute("SELECT 1 FROM settings WHERE name != 'salt' LIMIT 1").fetchone():
            print("检测到设置已更改，已保留用户选择。")
            return 0
        configure(db, RECOMMENDED)
    print("已启用本机监控。")
    review_hooks = False
    for name, label in OPTIONS.items():
        try:
            new_hook = name in ("hook", "terminal") and _component(name) == "absent"
            state = _component(name, True)
        except _errors:
            state = "unavailable"
        if state == "legacy":
            print(label, "· 已有旧版配置，已保留。请在 Codex 核对审核状态。")
        elif state != "installed":
            print(label, "· 未完成，请在「数据与设置」核对。")
        elif name == "receipts":
            print("原图标回执已配置。请完全退出 Codex（包括托盘）后重新打开。")
        elif name in ("hook", "terminal"):
            review_hooks |= new_hook
            print(
                "请在 Codex 的 Hooks 或 /hooks 中审核星鉴的",
                "Stop" if name == "terminal" else "UserPromptSubmit",
            )
        else:
            print(label, "· 已启用")
    try:
        _open_panel(store, review_hooks=review_hooks)
    except (OSError, sqlite3.Error, SystemExit):
        print("未能自动打开星鉴，请稍后双击 Start.cmd。")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(first_run())
    except (OSError, ValueError, sqlite3.Error):
        print("无法完成首次设置。请检查本机数据目录和权限。")
        raise SystemExit(1) from None
