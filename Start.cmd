@echo off
if not exist "%~dp0.venv\Scripts\python.exe" (
  call "%~dp0amo.cmd" install
  if errorlevel 1 goto done
)
call "%~dp0amo.cmd" open
:done
pause
