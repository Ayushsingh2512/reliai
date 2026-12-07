@echo off
setlocal
title ReliAI - Stop Stack
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\stop_reliai.ps1" %*
set "EXIT_CODE=%ERRORLEVEL%"
echo.
pause
exit /b %EXIT_CODE%
