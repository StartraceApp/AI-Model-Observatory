import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from amo import codex_hook as hook


@pytest.fixture
def config(tmp_path, monkeypatch):
    root = tmp_path / "Codex 测试"
    root.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(root))
    monkeypatch.setenv("AMO_HOME", str(tmp_path / "observer"))
    monkeypatch.setattr(hook, "_check_runtime", lambda: None)
    return root / "hooks.json"


def test_cli_roundtrip_from_another_directory(tmp_path):
    root = tmp_path / "Codex 用户"
    state = tmp_path / "amo"
    env = {**os.environ, "CODEX_HOME": str(root), "AMO_HOME": str(state)}
    path = root / "hooks.json"

    def command(*args, stdin=""):
        return subprocess.run(
            args,
            cwd=tmp_path,
            env=env,
            input=stdin,
            capture_output=True,
            encoding="utf8",
            timeout=20,
            check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout

    def cli(*args):
        return command(
            sys.executable, "-I", "-B", "-X", "utf8", "-m", "amo", "codex-hook", *args
        )

    assert cli().startswith("absent")
    assert not root.exists() and not state.exists()
    assert cli("install").startswith("installed")
    first = path.read_bytes()
    assert cli("install").startswith("installed") and path.read_bytes() == first
    handler = json.loads(first)["hooks"][hook.EVENT][0]["hooks"][0]
    assert handler["type"] == "command" and handler["timeout"] == 10
    shell = (
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command"]
        if os.name == "nt"
        else ["/bin/sh", "-c"]
    )
    # No Codex session, real prompt or trust-record writes participate.
    assert json.loads(command(*shell, handler["command"], stdin="{}")) == {}
    assert cli("uninstall").startswith("removed") and not path.exists()
    assert cli("uninstall").startswith("absent")
    assert not state.exists() and not (root / "config.toml").exists()


@pytest.mark.parametrize(
    "suffix",
    ["", ',"UserPromptSubmit":[{"hooks":[{"type":"command","command":"echo } ]"}]}]'],
)
def test_preserve_unrelated_bytes_and_config(config, suffix):
    original = (
        '{ "description":"汉字",\r\n "hooks":{"Stop":[]' + suffix + "  }}\r\n"
    ).encode()
    config.write_bytes(original)
    inline = config.with_name("config.toml")
    settings = b"[features]\nhooks = true\n[hooks.state]\n"
    inline.write_bytes(settings)
    assert hook.manage() == "absent"
    assert hook.manage("install") == "installed"
    saved = config.read_bytes()
    assert json.loads(saved)["hooks"][hook.EVENT][-1] == hook.definition(sys.executable)
    assert hook.manage() == "installed"
    assert hook.manage("install") == "installed" and config.read_bytes() == saved
    assert hook.manage("uninstall") == "removed"
    assert config.read_bytes() == original and inline.read_bytes() == settings


def test_uninstall_preserves_later_changes(config):
    hook.manage("install")
    doc = json.loads(config.read_bytes())
    other = {"hooks": [{"type": "command", "command": "echo other"}]}
    doc["hooks"][hook.EVENT].append(other)
    doc["description"] = "Other handlers"
    config.write_text(json.dumps(doc, indent=4), encoding="utf8")
    assert hook.manage("uninstall") == "removed"
    assert json.loads(config.read_bytes()) == {
        "description": "Other handlers",
        "hooks": {hook.EVENT: [other]},
    }


@pytest.mark.skipif(os.name != "nt", reason="Windows dual-command launcher")
def test_existing_dual_command_is_recognized_but_never_rewritten(config):
    path = Path(sys.executable).as_posix()
    suffix = " -I -X utf8 -m amo.reply_link"
    row = {
        "type": "command",
        "statusMessage": "AMO",
        "timeout": 5,
        "command": '"' + path + '"' + suffix,
        "commandWindows": "& '" + path.replace("'", "''") + "'" + suffix,
    }
    group = {"hooks": [row]}
    data = json.dumps({"hooks": {hook.EVENT: [group]}}).encode()
    config.write_bytes(data)
    assert hook.manage() == hook.manage("install") == "existing"
    with pytest.raises(hook.Conflict):
        hook.manage("uninstall")
    assert config.read_bytes() == data
    row["commandWindows"] += " extra"
    assert not hook._existing_windows_group(group, sys.executable)


@pytest.mark.parametrize("kind", ["alternate", "modified", "duplicate", "combined"])
def test_never_remove_or_replace_conflicting_group(config, kind):
    own = hook.definition(sys.executable)
    if kind == "alternate":
        own = hook.definition(config.parent / "other Python" / "python.exe")
    if kind == "modified":
        own["hooks"][0]["timeout"] = 60
    if kind == "combined":
        own["hooks"].append({"type": "command", "command": "echo custom"})
    groups = [own, own] if kind == "duplicate" else [own]
    data = json.dumps({"hooks": {hook.EVENT: groups}}).encode()
    config.write_bytes(data)
    for action in ("status", "install", "uninstall"):
        with pytest.raises(hook.Conflict):
            hook.manage(action)
        assert config.read_bytes() == data


@pytest.mark.parametrize(
    "data",
    [
        b"not-json",
        b"[]",
        b'{"hooks":{},"hooks":{}}',
        b'{"hooks":"bad"}',
        b'{"hooks":{"UserPromptSubmit":{}}}',
        b'{"hooks":{"UserPromptSubmit":[{}]}}',
        b'{"hooks":{"UserPromptSubmit":[{"hooks":[{"command":1}]}]}}',
    ],
)
def test_invalid_file_not_overwritten_or_echoed(config, data, capsys):
    config.write_bytes(data)
    for action in ("status", "install", "uninstall"):
        assert hook.run(action) == 2
        assert config.read_bytes() == data
        assert data.decode() not in capsys.readouterr().err


@pytest.mark.parametrize(
    "toml",
    [
        "[features]\nhooks = false\n",
        "[features]\ncodex_hooks = false\n",
        (
            "[[hooks.UserPromptSubmit]]\n[[hooks.UserPromptSubmit.hooks]]\n"
            "type='command'\ncommand='python -m amo.reply_link'\n"
        ),
        "invalid toml",
    ],
)
def test_inline_conflict_or_disabled_feature(config, toml):
    path = config.with_name("config.toml")
    path.write_bytes(toml.encode())
    assert hook.run("install") == 2
    assert path.read_bytes() == toml.encode()
    assert not config.exists()


def test_uninstall_even_after_feature_disabled(config):
    hook.manage("install")
    path = config.with_name("config.toml")
    path.write_bytes(b"[features]\nhooks=false\n")
    assert hook.manage("uninstall") == "removed"
    assert not config.exists() and path.read_bytes() == b"[features]\nhooks=false\n"


def test_concurrent_change_and_link_are_not_replaced(config):
    other = b'{"description":"changed","hooks":{}}'
    config.write_bytes(other)
    for after in (b"{}", None):
        with pytest.raises(hook.Conflict):
            hook._save(config, b"{}", after)
        assert config.read_bytes() == other
    sibling = config.with_suffix(".other")
    try:
        os.link(config, sibling)
    except OSError:
        pytest.skip("no hard-link support")
    with pytest.raises(hook.Conflict):
        hook.manage("install")
    assert sibling.read_bytes() == config.read_bytes() == other


def test_quote_path_not_working_directory(config):
    python = Path(config.parent / "It's 中文 $active & tools" / "python.exe")
    line = hook.definition(python)["hooks"][0]["command"]
    if os.name == "nt":
        assert line.startswith("& '") and "It''s" in line
    else:
        assert shlex.split(line)[0] == str(python)
    assert line.endswith(" -I -B -X utf8 -m amo.reply_link")


@pytest.mark.parametrize(
    "original",
    [
        b"{}",
        b'{ "hooks" : {  } }',
        b'{"hooks": {"UserPromptSubmit": []}}',
        b'{"hooks": {"UserPromptSubmit": [ \r\n ]}, "description":"test"}',
    ],
)
def test_empty_containers_round_trip(config, original):
    config.write_bytes(original)
    assert hook.manage("install") == "installed"
    assert hook.manage("uninstall") == "removed"
    assert config.read_bytes() == original


def test_menu_does_not_write_until_chosen(config, monkeypatch):
    answers = iter(["", "I", "R"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    assert hook.run("menu") == 0 and not config.exists()
    assert hook.run("menu") == 0 and config.exists()
    assert hook.run("menu") == 0 and not config.exists()


def test_stop_hook_is_separate_and_preserves_prompt_and_other_hooks(config):
    original = {
        "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo other"}]}]}
    }
    config.write_bytes(json.dumps(original).encode())
    hook.manage("install")
    before = config.read_bytes()
    assert hook.manage(stop=True) == "absent"
    assert hook.manage("install", stop=True) == "installed"
    assert hook.manage(stop=True) == "installed"
    assert hook.manage() == "installed"
    row = json.loads(config.read_bytes())["hooks"]["Stop"][-1]["hooks"][0]
    assert row["command"].endswith("-m amo.reply_link --receipt")
    assert hook.manage("uninstall", stop=True) == "removed"
    assert config.read_bytes() == before
