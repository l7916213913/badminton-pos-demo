# 羽球館 POS 安裝程式（不需要系統管理員）
# 程式與資料裝在 %LOCALAPPDATA%\CourtPOS；重裝或升級時保留原有資料（data 資料夾）。
param([string]$Target = (Join-Path $env:LOCALAPPDATA 'CourtPOS'))
$ErrorActionPreference = 'Stop'
$src = Join-Path $PSScriptRoot 'app'
$version = (Get-Content (Join-Path $src 'VERSION.txt') -Raw).Trim()
$appName = '羽球館 POS'

function Say($text, $color = 'Gray') { Write-Host $text -ForegroundColor $color }
function Fail($text) { Say "[錯誤] $text" 'Red'; Read-Host '按 Enter 結束'; exit 1 }

Say "=== $appName 安裝（版本 $version）===" 'Cyan'
Say "安裝位置：$Target"
if (-not (Test-Path (Join-Path $src 'python\python.exe'))) { Fail '安裝包不完整：找不到 app\python。請把整個壓縮檔解壓縮後再執行「安裝.cmd」。' }

# 1. 已經裝過：先停掉 POS 與系統匣
$upgrade = Test-Path (Join-Path $Target 'data\pos.sqlite')
if (Test-Path (Join-Path $Target 'tools\stop-pos.ps1')) {
    Say '偵測到舊版，先停止 POS…'
    try { & (Join-Path $Target 'tools\stop-pos.ps1') -Quiet } catch { }
}
Get-CimInstance Win32_Process -Filter "Name = 'powershell.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -like '*tray.ps1*' -and $_.CommandLine -like "*$Target*" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }

# 別的 POS（例如開發用的那份）占著 3200 port，裝好也開不起來
try {
    $port = if ($env:POS_PORT) { [int]$env:POS_PORT } else { 3200 }
    $h = Invoke-RestMethod "http://127.0.0.1:$port/api/health" -TimeoutSec 2
    if ($h.app -eq 'courtpos') {
        $p = Get-Process -Id $h.pid -ErrorAction SilentlyContinue
        if ($p -and $p.Path -and -not $p.Path.StartsWith($Target, [StringComparison]::OrdinalIgnoreCase)) {
            Fail "這台電腦已經有另一份 POS 在執行（$($p.Path)）。請先關掉那份（stop-pos.cmd 或系統匣「關閉 POS」）再安裝。"
        }
    }
} catch { }

# 2. 複製程式（data 另外處理）
New-Item -ItemType Directory -Path $Target -Force | Out-Null
Say '複製程式檔…'
& robocopy.exe $src $Target /E /XD (Join-Path $src 'data') /NFL /NDL /NJH /NJS /NP /R:2 /W:1 | Out-Null
if ($LASTEXITCODE -ge 8) { Fail "複製失敗（robocopy 代碼 $LASTEXITCODE）。請確認 POS 已關閉後再試一次。" }
if ($upgrade) {
    Say '[OK] 保留原有營業資料（data 資料夾沒有動）' 'Green'
} else {
    & robocopy.exe (Join-Path $src 'data') (Join-Path $Target 'data') /E /NFL /NDL /NJH /NJS /NP | Out-Null
    if ($LASTEXITCODE -ge 8) { Fail '複製初始資料失敗。' }
    Say '[OK] 建立初始資料：商品、測試帳號、權限設定' 'Green'
}
Get-ChildItem -LiteralPath $Target -Recurse -File -ErrorAction SilentlyContinue | Unblock-File -ErrorAction SilentlyContinue

# 3. 捷徑：桌面、開始功能表
$shell = New-Object -ComObject WScript.Shell
function New-Link($path, $file, $desc, $icon = $null) {
    $s = $shell.CreateShortcut($path)
    $s.TargetPath = $file
    $s.WorkingDirectory = $Target
    $s.Description = $desc
    if ($icon) { $s.IconLocation = $icon }
    $s.Save()
}
$icon = (Join-Path $Target 'python\pythonw.exe') + ',0'
$menu = Join-Path ([Environment]::GetFolderPath('Programs')) '羽球館 POS'
New-Item -ItemType Directory -Path $menu -Force | Out-Null
New-Link (Join-Path ([Environment]::GetFolderPath('Desktop')) '羽球館 POS.lnk') (Join-Path $Target 'start-pos.cmd') '啟動羽球館 POS' $icon
New-Link (Join-Path $menu '啟動 POS.lnk') (Join-Path $Target 'start-pos.cmd') '啟動羽球館 POS' $icon
New-Link (Join-Path $menu '停止 POS.lnk') (Join-Path $Target 'stop-pos.cmd') '停止羽球館 POS'
New-Link (Join-Path $menu '使用與解除安裝說明.lnk') (Join-Path $Target '安裝說明.txt') '安裝、測試帳號、解除安裝的說明'
New-Link (Join-Path $menu '解除安裝 POS.lnk') (Join-Path $Target '解除安裝.cmd') '解除安裝羽球館 POS'
Say '[OK] 已建立桌面捷徑「羽球館 POS」與開始功能表「羽球館 POS」資料夾' 'Green'

# 4. 登記到 Windows「設定 → 應用程式」，可以從那裡解除安裝
$key = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\CourtPOS'
New-Item -Path $key -Force | Out-Null
$size = [int]((Get-ChildItem -LiteralPath $Target -Recurse -File -ErrorAction SilentlyContinue | Measure-Object Length -Sum).Sum / 1KB)
$values = @{
    DisplayName = $appName; DisplayVersion = $version; Publisher = '羽球館'
    InstallLocation = $Target; DisplayIcon = (Join-Path $Target 'python\pythonw.exe')
    UninstallString = "powershell.exe -NoProfile -ExecutionPolicy Bypass -File `"$(Join-Path $Target 'tools\uninstall.ps1')`""
}
foreach ($k in $values.Keys) { Set-ItemProperty -Path $key -Name $k -Value $values[$k] }
Set-ItemProperty -Path $key -Name NoModify -Value 1 -Type DWord
Set-ItemProperty -Path $key -Name NoRepair -Value 1 -Type DWord
Set-ItemProperty -Path $key -Name EstimatedSize -Value $size -Type DWord
Say '[OK] 已登記到 Windows「設定 → 應用程式」' 'Green'

# 5. 開機自動啟動（可選）
$ans = Read-Host '要不要設定 Windows 登入後自動啟動 POS？櫃台電腦建議要（Y/N，預設 N）'
if ($ans -match '^[Yy]') { & (Join-Path $Target 'tools\install-autostart.ps1') }

# 6. 啟動
Say ''
& (Join-Path $Target 'tools\start-pos.ps1')
if ($LASTEXITCODE -ne 0) { Fail "POS 沒有啟動成功，請看 $Target\data\logs\server.err.log" }
Say ''
Say "安裝完成。以後用桌面的「羽球館 POS」啟動；說明在 $Target\安裝說明.txt" 'Cyan'
Read-Host '按 Enter 關閉這個視窗'
