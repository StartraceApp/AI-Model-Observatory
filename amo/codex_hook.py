"""Manage one reviewed Codex user hook without touching application settings."""

import json
import os
import re
import shlex
import stat
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

EVENT = "UserPromptSubmit"
MARK = "AMO · 回复指标"
DESCRIPTION = "AI Model Observatory · reply metrics"
RELATED = re.compile(r"\bamo[./\\_-]reply[_-]link\b", re.IGNORECASE)


class Conflict(Exception):
    """The operation cannot safely change this user's file."""


def definition(python):
    executable = str(python)
    if any(c in executable for c in "\r\n\0"):
        raise Conflict("解释器路径不适合命令钩子。")
    if os.name == "nt":
        # Codex Desktop uses a PowerShell command on Windows. Smart quotes
        # are delimiters too. Never interpolate a path in double quotes.
        if any(c in executable for c in "‘’‚‛"):
            raise Conflict("请使用不含弯引号的安装目录。")
        launch = "& '" + executable.replace("'", "''") + "'"
    else:
        launch = shlex.quote(executable)
    return {
        "hooks": [
            {
                "type": "command",
                "command": launch + " -I -B -X utf8 -m amo.reply_link",
                "timeout": 10,
                "statusMessage": MARK,
            }
        ]
    }


def _check_runtime():
    # -I deliberately ignores the project's PYTHONPATH and the caller's cwd.
    expected = Path(__file__).with_name("reply_link.py").resolve()
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-c",
            (
                "import sys,pathlib,amo.reply_link as h; "
                "sys.exit(pathlib.Path(h.__file__).resolve()!=pathlib.Path(sys.argv[1]))"
            ),
            str(expected),
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=10,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        check=False,
    )
    if result.returncode:
        raise Conflict(
            "隔离运行时无法导入当前项目的 amo.reply_link，请先安装项目依赖。"
        )


