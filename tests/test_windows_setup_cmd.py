"""Exercise Windows entry points in a disposable ZIP layout without installing anything."""

import os
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(os.name != "nt", reason="cmd.exe launchers")
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def installer(tmp_path):
    root = tmp_path / "星鉴 (local)"
    (root / "web/dist").mkdir(parents=True)
    (root / "web/dist/index.html").touch()
    (root / ".venv/Scripts").mkdir(parents=True)
    (root / "Microsoft/WindowsApps").mkdir(parents=True)
    (root / "Microsoft/WindowsApps/winget.exe").touch()
    (root / "Microsoft/WinGet/Links").mkdir(parents=True)
    # No external installer, package tool or Python command may run in this test.
    source = (ROOT / "Install-AMO.cmd").read_text(encoding="utf-8")
    for token, name in (
        ('"%WINGET_EXE%" install', "winget install"),
        ('"%UV_EXE%" sync', "uv sync"),
        ('"%%~P" -I', "python -I"),
        ('"%PY%" -', "venv -"),
        ("py.exe -3.12", "launcher -3.12"),
        ("    uv sync --locked", "uv sync --locked"),
    ):
        assert token in source
        source = source.replace(token, "call stub.cmd " + name)
    (root / "Install-AMO.cmd").write_text(source, encoding="utf-8")
    for name in ("Start.cmd", "Pair.cmd"):
        (root / name).write_bytes((ROOT / name).read_bytes())
    (root / "amo.cmd").write_text(
        "@echo launcher %*\n@exit /b %OPEN_RESULT%\n", encoding="ascii"
    )
    (root / "stub.cmd").write_text(
        r"""@echo off
echo stub %1 %2
if "%1"=="winget" type nul > "%UV_TARGET%"
if "%1"=="uv" type nul > .venv\Scripts\amo.exe
if "%1"=="python" type nul > .venv\Scripts\amo.exe
if "%8"=="open" exit /b %OPEN_RESULT%
exit /b 0
""",
        encoding="ascii",
    )
    system = Path(os.environ["SystemRoot"]) / "System32"

    def run(key="N", script="Start.cmd", result=0, portable=False):
        uv_path = root / "Microsoft/WinGet/Links/uv.exe"
        if portable:
            uv_path = (
                root
                / "Microsoft/WinGet/Packages/astral-sh.uv_Microsoft.Winget.Source_8wekyb3d8bbwe/uv.exe"
            )
            uv_path.parent.mkdir(parents=True)
        proc = subprocess.run(
            [str(system / "cmd.exe"), "/d", "/c", script],
            cwd=root,
            env={
                **os.environ,
                "PATH": str(system),
                "LOCALAPPDATA": str(root),
                "ProgramFiles": str(root),
                "OPEN_RESULT": str(result),
                "UV_TARGET": str(uv_path),
            },
            input=key.encode(),
            capture_output=True,
            check=False,
            timeout=10,
        )
        return proc.returncode, proc.stdout.decode("utf-8", errors="replace")

    return root, run


@pytest.mark.parametrize("key", ["N", ""])
def test_missing_runtime_offer_never_installs_by_default(installer, key):
    _, run = installer
    status, text = run(key)
    assert status != 0 and "docs.astral.sh" in text
    assert "stub " not in text


@pytest.mark.parametrize("portable", [False, True])
def test_winget_confirmation_continues_in_same_window(installer, portable):
    _, run = installer
    status, text = run("Y", portable=portable)
    assert status == 0, text
    assert text.index("stub winget install") < text.index("stub uv sync")
    assert "星鉴已安装" in text


def test_standalone_python_without_launcher_and_failed_open(installer):
    root, run = installer
    python = root / "Programs/Python/Python312/python.exe"
    python.parent.mkdir(parents=True)
    python.touch()
    status, text = run(result=2)
    assert status != 0 and "stub python -I" in text and "stub winget" not in text
    assert "无需重新安装" in text and "安装未完成" not in text


def test_pairing_starts_service_before_requesting_code(installer):
    root, run = installer
    status, text = run(script="Pair.cmd")
    assert status != 0 and "Start.cmd" in text and "launcher" not in text
    (root / ".venv/Scripts/amo.exe").touch()
    status, text = run(script="Pair.cmd")
    assert status == 0 and text.index("launcher start") < text.index("launcher pair")
    status, text = run(script="Pair.cmd", result=1)
    assert status != 0 and "launcher start" in text and "launcher pair" not in text
