"""Exercise user opt-in without ever touching the real registry or desktop."""

import io
import json
import os
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

from amo import observed, receipt_bridge
from amo import receipt_setup as setup


class Environment:
    def __init__(self):
        self.values = {}
        self.changes = []

    def read(self, key=setup.KEY, *, machine=False):
        return self.values.get((key, machine))

    def replace(self, before, after):
        assert self.read() == before
        self.changes.append((before, after))
        self.values[setup.KEY, False] = after


@pytest.fixture
def profile(monkeypatch, tmp_path):
    for name in (setup.KEY, *setup.OTHER):
        monkeypatch.delenv(name, raising=False)

    def prepare(folder):
        binary = folder / setup.APP
        binary.write_bytes(b"placeholder")
        return binary

    monkeypatch.setattr(setup, "_prepare", prepare)
    return Environment(), tmp_path / "个人 目录" / "DesktopReceipt"


def test_explicit_enable_idempotent_and_reversible(profile, monkeypatch):
    env, root = profile
    monkeypatch.setenv("CODEX_APP_RUNTIME_CLI_PATH", "desktop-runtime")
    assert setup.configure("status", env, root) == "absent"
    assert not root.exists()
    assert setup.configure("enable", env, root) == "enabled"
    binary = Path(env.read())
    assert binary.is_file() and setup._is_enabled(binary)
    assert setup.configure("status", env, root) == "enabled"
    assert setup.configure("enable", env, root) == "enabled"
    assert len(env.changes) == 1
    assert setup.configure("disable", env, root) == "removed"
    assert setup.configure("disable", env, root) == "absent"
    # Never break shells with an old environment. The disabled launcher still
    # forwards to Codex without diagnostics until the next Windows sign-in.
    assert binary.is_file() and not binary.with_name("enabled").exists()
    assert env.read() is None and len(env.changes) == 2


@pytest.mark.parametrize("scenario", ["ok", "rpc_error", "fallback", "timeout"])
def test_real_entry_requires_isolated_handshake(tmp_path, monkeypatch, scenario):
    for name in (setup.KEY, *setup.OTHER):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "user"))
    monkeypatch.setenv("OPENAI_API_KEY", "fixture")
    root = tmp_path / "windows" / "DesktopReceipt"
    env = Environment()
    monkeypatch.setattr(observed, "locate", lambda: (None, tmp_path / "codex.exe"))

    def build(folder):
        path = folder / setup.APP
        path.write_bytes(b"stub")
        return path

    def version(cmd, *, env, cwd, **kwargs):
        assert cmd[1:] == ["--version"]
        assert "OPENAI_API_KEY" not in env
        assert Path(env["CODEX_HOME"]) == cwd / "codex"
        return SimpleNamespace(returncode=0, stdout=b"codex-cli 1.2.3")

    sent, killed, work = [], [], []

    class Pipe(io.BytesIO):
        def write(self, data):
            sent.append(json.loads(data)["method"])
            return super().write(data)

    def launch(cmd, *, env, cwd, **kwargs):
        work.append(cwd)
        assert Path(cmd[0]).with_name("enabled").is_file()
        assert Path(env["AMO_HOME"]) == cwd / "amo"
        assert Path(env["USERPROFILE"]) == cwd
        assert "OPENAI_API_KEY" not in env
        assert "analytics.enabled=false" in cmd and "app-server" in cmd
        reply = {"result": {"userAgent": "test-cli"}}
        if scenario == "rpc_error":
            reply = {"error": {"message": "private fixture"}}
        source = b'{"method":"notification"}\n'
        source += json.dumps({"id": 1, **reply}).encode() + b"\n"

        def wait(timeout):
            if scenario == "timeout":
                raise setup.psutil.TimeoutExpired(timeout)
            return 0

        return nullcontext(
            SimpleNamespace(
                stdin=Pipe(),
                stdout=io.BytesIO(source),
                wait=wait,
                poll=lambda: 0 if scenario == "ok" else None,
                children=lambda recursive: [],
                kill=lambda: killed.append(True),
            )
        )

    monkeypatch.setattr(setup, "_build", build)
    monkeypatch.setattr(setup.subprocess, "run", version)
    monkeypatch.setattr(setup.psutil, "Popen", launch)
    monkeypatch.setattr(
        receipt_bridge, "bridge_active", lambda _: scenario != "fallback"
    )
    if scenario == "ok":
        assert setup.configure("enable", env, root) == "enabled"
        assert len(env.changes) == 1 and not killed
    else:
        with pytest.raises(setup.SetupError) as error:
            setup.configure("enable", env, root)
        assert "private fixture" not in str(error.value)
        assert not env.changes and not list(root.glob("*/enabled"))
        assert killed
    assert sent == (
        ["initialize", "initialized"]
        if scenario in ("ok", "timeout")
        else ["initialize"]
    )
    assert len(work) == 1 and not work[0].exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows desktop process")
