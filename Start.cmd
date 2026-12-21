@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
if not exist "%~dp0.venv\Scripts\python.exe" goto install
if not exist "%~dp0.venv\Scripts\amo.exe" goto install
echo 正在启动星鉴并连接本机面板…
call "%~dp0amo.cmd" open
if errorlevel 1 (
  pause
  exit /b 1
)
exit /b 0
:install
  call "%~dp0Install-AMO.cmd"
  exit /b %errorlevel%
