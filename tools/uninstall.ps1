# 解除安裝羽球館 POS。由安裝資料夾的「解除安裝.cmd」、開始功能表或 Windows「設定 → 應用程式」呼叫。
# 先把自己複製到暫存資料夾再執行，才刪得掉安裝資料夾。營業資料預設備份到桌面。
param([string]$InstallDir, [switch]$FromTemp)
$ErrorActionPreference = 'Stop'
if (-not $InstallDir) { $InstallDir = Split-Path -Parent $PSScriptRoot }

if (-not $FromTemp) {
    $tmp = Join-Path $env:TEMP 'courtpos-uninstall.ps1'
    Copy-Item -LiteralPath $PSCommandPath -Destination $tmp -Force
    Start-Process -FilePath 'powershell.exe' -ArgumentList @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$tmp`"", '-InstallDir', "`"$InstallDir`"", '-FromTemp')
    exit 0
}

function Say($text, $color = 'Gray') { Write-Host $text -ForegroundColor $color }
Say '=== 解除安裝 羽球館 POS ===' 'Cyan'
Say "安裝位置：$InstallDir"
if (-not (Test-Path -LiteralPath (Join-Path $InstallDir 'start-pos.cmd'))) {
    Say '[錯誤] 這個資料夾看起來不是 POS 的安裝位置，沒有動任何東西。' 'Red'; Read-Host '按 Enter 結束'; exit 1
}
if ((Read-Host '確定要解除安裝？（Y/N）') -notmatch '^[Yy]') { Say '已取消，沒有動任何東西。'; Read-Host '按 Enter 結束'; exit 0 }

$data = Join-Path $InstallDir 'data'
$keepData = $true
if (Test-Path -LiteralPath $data) {
    Say ''
    Say '營業資料（交易、日結、商品、人員、備份）在 data 資料夾。'
    Say '  1 = 先搬到桌面保留，再解除安裝（預設，建議）'
    Say '  2 = 連資料一起永久刪除'
    if ((Read-Host '請選 1 或 2') -eq '2') {
        if ((Read-Host '永久刪除後無法復原。確定請輸入 DELETE') -ceq 'DELETE') { $keepData = $false }
        else { Say '沒有輸入 DELETE，改成保留資料。' 'Yellow' }
    }
}

# 1. 停止 POS、系統匣、開機自動啟動（只停命令列含安裝位置的程式，不包括自己）
Say '停止 POS…'
try { & (Join-Path $InstallDir 'tools\stop-pos.ps1') -Quiet } catch { }
Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -and $_.CommandLine -like "*$InstallDir*" -and $_.CommandLine -notlike '*courtpos-uninstall*' -and $_.ProcessId -ne $PID } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep -Seconds 1
$startup = Join-Path ([Environment]::GetFolderPath('Startup')) '羽球館 POS.lnk'
if (Test-Path -LiteralPath $startup) { Remove-Item -LiteralPath $startup -Force }

# 2. 資料
if ((Test-Path -LiteralPath $data) -and $keepData) {
    $dest = Join-Path ([Environment]::GetFolderPath('Desktop')) ('羽球館POS資料備份-' + (Get-Date -Format 'yyyyMMdd-HHmm'))
    Move-Item -LiteralPath $data -Destination $dest
    Say "[OK] 營業資料已搬到：$dest" 'Green'
    Say '     之後重新安裝，把這個資料夾的內容放回安裝位置的 data 資料夾即可接著用。'
}

# 3. 程式、捷徑、Windows 登記
try {
    Remove-Item -LiteralPath $InstallDir -Recurse -Force
} catch {
    Say "[警告] 有些檔案刪不掉（可能還開著）：$($_.Exception.Message)" 'Yellow'
    Say "       重新開機後手動刪除 $InstallDir 即可。" 'Yellow'
}
$desktopLink = Join-Path ([Environment]::GetFolderPath('Desktop')) '羽球館 POS.lnk'
if (Test-Path -LiteralPath $desktopLink) { Remove-Item -LiteralPath $desktopLink -Force }
$menu = Join-Path ([Environment]::GetFolderPath('Programs')) '羽球館 POS'
if (Test-Path -LiteralPath $menu) { Remove-Item -LiteralPath $menu -Recurse -Force }
Remove-Item -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\CourtPOS' -Recurse -Force -ErrorAction SilentlyContinue

Say ''
Say '[OK] 解除安裝完成。' 'Green'
Read-Host '按 Enter 關閉這個視窗'
Remove-Item -LiteralPath $PSCommandPath -Force -ErrorAction SilentlyContinue
