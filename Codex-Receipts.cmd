@echo off
setlocal
chcp 65001 >nul
if not exist "%~dp0.venv\Scripts\python.exe" (
  echo Please run Install-AMO.cmd first.
  pause
  exit /b 1
)
"%~dp0.venv\Scripts\python.exe" -I -B -X utf8 -m amo.receipt_setup menu
set "AMO_RESULT=%errorlevel%"
pause
exit /b %AMO_RESULT%
