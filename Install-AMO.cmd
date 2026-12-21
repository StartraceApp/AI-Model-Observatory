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
echo 星鉴已安装。
"%PY%" -I -B -X utf8 -m amo.setup_options
if errorlevel 1 goto fail
echo 以后可双击 Start.cmd 打开星鉴。登录启动、通知和回复链接都能在「数据与设置」里调整。
popd
pause
exit /b 0
:incomplete
echo 请使用包含完整面板资源的发行包或完整源码。
:fail
echo 安装未完成。请检查 Python 环境、目录权限和依赖下载。
popd
pause
exit /b 1
