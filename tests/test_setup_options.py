"""Setup tests never launch the actual desktop, edit the registry or touch a real hook."""

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from amo import setup_options as setup
from amo.api import create_app
from amo.background import configure
from amo.storage import Store

URL = "http://127.0.0.1:18765"
PATH = "/api/setup/options"


@pytest.fixture
def sandbox(monkeypatch, tmp_path):
    root = tmp_path / "profile"
    monkeypatch.setenv("AMO_HOME", str(root))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "test-codex"))
    monkeypatch.setattr(setup, "_supported", lambda: True)
    monkeypatch.setattr(setup.recovery, "registered", lambda _: None)
    monkeypatch.setattr(setup.receipt_setup, "connection_state", lambda _: "unattached")
    rows, actions = dict.fromkeys(setup.OPTIONS, "absent"), []

    def simulate(name, enabled=None):
        if enabled is not None:
            actions.append((name, enabled))
            if rows[name] != "conflict":
                rows[name] = "installed" if enabled else "absent"
        return rows[name]

    monkeypatch.setattr(setup, "_component", simulate)
    monkeypatch.setattr(
        setup, "_shell", lambda: {k: rows[k] for k in ("startup", "notifications")}
    )
    monkeypatch.setattr(setup, "_open_panel", lambda _: actions.append("open"))
    return root, rows, actions


@pytest.mark.skipif(os.name != "nt", reason="Windows source installer")
@pytest.mark.parametrize("interactive", [False, True])
def test_source_install_builds_before_first_run(sandbox, monkeypatch, interactive):
    from amo import cli, reference_setup

    root, _, actions = sandbox
    monkeypatch.setattr(sys, "argv", ["amo", "install"])
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: interactive))
    monkeypatch.setattr(cli.shutil, "which", lambda _: "pnpm.cmd")
    monkeypatch.setattr(
        cli.subprocess,
        "run",
        lambda args, cwd, check: actions.append((cwd.name, args[1])),
    )
    monkeypatch.setattr(reference_setup, "install", lambda: actions.append("bank"))
    monkeypatch.setattr("builtins.input", lambda _: "Y")
    if interactive:
        with pytest.raises(SystemExit) as exited:
            cli.main()
        assert exited.value.code == 0
        assert actions[-1] == "open"
    else:
        cli.main()
        assert len(actions) == 5
        assert not (root / "amo.sqlite3").exists()
    assert actions[:5] == [
        ("web", "install"),
        ("web", "run"),
        ("extension", "install"),
        ("extension", "run"),
        "bank",
    ]


def test_first_install_single_confirmation_then_no_reconfiguration(
    sandbox, monkeypatch, capsys
):
    root, states, actions = sandbox
    states["receipts"] = "conflict"
    monkeypatch.setattr("builtins.input", lambda _: "Y")
    assert setup.first_run() == 0
    text = capsys.readouterr().out
    assert "CODEX_CLI_PATH" in text and "hooks.json" in text and "不自动发题" in text
    assert "未完成" in text and "UserPromptSubmit" in text
    assert actions == [
        ("startup", True),
        ("notifications", True),
        ("receipts", True),
        ("hook", True),
        "open",
    ]
    assert states["receipts"] == "conflict" and states["terminal"] == "absent"
    store = Store(root)
    with store.db(True) as db:
        prefs = store.settings(db)
        assert prefs["monitor_enabled"] and prefs["recovery_enabled"]
        assert not prefs["store_vectors"] and not prefs["save_raw"]
        assert not prefs["active_enabled"]
        configure(db, {"monitor_enabled": False, "recovery_enabled": False})
    actions.clear()
    monkeypatch.setattr(
        "builtins.input", lambda _: pytest.fail("upgrade requested consent")
    )
    assert setup.first_run() == 0 and not actions
    with store.db() as db:
        prefs = store.settings(db)
        assert not prefs["monitor_enabled"] and not prefs["recovery_enabled"]


@pytest.mark.parametrize("answer", ["", "N", "yes", None])
def test_install_only_and_eof_never_collect_or_register(sandbox, monkeypatch, answer):
    root, _, actions = sandbox

    def reply(_):
        if answer is None:
            raise EOFError
        return answer

    monkeypatch.setattr("builtins.input", reply)
    assert setup.first_run() == 0 and not actions
    store = Store(root)
    with store.db() as db:
        assert not store.settings(db)["monitor_enabled"]


def test_changed_preferences_preserved_during_setup(sandbox, monkeypatch):
    root, _, actions = sandbox

    def reply(_):
        with Store(root).db(True) as db:
            configure(db, {"capture_enabled": False})
        return "y"

    monkeypatch.setattr("builtins.input", reply)
    assert setup.first_run() == 0 and not actions
    store = Store(root)
    with store.db() as db:
        prefs = store.settings(db)
        assert not prefs["monitor_enabled"] and not prefs["capture_enabled"]


