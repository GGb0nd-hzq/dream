@echo off
title Dream
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1"
echo.
echo Dream service stopped. You can close this window.
pause
