@echo off
setlocal EnableExtensions DisableDelayedExpansion
chcp 65001 >nul
pushd "%~dp0"
if errorlevel 1 exit /b 1
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "UV_PROJECT_ENVIRONMENT=%~dp0.venv"
set "PY=%~dp0.venv\Scripts\python.exe"
echo 星鉴 Startrace - Windows 本地安装
if exist "web\dist\index.html" goto runtime
if exist "startrace-release.json" goto incomplete
if not exist "web\pnpm-lock.yaml" goto incomplete
where pnpm.cmd >nul 2>nul
if errorlevel 1 (
  echo 源码安装需要 Node.js 和 pnpm。使用完整发行包可跳过这一步。
  goto fail
)
echo 正在构建星鉴设置和监控面板…
call pnpm.cmd --dir web install --frozen-lockfile
if errorlevel 1 goto fail
call pnpm.cmd --dir web run build
if errorlevel 1 goto fail
if not exist "web\dist\index.html" goto incomplete
:runtime
rem Do not inherit a different application's private build cache.
if defined UV_CACHE_DIR if not defined UV_NO_CACHE set "UV_CACHE_DIR=%~dp0.runtime\uv-cache"
if exist "%PY%" if exist ".venv\Scripts\amo.exe" goto verify
if exist "%PY%" (
  echo 上次安装未完成，正在补齐所需组件…
)
set "UV_EXE=uv.exe"
where uv.exe >nul 2>nul
if not errorlevel 1 goto sync
set "UV_EXE=%LOCALAPPDATA%\Microsoft\WinGet\Links\uv.exe"
if exist "%UV_EXE%" goto sync
rem Check the requested version before creating the environment. Do not trigger Store aliases.
where py.exe >nul 2>nul
if errorlevel 1 goto python
py.exe -3.12 -I -c "import sys; sys.exit(sys.version_info[:2] != (3, 12))" >nul 2>nul
if errorlevel 1 goto python
py.exe -3.12 -m venv .venv
if errorlevel 1 goto fail
goto pip
:python
for %%E in (python.exe) do set "PY_EXE=%%~$PATH:E"
if /i "%PY_EXE%"=="%LOCALAPPDATA%\Microsoft\WindowsApps\python.exe" set "PY_EXE="
for %%P in ("%PY_EXE%" "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" "%ProgramFiles%\Python312\python.exe") do (
  if exist "%%~P" (
    "%%~P" -I -c "import sys; sys.exit(sys.version_info[:2] != (3, 12))" >nul 2>nul
    if not errorlevel 1 (
      "%%~P" -I -m venv .venv
      if errorlevel 1 goto fail
      goto pip
    )
  )
)
echo 未找到 uv 或 Python 3.12。运行星鉴需要其中一项。
set "WINGET_EXE=%LOCALAPPDATA%\Microsoft\WindowsApps\winget.exe"
if not exist "%WINGET_EXE%" goto runtime_help
echo 可使用 Windows 包管理器为当前用户安装 uv，由 uv 下载 Python 3.12 和星鉴依赖。
choice /C YN /N /M "按 Y 联网安装并继续，按 N 退出。"
if not "%errorlevel%"=="1" goto runtime_help
"%WINGET_EXE%" install --id=astral-sh.uv -e --source winget --scope user
if errorlevel 1 goto runtime_help
if exist "%UV_EXE%" goto sync
rem Some Windows installations do not create portable links or refresh this shell's PATH.
set "UV_EXE=%LOCALAPPDATA%\Microsoft\WinGet\Packages\astral-sh.uv_Microsoft.Winget.Source_8wekyb3d8bbwe\uv.exe"
if exist "%UV_EXE%" goto sync
set "UV_EXE=uv.exe"
where uv.exe >nul 2>nul
if errorlevel 1 goto runtime_help
:sync
echo 正在准备 Python 3.12 和星鉴依赖，首次下载可能需要几分钟…
"%UV_EXE%" sync --locked --no-dev --inexact --system-certs --python 3.12
if errorlevel 1 goto fail
goto verify
:runtime_help
echo 可从 https://docs.astral.sh/uv/getting-started/installation/ 安装 uv。
echo 若已装好，请关闭此窗口，重新双击 Start.cmd 继续。
popd
pause
exit /b 1
:pip
echo 正在准备星鉴依赖，首次下载可能需要几分钟…
"%PY%" -m pip install --disable-pip-version-check -e .
if errorlevel 1 goto fail
:verify
"%PY%" -I -B -X utf8 -c "from pathlib import Path; import amo, fastapi, httpx, psutil; assert Path(amo.__file__).resolve().parent == (Path.cwd() / 'amo').resolve()"
if errorlevel 1 (
  echo 当前环境与项目不匹配。请用新的空目录完整解压，再运行本程序。
  goto fail
)
if not exist ".venv\Scripts\amo.exe" goto fail
"%PY%" -I -B -X utf8 -c "import playwright.sync_api" 2>nul
if errorlevel 1 (
  echo 正在补齐本版本所需的网页检测组件…
  where uv.exe >nul 2>nul
  if errorlevel 1 (
    "%PY%" -m pip install --disable-pip-version-check -e .
  ) else (
    uv sync --locked --no-dev --inexact --system-certs --python 3.12
  )
  if errorlevel 1 goto fail
  "%PY%" -I -B -X utf8 -c "import playwright.sync_api"
  if errorlevel 1 goto fail
)
"%PY%" -I -B -X utf8 -m amo.reference_setup
if errorlevel 1 goto fail
echo.
echo 星鉴已安装。正在打开面板，首次使用请点击「一键启用」。
"%PY%" -I -B -X utf8 -m amo open
if errorlevel 1 goto open_failed
popd
exit /b 0
:open_failed
echo 星鉴已安装，无需重新安装。请按上方提示操作，也可以双击 Start.cmd 重试。
popd
pause
exit /b 1
:incomplete
echo 请使用包含完整面板资源的发行包或完整源码。
:fail
echo 安装未完成。请检查 Python 环境、目录权限和网络，然后双击 Install-AMO.cmd 继续。
popd
pause
exit /b 1
