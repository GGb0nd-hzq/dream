$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
$venvPy = Join-Path $root "server\.venv\Scripts\python.exe"
$port = 8000

$listener = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue
if ($listener) {
    $owners = ($listener | Select-Object -ExpandProperty OwningProcess -Unique) -join ", "
    Write-Host "[错误] 端口 $port 已被占用（PID: $owners）。" -ForegroundColor Red
    Write-Host "请先运行「停止助手.bat」结束旧实例，再重新启动本程序。" -ForegroundColor Red
    exit 1
}

if (-not (Test-Path $venvPy)) {
    Write-Host "[1/4] 首次运行：创建虚拟环境 server\.venv ..." -ForegroundColor Cyan
    $created = $false
    if (Get-Command py -ErrorAction SilentlyContinue) {
        & py -m venv (Join-Path $root "server\.venv")
        if (Test-Path $venvPy) { $created = $true }
    }
    if (-not $created -and (Get-Command python -ErrorAction SilentlyContinue)) {
        & (Get-Command python).Source -m venv (Join-Path $root "server\.venv")
        if (Test-Path $venvPy) { $created = $true }
    }
    if (-not $created) {
        Write-Host "[错误] 虚拟环境创建失败：请安装 Python 3.11+（https://www.python.org/downloads/）后重试。" -ForegroundColor Red
        exit 1
    }
} else {
    Write-Host "[1/4] 虚拟环境已就绪" -ForegroundColor Green
}

$mirror = "https://mirrors.aliyun.com/pypi/simple/"
Write-Host "[2/4] 检查依赖 ..." -ForegroundColor Cyan
$ErrorActionPreference = "Continue"
& $venvPy -c "import fastapi, uvicorn, httpx, qrcode" 2>$null
$depsOk = ($LASTEXITCODE -eq 0)
$ErrorActionPreference = "Stop"
if (-not $depsOk) {
    Write-Host "      依赖缺失，正在安装（首次约 1-2 分钟）..."
    & $venvPy -m pip install --disable-pip-version-check -q -i $mirror -r (Join-Path $root "requirements.txt")
    if ($LASTEXITCODE -ne 0) {
        Write-Host "[错误] 依赖安装失败，请检查网络后重试。" -ForegroundColor Red
        exit 1
    }
}

Write-Host "[3/4] 启动 Dream 服务（127.0.0.1:$port，按 Ctrl+C 停止）..." -ForegroundColor Cyan
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"

if (-not $env:DREAM_NO_BROWSER) {
    Start-Job -ScriptBlock {
        Start-Sleep -Seconds 2
        Start-Process "http://127.0.0.1:8000"
    } | Out-Null
    Write-Host "[4/4] 浏览器将自动打开 http://127.0.0.1:$port" -ForegroundColor Green
} else {
    Write-Host "[4/4] 已设置 DREAM_NO_BROWSER，跳过自动打开浏览器" -ForegroundColor Green
}

Set-Location (Join-Path $root "server")
& $venvPy -m uvicorn app.main:app --host 127.0.0.1 --port $port --timeout-keep-alive 75 --no-access-log
