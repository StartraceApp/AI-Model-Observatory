"""Opt-in Windows integration for Codex's existing desktop shortcuts.

Does not change the desktop installation, proxy, global log level or machine
settings. Only the current user's previously absent CODEX_CLI_PATH is managed.
"""

import argparse
import ctypes
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

KEY = "CODEX_CLI_PATH"
OTHER = ("CODEX_APP_SERVER_WS_URL", "AMO_RECEIPT_CLI", "CODEX_APP_RUNTIME_CLI_PATH")
OWNER = "AMO.DesktopReceipt.1"
APP = "Startrace.exe"
SOURCE = Path(__file__).with_name("receipt_launcher.cs")


class SetupError(Exception):
    pass


def _root():
    base = Path(os.environ["LOCALAPPDATA"])
    if not base.is_absolute() or not base.is_dir():
        raise SetupError("未识别当前用户的应用数据目录。")
    return base / "AMO" / "DesktopReceipt"


class WindowsEnvironment:
    def read(self, key=KEY, *, machine=False):
        import winreg

        hive = winreg.HKEY_LOCAL_MACHINE if machine else winreg.HKEY_CURRENT_USER
        sub = (
            r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"
            if machine
            else "Environment"
        )
        try:
            with winreg.OpenKey(hive, sub) as handle:
                value, kind = winreg.QueryValueEx(handle, key)
                # Existing values of any other type are never ours.
                return value if kind == winreg.REG_SZ else ""
        except FileNotFoundError:
            return None

    def replace(self, before, after):
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            "Environment",
            0,
            winreg.KEY_SET_VALUE | winreg.KEY_QUERY_VALUE,
        ) as handle:
            if self.read() != before:
                raise SetupError("用户入口已变化。请重新检查。")
            if after is None:
                winreg.DeleteValue(handle, KEY)
            else:
                winreg.SetValueEx(handle, KEY, 0, winreg.REG_SZ, after)
        # Broadcast only an environment-change notification; running clients
        # keep their own environment until the next complete launch.
        ctypes.windll.user32.SendMessageTimeoutW(
            0xFFFF, 0x001A, 0, ctypes.c_wchar_p("Environment"), 2, 500, None
        )


def _ordinary(path):
    return (
        path.is_file()
        and not path.is_symlink()
        and not path.is_junction()
        and path.stat().st_nlink == 1
    )


def _check_folders(root):
    for folder in (root.parent, root):
        if (
            folder.is_symlink()
            or folder.is_junction()
            or (folder.exists() and not folder.is_dir())
        ):
            raise SetupError("本机回执目录存在链接或冲突，已保留原设置。")


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _owned(root, value):
    if not value:
        return False
    path = Path(value)
    entry = path.parent
    if (
        path.name != APP
        or entry.parent != root
        or not re.fullmatch("v1-[a-z0-9_]{8}", entry.name)
        or entry.is_symlink()
        or entry.is_junction()
    ):
        return False
    marker = entry / "owner.json"
    if not _ordinary(marker) or marker.stat().st_size > 1024:
        return False
    try:
        data = json.loads(marker.read_bytes())
        return data.get("owner") == OWNER and data.get("directory") == entry.name
    except (ValueError, AttributeError):
        return False


def _is_enabled(path):
    marker = path.with_name("enabled")
    if not _ordinary(path) or not _ordinary(marker) or path.stat().st_size > 1048576:
        return False
    data = json.loads(path.with_name("owner.json").read_bytes())
    return data.get("sha256") == _sha(path)


