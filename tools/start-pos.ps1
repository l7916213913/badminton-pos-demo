# 羽球館 POS：背景啟動服務（照舊版一鍵啟動的做法）
# 已經在跑就不重複啟動；port 被別的程式占用會說清楚；日誌寫在 data\logs\；系統匣會出現 POS 圖示。
param([switch]$NoBrowser, [switch]$Quiet)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$port = if ($env:POS_PORT) { [int]$env:POS_PORT } else { 3200 }
$url = "http://localhost:$port"
$logDir = Join-Path $root 'data\logs'
New-Item -ItemType Directory -Path $logDir -Force | Out-Null

function Say($text, $color = 'Gray') { if (-not $Quiet) { Write-Host $text -ForegroundColor $color } }

function Test-Pos {
    try {
        $h = Invoke-RestMethod "http://127.0.0.1:$port/api/health" -TimeoutSec 2
        return $h.app -eq 'courtpos' -and $h.status -eq 'ready'
    } catch { return $false }
}

function Test-Listening {
    return [bool](Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue)
}

function Find-Python {
    # 安裝版自帶 Python（python\python.exe），不用另外裝
    $bundled = Join-Path $root 'python\python.exe'
    if (Test-Path -LiteralPath $bundled) {
        $env:PYTHONHOME = $null; $env:PYTHONPATH = $null
        return $bundled
    }
    $py =Get-Command 'py' -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($py) {
        $exe = (& $py.Source -3 -c 'import sys;print(sys.executable)' 2>$null | Select-Object -First 1)
        if ($exe -and (Test-Path -LiteralPath $exe.Trim())) { return $exe.Trim() }
    }
    $python = Get-Command 'python' -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($python) { return $python.Source }
    throw '找不到 Python 3。請先安裝 Python（python.org），安裝時勾選「Add python.exe to PATH」。'
}

function Start-Tray {
    $trayScript = Join-Path $PSScriptRoot 'tray.ps1'
    $running = Get-CimInstance Win32_Process -Filter "Name = 'powershell.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -like '*tray.ps1*' }
    if (-not $running) {
        Start-Process -FilePath 'powershell.exe' -WindowStyle Hidden `
            -ArgumentList @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-STA', '-WindowStyle', 'Hidden', '-File', "`"$trayScript`"")
    }
}

Say '羽球館 POS 啟動中…' 'Cyan'
if (Test-Pos) {
    Say "[OK] POS 已經在執行：$url" 'Green'
} elseif (Test-Listening) {
    Say "[錯誤] Port $port 被別的程式占用，POS 沒有啟動。請關掉那個程式，或聯絡管理員。" 'Red'
    exit 2
} else {
    $python = Find-Python
    foreach ($name in 'server.out.log', 'server.err.log') {   # 日誌超過 5MB 換一個檔
        $f = Join-Path $logDir $name
        if ((Test-Path $f) -and (Get-Item $f).Length -gt 5MB) { Move-Item $f "$f.1" -Force }
    }
    $out = Join-Path $logDir 'server.out.log'
    $err = Join-Path $logDir 'server.err.log'
    $env:PYTHONIOENCODING = 'utf-8'
    $env:PYTHONUNBUFFERED = '1'
    $proc = Start-Process -FilePath $python -ArgumentList @('-m', 'server.app') -WorkingDirectory $root `
        -WindowStyle Hidden -PassThru -RedirectStandardOutput $out -RedirectStandardError $err
    $ok = $false
    for ($i = 0; $i -lt 40; $i++) {
        Start-Sleep -Milliseconds 500
        if (Test-Pos) { $ok = $true; break }
        if ($proc.HasExited) { break }
    }
    if (-not $ok) {
        Say "[錯誤] POS 啟動失敗，請看日誌：$err" 'Red'
        if (Test-Path $err) { Get-Content $err -Tail 15 -Encoding UTF8 | ForEach-Object { Say "  $_" 'DarkGray' } }
        exit 1
    }
    Say "[OK] POS 已在背景啟動：$url" 'Green'
}
Start-Tray
Say '[OK] 右下角系統匣有 POS 圖示：右鍵可以開啟、重新啟動、關閉。' 'Green'
if (-not $NoBrowser) { Start-Process $url }
exit 0