def test_existing_process_needs_fresh_launch(profile, monkeypatch):
    from types import SimpleNamespace

    import psutil

    env, root = profile
    # _status_label resolves its own profile. Never inherit a real desktop bridge.
    monkeypatch.setenv("AMO_HOME", str(root))
    monkeypatch.setattr(setup, "_root", lambda: root)
    monkeypatch.setattr(setup, "WindowsEnvironment", lambda: env)
    assert setup.connection_state(root) == "unattached"
    assert setup.configure("enable", env, root) == "enabled"
    app = SimpleNamespace(
        info={"name": "ChatGPT.exe"},
        exe=lambda: str(root / "OpenAI.Codex_1" / "app" / "ChatGPT.exe"),
        create_time=lambda: 0,
    )
    monkeypatch.setattr(psutil, "process_iter", lambda fields: [app])
    assert setup.connection_state(root) == "restart"
    assert "完全退出" in setup._status_label("enabled")
    app.create_time = lambda: float("inf")
    assert setup.connection_state(root) == "unattached"
    monkeypatch.setattr(receipt_bridge, "bridge_active", lambda path: path == root)
    assert setup.connection_state(root) == "listening"
    monkeypatch.setattr("amo.storage.home", lambda: root)
    assert "完全退出" not in setup._status_label("enabled")
    Path(env.read()).write_bytes(b"changed")
    assert setup.connection_state(root / "other") == "repair"


@pytest.mark.parametrize("key", [setup.KEY, *setup.OTHER])
@pytest.mark.parametrize("machine", [True, False])
def test_foreign_settings_not_replaced(profile, key, machine):
    env, root = profile
    env.values[key, machine] = "already configured"
    assert setup.configure("enable", env, root) == "conflict"
    assert setup.configure("disable", env, root) in {"conflict", "absent"}
    assert not env.changes and not root.exists()


def test_user_changed_path_or_launcher(profile):
    env, root = profile
    assert setup.configure("enable", env, root) == "enabled"
    launcher = Path(env.read())
    launcher.write_bytes(b"not the original")
    assert setup.configure("status", env, root) == "repair"
    assert setup.configure("enable", env, root) == "repair"
    env.values[setup.KEY, False] = str(root / "other" / setup.APP)
    assert setup.configure("disable", env, root) == "conflict"
    assert len(env.changes) == 1 and launcher.with_name("enabled").is_file()


def test_settings_repair_checks_new_launcher_before_switching(profile, monkeypatch):
    from amo import setup_options

    env, root = profile
    monkeypatch.setattr(setup, "_root", lambda: root)
    monkeypatch.setattr(setup, "WindowsEnvironment", lambda: env)
    assert setup_options._component("receipts", True) == "installed"
    original = Path(env.read())
    original.write_bytes(b"changed")
    assert setup_options._component("receipts") == "repair"

    def fail(_):
        raise setup.SetupError("Compilation failed")

    with monkeypatch.context() as m:
        m.setattr(setup, "_prepare", fail)
        with pytest.raises(setup.SetupError):
            setup_options._component("receipts", True)
    assert Path(env.read()) == original and original.with_name("enabled").is_file()
    assert setup_options._component("receipts", True) == "installed"
    assert Path(env.read()) != original and setup._is_enabled(Path(env.read()))
    assert not original.with_name("enabled").exists()
    assert original.read_bytes() == b"changed"
    assert setup_options._component("receipts", False) == "absent"


def test_failed_compilation_or_concurrent_changes_never_opt_in(profile, monkeypatch):
    env, root = profile
    prepare = setup._prepare

    def changed(folder):
        env.values[setup.KEY, False] = "other"
        return prepare(folder)

    def failed(folder):
        raise setup.SetupError("no compiler")

    monkeypatch.setattr(setup, "_prepare", failed)
    with pytest.raises(setup.SetupError):
        setup.configure("enable", env, root)
    monkeypatch.setattr(setup, "_prepare", changed)
    assert setup.configure("enable", env, root) == "conflict"
    assert not env.changes and not list(root.glob("*/enabled"))


def test_decline_menu_is_read_only(profile, monkeypatch):
    env, root = profile
    monkeypatch.setattr(setup, "_root", lambda: root)
    monkeypatch.setattr(setup, "WindowsEnvironment", lambda: env)
    monkeypatch.setattr(sys, "argv", ["amo.receipt_setup", "menu"])
    monkeypatch.setattr("builtins.input", lambda _: "")
    assert setup.main() == (0 if os.name == "nt" else 1)
    assert not env.changes and not root.exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows desktop only")
def test_desktop_worker_respects_ordinary_entry_and_pause(monkeypatch):
    argv = [
        "amo.receipt_bridge",
        "--desktop",
        "-c",
        "features.code_mode_host=true",
        "app-server",
        "--analytics-default-enabled",
    ]
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.delenv("CODEX_APP_SERVER_WS_URL", raising=False)
    monkeypatch.setenv("AMO_RECEIPT_LAUNCH", "a" * 32)
    monkeypatch.setenv("AMO_RECEIPT_CLI", "codex.exe")
    monkeypatch.setattr(observed, "readiness", lambda: False)
    calls = []

    def run(binary, args):
        calls.append((binary, args))
        return 0

    monkeypatch.setattr(receipt_bridge, "run", run)
    assert receipt_bridge.desktop_main() == 2 and not calls
    monkeypatch.setattr(observed, "readiness", lambda: True)
    assert receipt_bridge.desktop_main() == 0
    assert calls == [("codex.exe", argv[2:])]
    monkeypatch.setenv("CODEX_APP_SERVER_WS_URL", "custom")
    assert receipt_bridge.desktop_main() == 2 and len(calls) == 1
    monkeypatch.delenv("CODEX_APP_SERVER_WS_URL")
    monkeypatch.setattr(sys, "argv", argv[:-1])
    assert receipt_bridge.desktop_main() == 2 and len(calls) == 1