def _verify(binary):
    info = subprocess.run(
        [str(binary), "--version"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=12,
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if info.returncode or not re.fullmatch(
        rb"codex-cli [0-9]+\.[0-9]+\.[0-9]+[\w.+-]*", info.stdout.strip()
    ):
        raise SetupError("未验证到配套的官方 CLI。普通启动方式保持不变。")
    return info.stdout.strip()


def _build(folder):
    """Build from audited source, never PATH or a downloaded executable."""
    compiler = (
        Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    )
    if not compiler.is_file():
        raise SetupError("系统缺少 .NET Framework 编译器，可使用单次入口。")
    python = Path(sys.executable).resolve()
    if python.name.lower() == "pythonw.exe":
        # A service launched at login uses pythonw, but the receipt bridge
        # requires the sibling console interpreter to consume its pipes.
        python = python.with_name("python.exe")
    if python.name.lower() != "python.exe" or not python.is_file():
        raise SetupError("请使用已安装的项目解释器。")
    target = folder / APP
    source = SOURCE.read_text(encoding="utf8").replace(
        "__STARTRACE_INTERPRETER__", str(python).replace('"', '""')
    )
    with tempfile.TemporaryDirectory(dir=folder) as work:
        code = Path(work) / "launcher.cs"
        code.write_text(source, encoding="utf-8-sig")
        process = subprocess.run(
            [
                str(compiler),
                "/noconfig",
                "/nologo",
                "/target:exe",
                "/r:System.dll",
                "/optimize+",
                "/out:" + str(target),
                str(code),
            ],
            cwd=work,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=30,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if process.returncode or not _ordinary(target):
            raise SetupError("无法构建本地启动程序，可使用单次入口。")
    return target


def _prepare(folder):
    from .observed import locate

    pair = locate()
    if not pair:
        raise SetupError("未找到受支持的本机 Windows 桌面版。")
    expected = _verify(pair[1])
    binary = _build(folder)
    if expected != _verify(binary):
        raise SetupError("官方程序和新入口的版本不一致。")
    return binary


def _foreign(env):
    return (
        env.read(machine=True) is not None
        or any(
            env.read(name, machine=m) is not None
            for name in OTHER
            for m in (True, False)
        )
        # Codex normally exports its own packaged runtime path to child shells.
        # Only a persistent user or machine override of that default conflicts.
        or any(
            os.environ.get(name)
            for name in ("CODEX_APP_SERVER_WS_URL", "AMO_RECEIPT_CLI")
        )
    )


def configure(action, env, root, *, repair=False):
    """The environment adapter can be replaced by an in-memory test registry."""
    _check_folders(root)
    value = env.read()
    owned = _owned(root, value)
    if action == "disable":
        if value is None:
            return "absent"
        if not owned:
            return "conflict"
        # Ignore stale copies of the environment while Explorer catches up.
        marker = Path(value).with_name("enabled")
        env.replace(value, None)
        if _ordinary(marker):
            marker.unlink()
        return "removed"
    if action not in ("status", "enable"):
        raise ValueError("Unknown action")
    if value is not None:
        if not owned:
            return "conflict"
        if _is_enabled(Path(value)):
            return "enabled"
        if action != "enable" or not repair:
            return "repair"
    if _foreign(env) or (os.environ.get(KEY) and not _owned(root, os.environ[KEY])):
        return "conflict"
    if action == "status":
        return "absent"
    root.mkdir(parents=True, exist_ok=True)
    _check_folders(root)
    folder = Path(tempfile.mkdtemp(prefix="v1-", dir=root))
    binary = _prepare(folder)
    data = {"owner": OWNER, "directory": folder.name, "sha256": _sha(binary)}
    with (folder / "owner.json").open("x", encoding="utf8") as f:
        json.dump(data, f)
    if _foreign(env) or env.read() != value or (owned and not _owned(root, value)):
        return "conflict"
    (folder / "enabled").touch(exist_ok=False)
    # For an explicitly requested repair, validate the new launcher first.
    # The previous registration remains untouched if preparation fails.
    env.replace(value, str(binary))
    if owned:
        marker = Path(value).with_name("enabled")
        if _ordinary(marker):
            marker.unlink()
    return "enabled"


LABELS = {
    "absent": "未接入普通图标。可继续使用原有监控和单次回执入口。",
    "enabled": "已为当前账户配置普通图标。请保存后完全退出 Codex，包括托盘，再用原图标打开。若仍未接入，请重新登录 Windows。",
    "removed": "已撤销本项目设置。完全退出再重开 Codex 即恢复普通启动。",
    "conflict": "检测到其他启动设置，已保留原值。不要叠加使用。",
    "repair": "本项目的入口文件缺失或已变化。请先撤销，再重新启用。",
}


def connection_state(profile):
    """Describe startup only. Never treat a live launcher as a model receipt."""
    if os.name != "nt":
        return None
    from .receipt_bridge import bridge_active

    if bridge_active(profile):
        return "listening"
    try:
        import psutil

        root = _root()
        _check_folders(root)
        value = WindowsEnvironment().read()
        if not _owned(root, value):
            return "unattached"
        binary = Path(value)
        if not _is_enabled(binary):
            return "repair"
        configured = binary.with_name("enabled").stat().st_mtime
        # Avoid reading other processes' arguments or environment. Compare
        # the running packaged launcher with the local registration timestamp.
        for app in psutil.process_iter(["name"]):
            if (app.info["name"] or "").casefold() not in ("chatgpt.exe", "codex.exe"):
                continue
            try:
                path = Path(app.exe())
                if (
                    path.parent.name.casefold() == "app"
                    and path.parent.parent.name.casefold().startswith("openai.codex_")
                    and app.create_time() < configured
                ):
                    return "restart"
            except (psutil.Error, OSError, ValueError):
                continue
    except (KeyError, ValueError, SetupError, OSError, psutil.Error):
        pass
    return "unattached"


def _status_label(state):
    if state != "enabled":
        return LABELS[state]
    from .storage import home

    return {
        "listening": "星鉴已接入桌面回执。每条记录仍须核对响应 ID。",
        "restart": "已配置普通图标。桌面端启动早于回执设置。请保存后完全退出 Codex，包括托盘，再用原图标打开。",
        "unattached": "已配置普通图标，未检测到回执进程。请确认监控已开启并用原图标重开 Codex。若仍未接入，请重新登录 Windows。",
        "repair": LABELS["repair"],
    }.get(connection_state(home()), LABELS[state])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "action",
        choices=("status", "check", "enable", "disable", "menu"),
        nargs="?",
        default="status",
    )
    action = parser.parse_args().action
    if os.name != "nt":
        print("普通图标接入仅支持 Windows 桌面版。")
        return 1
    try:
        if action == "check":
            with tempfile.TemporaryDirectory() as temp:
                _prepare(Path(temp))
            print("已验证原版 CLI 直通。未设置用户环境。")
            return 0
        env = WindowsEnvironment()
        root = _root()
        if action == "menu":
            state = configure("status", env, root)
            print(_status_label(state))
            if state == "conflict":
                return 1
            print(
                "仅修改当前用户的 CODEX_CLI_PATH，其他读取该变量的程序也会使用本机启动器。"
            )
            print(
                "监控开启时，桌面回执通过内存诊断流读取，可能包含会话内容。星鉴只保存型号、服务端指纹和关联摘要。"
            )
            print("在聊天里显示终稿型号还需用 Codex-Hook.cmd 输入 T，并在 Codex 审核。")
            answer = input("Y 启用普通图标，R 撤销，回车保留原状。").strip().lower()
            if answer not in ("y", "r"):
                return 0
            action = "enable" if answer == "y" else "disable"
        result = configure(action, env, root)
        print(_status_label(result) if action == "status" else LABELS[result])
        return int(result in ("conflict", "repair"))
    except SetupError as exc:
        print(str(exc))
    except (OSError, KeyError, ValueError, subprocess.SubprocessError, EOFError):
        print("未完成操作。请运行状态检查，核对 Windows 用户目录和权限。")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
