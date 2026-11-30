@echo off
title Dream - Stop
powershell -NoProfile -Command "$c = Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique; if ($c) { $c | ForEach-Object { Stop-Process -Id $_ -Force -ErrorAction SilentlyContinue }; Write-Host ('Dream stopped, PID: ' + ($c -join ', ')) } else { Write-Host 'Dream is not running (port 8000 is free).' }"
echo.
pause
