@echo off
setlocal
call "%~dp0amo.cmd" codex-hook menu
set "AMO_RESULT=%errorlevel%"
pause
exit /b %AMO_RESULT%
