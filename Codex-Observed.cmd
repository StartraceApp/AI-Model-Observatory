@echo off
setlocal
chcp 65001 >nul
set "PYTHONUTF8=1"
if not exist "%~dp0.venv\Scripts\python.exe" (
  echo Please run Install-AMO.cmd first.
  pause
  exit /b 1
)
"%~dp0.venv\Scripts\python.exe" -I -B -X utf8 -m amo.observed launch
if errorlevel 1 (
  pause
  exit /b 1
)
timeout /t 5 >nul
