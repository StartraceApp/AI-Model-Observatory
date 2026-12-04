@echo off
setlocal
set "PYTHONPATH=%~dp0;%PYTHONPATH%"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
chcp 65001 >nul
set "AMO_PY=%~dp0.venv\Scripts\python.exe"
if /i "%~1"=="install" goto install
if not exist "%AMO_PY%" (
  echo Run amo.cmd install first.
  exit /b 1
)
"%AMO_PY%" -m amo %*
exit /b %errorlevel%
:install
pushd "%~dp0"
uv sync --locked --system-certs --python 3.12
if errorlevel 1 exit /b 1
"%AMO_PY%" -m amo install
set "AMO_RESULT=%errorlevel%"
popd
exit /b %AMO_RESULT%
