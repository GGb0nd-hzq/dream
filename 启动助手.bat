@echo off
chcp 65001 >nul
title Dream
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1"
echo.
echo 服务已停止。窗口可直接关闭。
pause
