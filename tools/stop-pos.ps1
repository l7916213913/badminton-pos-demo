# 停止 POS 服務（系統匣「關閉 POS」也是呼叫這支）
param([switch]$Quiet)
$root = Split-Path -Parent $PSScriptRoot
$port = if ($env:POS_PORT) { [int]$env:POS_PORT } else { 3200 }
$pidFile = Join-Path $root 'data\pos.pid'
$stopped = $false
if (Test-Path $pidFile) {
    $procId = [int](Get-Content $pidFile -Raw).Trim()
    $p = Get-Process -Id $procId -ErrorAction SilentlyContinue
    if ($p -and $p.ProcessName -like 'python*') { Stop-Process -Id $procId -Force; $stopped = $true }
    Remove-Item $pidFile -Force -ErrorAction SilentlyContinue
}
if (-not $stopped) {
    # 沒有 pid 檔時，用 port 找；只停 python，不誤殺別的程式
    $conn = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($conn) {
        $p = Get-Process -Id $conn.OwningProcess -ErrorAction SilentlyContinue
        if ($p -and $p.ProcessName -like 'python*') { Stop-Process -Id $p.Id -Force; $stopped = $true }
    }
}
if (-not $Quiet) { if ($stopped) { Write-Host '[OK] POS 已停止' -ForegroundColor Green } else { Write-Host 'POS 本來就沒有在執行' } }