def _read(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise Conflict(f"{path.name} 不是独立普通文件，已停止。")
    return path.read_bytes()


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise Conflict("hooks.json 有重复键。")
    return result


def _invalid_constant(_):
    raise Conflict("hooks.json 有无效数字。")


def _inspect(groups, expected):
    if not isinstance(groups, list):
        raise Conflict("UserPromptSubmit 应为数组。")
    owned = []
    for i, group in enumerate(groups):
        if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
            raise Conflict("UserPromptSubmit 分组格式有误。")
        if group == expected:
            owned.append(i)
            continue
        for handler in group["hooks"]:
            if not isinstance(handler, dict) or not isinstance(
                handler.get("type"), str
            ):
                raise Conflict("UserPromptSubmit 处理器格式有误。")
            if handler["type"] == "command" and not handler.get("command"):
                raise Conflict("UserPromptSubmit 缺少命令。")
            for key in (
                "command",
                "commandWindows",
                "command_windows",
                "statusMessage",
                "status_message",
            ):
                value = handler.get(key, "")
                if not isinstance(value, str):
                    raise Conflict("UserPromptSubmit 命令或状态字段格式有误。")
                if MARK in value or RELATED.search(value):
                    raise Conflict(
                        "已有其他版本或已修改的 AMO 指标钩子。请在 Codex 内核对来源。"
                    )
    if len(owned) > 1:
        raise Conflict("AMO 指标钩子重复，请先核对。")
    return owned


def _check_toml(raw, event=EVENT):
    if raw is None:
        return
    cfg = tomllib.loads(raw.decode("utf-8-sig"))
    features = cfg.get("features", {})
    hooks = cfg.get("hooks", {})
    if not isinstance(features, dict) or not isinstance(hooks, dict):
        raise Conflict("config.toml 中的 hooks 或 features 格式有误。")
    _inspect(hooks.get(event, []), None)
    if features.get("hooks", features.get("codex_hooks")) is False:
        raise Conflict("config.toml 中已关闭钩子，AMO 不会更改此设置。")


def _save(path, before, after):
    # Stage in the same directory. Never replace a file that changed during
    # the check, or an unrelated file created while we staged a new one.
    if after is None:
        if _read(path) != before:
            raise Conflict("检查后文件已变化，请重试。")
        path.unlink()
        return
    with tempfile.NamedTemporaryFile(
        dir=path.parent, prefix=".amo-hook-", delete=False
    ) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(after)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            stream.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        if before is None:
            if os.name == "nt":
                tmp.rename(path)  # Windows rename fails if the file already exists.
            else:
                os.link(tmp, path)
        elif _read(path) != before:
            raise Conflict("检查后文件已变化，请重试。")
        else:
            tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def _members(text, start):
    """Offsets of JSON members, so unrelated commands retain their original bytes."""
    decoder = json.JSONDecoder()
    is_object = text[start] == "{"
    pos = start + 1
    while True:
        pos = re.compile(r"\s*").match(text, pos).end()
        if text[pos] in "]}":
            return
        member, key = pos, None
        if is_object:
            key, pos = decoder.raw_decode(text, pos)
            pos = re.compile(r"\s*:\s*").match(text, pos).end()
        _, end = decoder.raw_decode(text, pos)
        yield key, member, pos, end
        pos = re.compile(r"\s*").match(text, end).end()
        if text[pos] != ",":
            return
        pos += 1


def _edit(text, doc, entry, remove, event=EVENT):
    # Walk only the containers we own. The input has already passed strict
    # JSON parsing and event-shape validation.
    start = len(text) - len(text.lstrip())
    for key, value in (("hooks", {event: [entry]}), (event, [entry])):
        # Drop a wrapper we added only when its exact bytes are still ours.
        # Entries appended to a pre-existing array are compact, preserving
        # an empty event array or hooks object across install/uninstall.
        added = json.dumps({key: value}, ensure_ascii=False, indent=2)[1:-1].strip()
        if key not in doc:
            return _append(text, start, added)
        fields = list(_members(text, start))
        i = next(i for i, field in enumerate(fields) if field[0] == key)
        if remove is not None and text[fields[i][1] : fields[i][3]] == added:
            return _drop(text, fields, i)
        doc = doc[key]
        start = fields[i][2]
    if remove is not None:
        return _drop(text, list(_members(text, start)), remove)
    return _append(text, start, json.dumps(entry, ensure_ascii=False))


def _append(text, start, value):
    members = list(_members(text, start))
    pos = members[-1][3] if members else start + 1
    return text[:pos] + ("," if members else "") + value + text[pos:]


def _drop(text, members, index):
    left, right = members[index][1], members[index][3]
    if index:
        left = members[index - 1][3]
    elif len(members) > 1:
        right = members[1][1]
    return text[:left] + text[right:]


def _existing_windows_group(group, python):
    """Recognize the older dual-shell launcher only for read-only reuse."""
    if os.name != "nt" or not isinstance(group, dict) or set(group) != {"hooks"}:
        return False
    handlers = group["hooks"]
    if not isinstance(handlers, list) or len(handlers) != 1:
        return False
    row = handlers[0]
    if not isinstance(row, dict) or set(row) != {
        "type",
        "command",
        "commandWindows",
        "timeout",
        "statusMessage",
    }:
        return False
    path = Path(python).as_posix()
    suffix = " -I -X utf8 -m amo.reply_link"
    return (
        row["type"] == "command"
        and row["timeout"] == 5
        and isinstance(row["statusMessage"], str)
        and row["command"] == '"' + path + '"' + suffix
        and row["commandWindows"] == "& '" + path.replace("'", "''") + "'" + suffix
    )


def current_definition(*, stop=False):
    # The login shortcut runs pythonw. Hooks still need the console interpreter
    # for the JSON pipes and must match entries installed by Install-AMO.cmd.
    python = Path(sys.executable)
    if os.name == "nt" and python.name.lower() == "pythonw.exe":
        python = python.with_name("python.exe")
    expected = definition(python)
    event = "Stop" if stop else EVENT
    if stop:
        handler = expected["hooks"][0]
        handler["command"] += " --receipt"
        handler["statusMessage"] = "AMO · 终稿回执"
        handler["timeout"] = 4
    return python, event, expected


def manage(action="status", *, stop=False):
    root = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    if not root.is_absolute():
        raise Conflict("CODEX_HOME 必须为绝对路径。")
    path = root / "hooks.json"
    before = _read(path)
    python, event, expected = current_definition(stop=stop)
    text = before.decode("utf-8") if before is not None else "{}"
    doc = json.loads(text, object_pairs_hook=_unique, parse_constant=_invalid_constant)
    if not isinstance(doc, dict) or not isinstance(doc.get("hooks", {}), dict):
        raise Conflict("hooks.json 顶层或 hooks 字段不是对象。")
    entries = doc.get("hooks", {}).get(event, [])
    if not stop and action in ("status", "install") and isinstance(entries, list):
        legacy = [g for g in entries if _existing_windows_group(g, python)]
        if len(legacy) == 1:
            _inspect([g for g in entries if g is not legacy[0]], None)
            _check_toml(_read(root / "config.toml"))
            _check_runtime()
            return "existing"
    owned = _inspect(entries, expected)
    generated = (
        json.dumps(
            {"description": DESCRIPTION, "hooks": {event: [expected]}},
            indent=2,
            ensure_ascii=False,
        )
        + "\n"
    )
    if action == "uninstall":
        if not owned:
            return "absent"
        after = (
            None
            if text == generated
            else _edit(text, doc, expected, owned[0], event).encode()
        )
        _save(path, before, after)
        return "removed"
    if action not in ("status", "install"):
        raise ValueError("unknown action")
    _check_toml(_read(root / "config.toml"), event)
    _check_runtime()
    if owned:
        return "installed"
    if action == "status":
        return "absent"
    if before is None:
        root.mkdir(parents=True, exist_ok=True)
        after = generated
    else:
        after = _edit(text, doc, expected, None, event)
    _save(path, before, after.encode())
    return "installed"


def run(action, *, stop=False):
    if action == "menu":
        status = run("status")
        run("status", stop=True)
        print(
            "仅编辑当前用户的 hooks.json。普通回复可在本机分析最终正文，需在 Codex 内审核。"
        )
        try:
            answer = (
                input(
                    "回复链接 I 安装 / R 撤销。终稿回执提示（使用 Codex 警告栏）T 安装 / U 撤销。回车退出。"
                )
                .strip()
                .lower()
            )
        except EOFError:
            return status
        choice = {
            "i": "install",
            "r": "uninstall",
            "t": "install",
            "u": "uninstall",
        }.get(answer)
        return run(choice, stop=answer in ("t", "u")) if choice else status
    try:
        state = manage(action, stop=stop)
    except Conflict as exc:
        print(f"conflict · {exc}", file=sys.stderr)
        return 2
    except (ValueError, OSError, RecursionError, subprocess.SubprocessError):
        # Do not echo user configuration, command output or parser diagnostics.
        print(
            "conflict · 请检查 hooks.json、config.toml、解释器及文件权限。",
            file=sys.stderr,
        )
        return 2
    print(
        ("Stop · " if stop else "") + state,
        "·",
        {
            "absent": "当前用户未配置本项目的终稿回执提示。"
            if stop
            else "当前用户未配置本项目的回复指标钩子。",
            "existing": "已识别本目录的旧版双命令钩子，保持原样。可在 Codex 内核对其审核状态。",
            "installed": "已配置。请在 Codex 设置的 Hooks 或 /hooks 中审核，确认信任后开启 AMO 监控。",
            "removed": "已撤销所选 AMO 钩子，监控开关未改变。请重新打开 Codex 会话。",
        }[state],
    )
    return 0
