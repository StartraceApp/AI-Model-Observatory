@echo off
setlocal EnableExtensions
chcp 65001 >nul
pushd "%~dp0"
if errorlevel 1 exit /b 1
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "UV_PROJECT_ENVIRONMENT=%~dp0.venv"
set "PY=%~dp0.venv\Scripts\python.exe"
echo 星鉴 Startrace - Windows 本地安装
if not exist "web\dist\index.html" (
  echo 请使用包含网页资源的完整发行包。源码开发请运行 amo.cmd install。
  goto fail
)
if exist "%PY%" goto verify
where uv.exe >nul 2>nul
if not errorlevel 1 (
  uv sync --locked --no-dev --system-certs --python 3.12
  if errorlevel 1 goto fail
  goto verify
)
where py.exe >nul 2>nul
if errorlevel 1 (
  echo 请先安装 uv 或 Python 3.12，并启用 Python Launcher。
  goto fail
)
py.exe -3.12 -m venv .venv
if errorlevel 1 goto fail
"%PY%" -m pip install --disable-pip-version-check -e .
if errorlevel 1 goto fail
:verify
"%PY%" -I -B -X utf8 -c "from pathlib import Path; import amo, fastapi, httpx, psutil; assert Path(amo.__file__).resolve().parent == (Path.cwd() / 'amo').resolve()"
if errorlevel 1 (
  echo 当前环境与项目不匹配。请用新的空目录完整解压，再运行本程序。
  goto fail
)
if not exist ".venv\Scripts\amo.exe" goto fail
"%PY%" -I -B -X utf8 -m amo.reference_setup
if errorlevel 1 goto fail
echo.
echo 本机安装完成。下列功能均可选，默认不更改你的 Codex 和 Windows 设置。
choice /C YN /N /M "是否启用当前用户的回复特征监控？仅保存特征与型号，不开启原文保存 [Y/N] "
if not "%errorlevel%"=="1" goto finish
:enable
"%PY%" -I -B -X utf8 -m amo monitor enable >nul
if errorlevel 1 goto fail
choice /C YN /N /M "是否安装 Codex 回复旁的指标链接？安装后需在 Codex 中审核钩子 [Y/N] "
if not "%errorlevel%"=="1" goto windows
"%PY%" -I -B -X utf8 -m amo codex-hook install
if errorlevel 1 echo 未覆盖已有钩子，请用 Codex-Hook.cmd 查看状态。
:windows
choice /C YN /N /M "是否注册 Windows 登录自启和系统通知？只作用于当前用户 [Y/N] "
if not "%errorlevel%"=="1" goto finish
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\windows-autostart.ps1" -Action Enable
if errorlevel 1 echo 未注册自动启动或通知，请查看 docs\windows-monitor.md
:finish
echo.
echo 使用 Start.cmd 打开星鉴，自动更新在设置里启用。
echo 日常回执可双击 Codex-Receipts.cmd 一次设置。单次试用可用 Codex-Observed.cmd。
echo 说明位于 docs\observed-codex.md。
popd
pause
exit /b 0
:fail
echo 安装未完成。请检查 Python 环境、目录权限和依赖下载。
popd
pause
exit /b 1
