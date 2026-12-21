import json
import os
import subprocess
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from amo import monitor_notify as mn

ROOT = Path(__file__).resolve().parents[1]
PS = (
    Path(os.environ.get("SystemRoot", r"C:\Windows"))
    / "System32/WindowsPowerShell/v1.0/powershell.exe"
)
WINDOWS = pytest.mark.skipif(
    os.name != "nt", reason="requires Windows PowerShell and shell properties"
)


def alert(kind, evidence):
    return {
        "kind": kind,
        "evidence": evidence,
        "title": "PRIVATE TITLE",
        "source": "PRIVATE SOURCE",
        "id": "PRIVATE ID",
    }


def invoke(*args, text=None):
    return subprocess.run(
        [
            str(PS),
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            *map(str, args),
        ],
        input=text,
        capture_output=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        timeout=20,
        check=False,
    )


def stage(folder, action, component="All"):
    return invoke(
        "-File",
        ROOT / "scripts/windows-autostart.ps1",
        "-Action",
        action,
        "-Component",
        component,
        "-StagingDirectory",
        folder,
    )


def test_xml_escaping_and_local_action(monkeypatch):
    monkeypatch.setenv("AMO_PORT", "18991")
    heading = '<title & "test">'
    body = "A<&B"
    tree = ET.fromstring(mn._xml(heading, body))
    assert [t.text for t in tree.findall(".//text")] == [heading, body]
    expected = "http://127.0.0.1:18991/#codex-monitor"
    assert tree.attrib == {"launch": expected, "activationType": "protocol"}
    button = tree.find(".//action")
    assert (
        button.attrib["activationType"] == "protocol"
        and button.attrib["arguments"] == expected
    )


@pytest.mark.parametrize(
    "kind,evidence,fragment",
    [
        ("difference_observed", {"flagged_groups": 1, "tested_groups": 2}, "1 / 2"),
        ("same_name_change", {"model": "gpt-6.3-astra"}, "gpt-6.3-astra 的答题偏好"),
        (
            "suspected_routing_change",
            {"reference_n": 30, "support_n": 7, "threshold": 10, "e_value": 12.51},
            "12.5",
        ),
        ("reported_reroute", {"reroute_count": 3}, "3"),
        ("reported_switch", {"from_model": "old", "to_model": "new"}, "old → new"),
    ],
)
def test_submitted_alert_has_only_structured_evidence(
    tmp_path, monkeypatch, kind, evidence, fragment
):
    monkeypatch.setattr(mn, "_windows", lambda: True)
    xml = []

    def capture(mode, document, tag):
        assert mode == "Send"
        assert len(tag) == 16 and all(c in "0123456789abcdef" for c in tag)
        xml.append(document)
        return "submitted"

    monkeypatch.setattr(mn, "_native", capture)
    assert mn.notify(alert(kind, evidence | {"secret": "PRIVATE"}), tmp_path) == {
        "delivered": True,
        "error": None,
    }
    document = xml[0].decode()
    assert fragment in document and "PRIVATE" not in document


def test_error_status_and_bad_data(tmp_path, monkeypatch):
    monkeypatch.setattr(mn, "_windows", lambda: True)
    monkeypatch.setattr(mn, "_probe", None)
    monkeypatch.setattr(
        mn,
        "_native",
        lambda mode, xml=None, tag=None: (
            "available" if mode == "Probe" else "windows_notification_error"
        ),
    )
    r = alert("reported_reroute", {})
    assert mn.notify(r, tmp_path) == {
        "delivered": False,
        "error": "windows_notification_error",
    }
    assert mn.delivery_status(tmp_path) == {
        "mode": "windows_toast",
        "available": True,
        "last_error": "windows_notification_error",
    }
    monkeypatch.setenv("AMO_PORT", "80/path?private")
    assert mn.notify(r, tmp_path) == {"delivered": False, "error": "invalid_local_port"}
    assert mn.notify({"kind": "unknown", "evidence": {}}, tmp_path) == {
        "delivered": False,
        "error": "invalid_alert",
    }
    assert mn._model("sk-private_value_private") == "未显示"
    assert mn._model("C:/private") == "未显示"


def test_status_cache_and_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(mn, "_windows", lambda: True)
    monkeypatch.setattr(mn, "_probe", None)
    calls = []

    def unavailable(mode, xml=None, tag=None):
        calls.append(mode)
        return "notifications_disabled"

    monkeypatch.setattr(mn, "_native", unavailable)
    status = mn.delivery_status(tmp_path)
    assert status == {
        "mode": "dashboard",
        "available": False,
        "last_error": "notifications_disabled",
    }
    assert status == mn.delivery_status(tmp_path) and calls == ["Probe"]
    assert mn.notify(alert("reported_reroute", {}), tmp_path) == {
        "delivered": False,
        "error": "notifications_disabled",
    }
    monkeypatch.setattr(mn, "_windows", lambda: False)
    assert mn.delivery_status(tmp_path)["mode"] == "dashboard"
    assert not mn.notify(alert("reported_reroute", {}), tmp_path)["delivered"]


