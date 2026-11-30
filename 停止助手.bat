@echo off
chcp 65001 >nul
title 停止 Dream

set "PORT=8000"
set "FOUND="

for /f "tokens=5" %%p in ('netstat -ano ^| findstr /r /c:":%PORT% .*LISTENING"') do (
    if not defined FOUND (
        taskkill /PID %%p /T /F >nul 2>&1
        set "FOUND=%%p"
        echo 已结束进程 PID %%p（端口 %PORT%）
    )
)

if not defined FOUND (
    echo 没有发现正在运行的助手（端口 %PORT% 无监听）。
)
echo.
pause
