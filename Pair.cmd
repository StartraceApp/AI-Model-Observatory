@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
if not exist "%~dp0.venv\Scripts\amo.exe" (
  echo 请先双击 Start.cmd 安装星鉴，默认浏览器会自动连接。
  pause
  exit /b 1
)
echo 正在确认星鉴已启动。请在浏览器打开下方本机地址。
call "%~dp0amo.cmd" start
if errorlevel 1 goto failed
echo 在面板输入下方的一次性配对码。五分钟内有效，请勿分享。
call "%~dp0amo.cmd" pair
if errorlevel 1 goto failed
pause
exit /b 0
:failed
echo 未能生成配对码。请按上方提示操作后重新双击 Pair.cmd。
pause
exit /b 1
