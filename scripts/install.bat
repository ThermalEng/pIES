@echo off
chcp 65001 >nul
setlocal
echo.
echo 正在启动 pIES Windows 一键安装程序...
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" %*
set "EXIT_CODE=%ERRORLEVEL%"
echo.
if not "%EXIT_CODE%"=="0" (
  echo [提示] 安装过程遇到错误（退出码 %EXIT_CODE%），请查看上方提示信息。
)
pause
exit /b %EXIT_CODE%
