"""Exercise the Windows maintenance entry without launching a process or editing login settings."""

import json
from pathlib import Path

import pytest
from test_monitor_notify import ROOT, WINDOWS, invoke

pytestmark = WINDOWS


@pytest.fixture
def startup(tmp_path):
    # Use a real shortcut in a temporary installation with no executable.
    # Substitute only the special folders and the final desktop Shell call.
    script = tmp_path / "scripts/windows-autostart.ps1"
    script.parent.mkdir()
    python = tmp_path / ".venv/Scripts/pythonw.exe"
    python.parent.mkdir(parents=True)
    python.touch()
    source = (ROOT / "scripts/windows-autostart.ps1").read_text(encoding="utf8")
    for name in ("Startup", "Programs"):
        original = f"[Environment]::GetFolderPath('{name}')"
        assert source.count(original) == 1
        source = source.replace(original, f"Join-Path $installRoot '{name}'")
    create_shell = "$shell = New-Object -ComObject Shell.Application"
    assert source.count(create_shell) == 1
    mock = r"""
    $shell = [pscustomobject]@{}
    $shell | Add-Member -MemberType ScriptMethod -Name ShellExecute -Value {
        if ($args.Count -ne 5 -or $args[0] -ne (Join-Path $installRoot 'Startup\AI Model Observatory.lnk') -or
            $args[1] -ne '' -or $args[2] -ne $installRoot -or $args[3] -ne 'open' -or $args[4] -ne 0) {
            throw 'Unexpected shell request'
        }
        [Console]::WriteLine('dispatch')
    }
    """
    script.write_text(source.replace(create_shell, mock), encoding="utf8")
    return script, tmp_path / "Startup/AI Model Observatory.lnk"


def install(script: Path):
    result = invoke(
        "-File",
        script,
        "-Action",
        "Enable",
        "-Component",
        "Startup",
        "-StagingDirectory",
        script.parents[1],
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"staged": True, "Startup": "installed"}


def test_only_installed_login_shortcut_can_be_started(startup):
    script, shortcut = startup
    command = ("-File", script, "-Action", "Start")
    absent = invoke(*command)
    assert absent.returncode != 0 and b"dispatch" not in absent.stdout
    assert not shortcut.exists()
    install(script)
    prior = shortcut.read_bytes()
    started = invoke(*command)
    assert started.returncode == 0, started.stderr
    dispatch, result = started.stdout.splitlines()
    assert dispatch == b"dispatch"
    assert json.loads(result) == {"Startup": "installed", "request": "submitted"}
    for extra in (
        ("-StagingDirectory", script.parents[1]),
        ("-Component", "Notifications"),
        ("-Component", "All"),
        ("-Path", shortcut),
    ):
        denied = invoke(*command, *extra)
        assert denied.returncode != 0 and b"dispatch" not in denied.stdout
    assert shortcut.read_bytes() == prior
    assert not (script.parents[1] / "Programs").exists()


def test_foreign_startup_shortcut_is_preserved(startup):
    script, shortcut = startup
    install(script)
    change = script.parent / "change.ps1"
    change.write_text(
        """param($link)
$shortcut = (New-Object -ComObject WScript.Shell).CreateShortcut($link)
$shortcut.Arguments = '-m amo open'
$shortcut.Save()
""",
        encoding="ascii",
    )
    assert invoke("-File", change, shortcut).returncode == 0
    prior = shortcut.read_bytes()
    refused = invoke("-File", script, "-Action", "Start", "-Component", "Startup")
    assert refused.returncode != 0 and b"dispatch" not in refused.stdout
    assert b"belongs to another installation" in refused.stderr
    assert shortcut.read_bytes() == prior
