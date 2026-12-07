@echo off
setlocal
title ReliAI - One-Click Launcher
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\start_reliai.ps1" %*
set "EXIT_CODE=%ERRORLEVEL%"
echo.
if not "%EXIT_CODE%"=="0" (
    echo [ReliAI] Startup exited with code %EXIT_CODE%. See details above.
)
pause
exit /b %EXIT_CODE%