def paired(store, peer="127.0.0.1"):
    # Avoid lifespan workers and use a dashboard token scoped to the test database.
    client = TestClient(create_app(store, 18765), base_url=URL, client=(peer, 51001))
    assert client.get(PATH).status_code == 401
    client.headers.update(
        {"authorization": "Bearer " + store.pair(store.pairing(), URL), "origin": URL}
    )
    return client


def test_local_paired_component_changes_only(sandbox, monkeypatch):
    root, _, actions = sandbox
    store = Store(root)
    client = paired(store)
    with store.db() as db:
        baseline = store.settings(db)
    state = client.get(PATH).json()
    assert not actions and state["receipts"] == "absent" and not state["supervised"]
    for name in setup.OPTIONS:
        for enabled in (True, False):
            result = client.post(
                PATH, json={"component": name, "enabled": enabled, "confirm": True}
            )
            assert result.status_code == 200
            assert result.json()[name] == ("installed" if enabled else "absent")
            assert actions.pop() == (name, enabled)
            assert not actions
    with store.db() as db:
        assert store.settings(db) == baseline
    monkeypatch.setattr(setup, "_supported", lambda: False)
    assert client.get(PATH).json()["startup"] == "unavailable"
    body = {"component": "hook", "enabled": True, "confirm": True}
    assert client.post(PATH, json=body).status_code == 409 and not actions


def test_reject_conflicts_invalid_input_and_non_dashboard_requests(sandbox):
    root, rows, actions = sandbox
    store = Store(root)
    client = paired(store)
    body = {"component": "startup", "enabled": True, "confirm": True}
    for diff in ({"enabled": 1}, {"confirm": 1}, {"component": "x"}, {"command": "x"}):
        assert client.post(PATH, json=body | diff).status_code == 422
    assert client.post(PATH, json=body | {"confirm": False}).status_code == 403
    assert (
        client.post(
            PATH, json=body, headers={"origin": "https://example.org"}
        ).status_code
        == 403
    )
    assert paired(store, "192.0.2.3").post(PATH, json=body).status_code == 403
    del client.headers["origin"]
    assert client.post(PATH, json=body).status_code == 403
    assert not actions
    client.headers["origin"] = URL
    rows["startup"] = "conflict"
    assert client.post(PATH, json=body).status_code == 409
    assert rows["startup"] == "conflict"


def test_existing_startrace_pair_is_not_an_unrelated_conflict(monkeypatch):
    monkeypatch.setattr(setup.codex_hook, "manage", lambda *a, **kw: "existing")
    assert setup._component("hook") == "legacy"


def test_session_hook_and_terminal_are_separate(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "hooks"))
    monkeypatch.setattr(setup.codex_hook, "_check_runtime", lambda: None)
    if os.name == "nt":
        monkeypatch.setattr(
            sys, "executable", str(Path(sys.executable).with_name("pythonw.exe"))
        )
    for key in ("hook", "terminal"):
        assert setup._component(key) == "absent"
        assert setup._component(key, True) == "installed"
    hooks = json.loads((tmp_path / "hooks" / "hooks.json").read_bytes())["hooks"]
    assert set(hooks) == {"UserPromptSubmit", "Stop"}
    assert "pythonw.exe" not in json.dumps(hooks)
    assert setup._component("hook", False) == "absent"
    assert setup._component("terminal") == "installed"
    assert setup._component("terminal", False) == "absent"


def test_startup_actions_are_scoped(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setenv("SystemRoot", str(tmp_path))
    monkeypatch.setattr(setup.subprocess, "CREATE_NO_WINDOW", 0, raising=False)

    def run(cmd, **opts):
        calls.append(cmd)
        assert not opts.get("shell") and opts["stderr"] is setup.subprocess.DEVNULL
        key = cmd[-1]
        result = {"staged": False, key: "installed"}
        if key == "Notifications":
            result["AUMID"] = "absent"
        return SimpleNamespace(stdout=json.dumps(result))

    monkeypatch.setattr(setup.subprocess, "run", run)
    assert setup._component("startup", True) == "installed"
    assert calls[0][-4:] == ["-Action", "Enable", "-Component", "Startup"]
    assert setup._component("notifications", False) == "repair"
    assert calls[1][-4:] == ["-Action", "Disable", "-Component", "Notifications"]
    with pytest.raises(ValueError):
        setup._component("not-registered", True)
    assert len(calls) == 2


def test_recovery_switch_applies_without_stopping_existing_monitor(
    sandbox, monkeypatch
):
    root, _, _ = sandbox
    store = Store(root)
    monkeypatch.setattr(
        setup.recovery.ctypes,
        "windll",
        SimpleNamespace(user32=SimpleNamespace(GetSystemMetrics=lambda _: 0)),
        raising=False,
    )
    client = paired(store)
    assert client.post("/api/settings", json={"monitor_enabled": True}).is_success
    for enabled in (True, False, True):
        assert client.post(
            "/api/settings", json={"recovery_enabled": enabled}
        ).is_success
        assert setup.recovery._allowed(root) is enabled
        with store.db() as db:
            assert store.settings(db)["monitor_enabled"]
