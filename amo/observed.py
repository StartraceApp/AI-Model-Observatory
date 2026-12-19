"""One-time Windows desktop launcher, separate from opt-in receipt_setup."""

import argparse
import os
import secrets
import shutil
import subprocess
import sys
from contextlib import ExitStack
from pathlib import Path

import psutil

from .monitor_policy import ReadOnlyIndex, pause_reason
from .storage import home


def _bundled(folder):
    if not folder or not folder.is_absolute():
        return None
    folder = folder.resolve()
    exe = folder / "codex.exe"
    if not exe.is_file() or not (folder / "app.asar").is_file():
        return None
    # In the newest distributions the UI is named ChatGPT.exe. Do not
    # accidentally launch the bundled command line executable as the UI.
    for name in ("ChatGPT.exe", "Codex.exe"):
        desktop = folder.parent / name
        if desktop.is_file() and desktop.resolve() != exe.resolve():
            return desktop, exe
    return None


def locate():
    # Prefer the installed package over any executable in PATH.
    if os.name == "nt":
        powershell = (
            Path(os.environ["SystemRoot"])
            / "System32/WindowsPowerShell/v1.0/powershell.exe"
        )
        try:
            r = subprocess.run(
                [
                    str(powershell),
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    "[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); (Get-AppxPackage -Name OpenAI.Codex | Select-Object -First 1).InstallLocation",
                ],
                creationflags=subprocess.CREATE_NO_WINDOW,
                timeout=10,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            if r.returncode == 0 and r.stdout.strip():
                found = _bundled(Path(r.stdout.strip()) / "app" / "resources")
                if found:
                    return found
        except (OSError, subprocess.SubprocessError):
            pass
    # The CLI may come from npm. Only a local desktop installation with
    # its matching bundled binary and app resources is eligible.
    path = shutil.which("codex.exe")
    if path:
        return _bundled(Path(path).resolve().parent)
    return None


def is_open(executable):
    for proc in psutil.process_iter(["exe", "name"]):
        try:
            if (proc.info["name"] or "").lower() != executable.name.lower():
                continue
            current = proc.info["exe"]
            if current is None or Path(current).samefile(executable):
                return True
        except (OSError, psutil.Error):
            continue
    return False


def launch_env(parent, bridge, binary):
    env = parent.copy()
    if any(
        env.get(k)
        for k in ("CODEX_CLI_PATH", "CODEX_APP_SERVER_WS_URL", "AMO_RECEIPT_CLI")
    ):
        raise ValueError("检测到其他自定义 Codex 入口，已保留原设置。请勿叠加启动。")
    env.update(
        CODEX_CLI_PATH=str(bridge),
        AMO_RECEIPT_CLI=str(binary),
        CODEX_APP_SERVER_FORCE_CLI="1",
    )
    return env


def readiness():
    with ExitStack() as ctx:
        index = ReadOnlyIndex(ctx, home())
        return bool(
            index.db
            and index.settings["monitor_enabled"]
            and index.settings["rollouts_enabled"]
            and not pause_reason(index.settings)
        )


def run(action):
    if os.name != "nt":
        raise ValueError("此入口目前只支持本机 Windows 版 Codex。")
    pair = locate()
    if pair is None:
        raise ValueError("未找到带配套 codex.exe 的 Windows 桌面版。普通监控仍可使用。")
    desktop, cli = pair
    bridge = Path(sys.executable).resolve().parent / "amo.exe"
    if not bridge.is_file():
        raise ValueError("本机环境缺少 AMO 入口。请先运行 Install-AMO.cmd。")
    parent = os.environ.copy()
    if parent.get("CODEX_CLI_PATH"):
        from .receipt_setup import _owned, _root

        if _owned(_root(), parent["CODEX_CLI_PATH"]):
            print("本账户已使用星鉴入口。日常可直接从原图标启动。")
            # Strip it only in this opt-in, one-off process to prevent nesting.
            parent.pop("CODEX_CLI_PATH")
    env = launch_env(parent, bridge, cli)
    active = is_open(desktop)
    enabled = readiness()
    print("桌面程序", desktop.name, "  已运行" if active else "  未运行")
    print("AMO 监测和回执开关", "已开启" if enabled else "未就绪")
    # Avoid starting an app server or hitting the network for compatibility checks.
    check = subprocess.run(
        [str(bridge), "--version"],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=15,
        creationflags=subprocess.CREATE_NO_WINDOW,
        check=False,
    )
    if check.returncode or b"codex" not in check.stdout.lower():
        raise ValueError("入口未能验证官方 CLI，未启动客户端。")
    print("官方 CLI 入口自检通过。")
    if action == "check":
        return 0
    if not enabled:
        raise ValueError(
            "请先在 AMO 开启监控、回复特征和灰测识别，并关闭原文与语义向量保存。"
        )
    if active:
        raise ValueError(
            "请保存工作并完全退出桌面端后，再从此入口启动。不会结束现有会话。"
        )
    print(
        "此入口仅对这次启动生效。诊断流可能包含对话内容，AMO 只在内存提取回执，"
        "不保存或转发报文。按普通方式重新启动可退出此模式。"
    )
    if input("本次开启回执采集并启动桌面端？ [Y/N] ").strip().lower() != "y":
        return 0
    from .cli import start
    from .codex_hook import Conflict, manage
    from .receipt_bridge import launch_event
    from .storage import Store

    start(Store())
    try:
        if manage(stop=True) == "absent" and manage() in ("installed", "existing"):
            print(
                "可选功能：在带 AMO 链接的回复结束后，用 Codex 警告栏显示终稿型号。"
                "会为当前用户注册 Stop 钩子，需在 Codex 审核。"
            )
            if input("是否安装终稿提示？ [Y/N] ").strip().lower() == "y":
                manage("install", stop=True)
                print("请在 Codex 的 Hooks 设置中审核“AMO · 终稿回执”。")
    except (Conflict, ValueError, OSError, subprocess.SubprocessError):
        print("未更改钩子。可用 Codex-Hook.cmd 核对状态，详情页仍可接收回执。")
    if is_open(desktop):
        raise ValueError("已有桌面实例启动，未替换运行中的程序。")
    nonce = secrets.token_hex(16)
    env["AMO_RECEIPT_LAUNCH"] = nonce
    with launch_event(nonce) as (kernel, handle):
        subprocess.Popen(
            [str(desktop)],
            cwd=desktop.parent,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        print("正在等待 Codex 接入。请在桌面端打开 Codex 工作区。", flush=True)
        if kernel.WaitForSingleObject(handle, 25000) != 0:
            raise ValueError(
                "25 秒内未确认入口接入。普通监控仍可用，请检查客户端版本和启动方式。"
            )
    print("回执入口已接入。可继续原会话，回复完成后在详情中核对型号。")
    return 0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "action", choices=("check", "launch"), nargs="?", default="check"
    )
    try:
        return run(parser.parse_args().action)
    except (OSError, ValueError, subprocess.SubprocessError, EOFError) as exc:
        print(
            str(exc)
            if isinstance(exc, ValueError)
            else "未能打开诊断入口。正常启动入口未改动。"
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