@WINDOWS
def test_real_winrt_object_without_submitting(monkeypatch):
    monkeypatch.setenv("AMO_PORT", "18765")
    result = invoke(
        "-File",
        mn.HELPER,
        "-Mode",
        "Validate",
        "-Tag",
        "a1b2c3d4e5f67890",
        text=mn._xml("测试 < AMO", "摘要 & 证据"),
    )
    assert result.returncode == 0 and result.stdout.strip() == b"valid"
    invalid = invoke("-File", mn.HELPER, "-Mode", "Validate", text=b"<invalid")
    assert invalid.stdout.strip() == b"windows_notification_error"


@WINDOWS
def test_staged_shortcuts_roundtrip(tmp_path):
    assert json.loads(stage(tmp_path, "Status").stdout) == {
        "staged": True,
        "Notifications": "absent",
        "Startup": "absent",
    }
    first = stage(tmp_path, "Enable")
    assert first.returncode == 0, first.stderr.decode(errors="replace")
    snapshot = json.loads(first.stdout)
    assert snapshot == {
        "staged": True,
        "Notifications": "installed",
        "Startup": "installed",
    }
    files = {f.relative_to(tmp_path): f.read_bytes() for f in tmp_path.rglob("*.lnk")}
    assert len(files) == 2
    assert json.loads(stage(tmp_path, "Enable").stdout) == snapshot
    assert all((tmp_path / p).read_bytes() == data for p, data in files.items())
    status = json.loads(stage(tmp_path, "Disable", "Startup").stdout)
    assert (
        status["Startup"] == "absent"
        and json.loads(stage(tmp_path, "Status").stdout)["Notifications"] == "installed"
    )
    assert json.loads(stage(tmp_path, "Disable").stdout) == {
        "staged": True,
        "Notifications": "absent",
        "Startup": "absent",
    }
    assert list(tmp_path.rglob("*.lnk")) == []


@WINDOWS
def test_staged_unrelated_file_is_preserved(tmp_path):
    folder = tmp_path / "Startup"
    folder.mkdir()
    other = folder / "AI Model Observatory.lnk"
    other.write_bytes(b"unrelated")
    for action in ("Enable", "Disable"):
        assert stage(tmp_path, action).returncode != 0
        assert other.read_bytes() == b"unrelated"
        assert not (tmp_path / "Programs/AI Model Observatory.lnk").exists()


@WINDOWS
def test_fallback_layout_constructed_hidden_and_local_destination_enforced(monkeypatch):
    monkeypatch.setenv("AMO_PORT", "18765")
    document = mn._xml("真实 XML 构造", "A < B & C")

    def validate(payload):
        result = invoke("-File", mn.HELPER, "-Mode", "ValidateDesktop", text=payload)
        assert result.returncode == 0
        return result.stdout.strip()

    assert validate(document) == b"desktop_valid"
    assert (
        validate(document.replace(b"127.0.0.1", b"example.com"))
        == b"windows_notification_error"
    )


@WINDOWS
def test_fallback_send_defers_before_form_creation_in_quiet_mode(tmp_path):
    script = tmp_path / "quiet-test.ps1"
    # Substitute the read-only policy result in this isolated PS process.
    # Pass a null document so no path can display a synthetic alert.
    script.write_text(
        """param($helper)
. $helper -Mode Validate
function Get-DesktopPermission { 'quiet_mode' }
Invoke-DesktopReminder $null $true
""",
        encoding="ascii",
    )
    result = invoke("-File", script, mn.HELPER, text=mn._xml("Title", "Body"))
    assert result.returncode == 0 and result.stdout.split() == [b"valid", b"quiet_mode"]


@pytest.mark.parametrize(
    "setting", ["quiet_mode", "quiet_status_unavailable", "desktop_session_unavailable"]
)
def test_desktop_transport_reports_only_confirmed_visible(
    tmp_path, monkeypatch, setting
):
    monkeypatch.setattr(mn, "_windows", lambda: True)
    monkeypatch.setattr(mn, "_probe", None)
    result = {"Probe": "desktop_available", "Send": "desktop_shown"}
    monkeypatch.setattr(mn, "_native", lambda mode, *_: result[mode])
    assert mn.delivery_status(tmp_path) == {
        "mode": "windows_desktop",
        "available": True,
        "last_error": None,
    }
    item = alert("reported_reroute", {"reroute_count": 1})
    assert mn.notify(item, tmp_path) == {"delivered": True, "error": None}
    result.update(Probe=setting, Send=setting)
    assert mn.delivery_status(tmp_path) == {
        "mode": "dashboard",
        "available": False,
        "last_error": setting,
    }
    assert mn.notify(item, tmp_path) == {"delivered": False, "error": setting}
