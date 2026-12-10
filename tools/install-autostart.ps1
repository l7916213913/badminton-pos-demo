# 設定（或取消）Windows 登入後自動在背景啟動 POS：在「啟動」資料夾放一個捷徑。
param([switch]$Remove)
$root = Split-Path -Parent $PSScriptRoot
$startup = [Environment]::GetFolderPath('Startup')
$link = Join-Path $startup '羽球館 POS.lnk'
if ($Remove) {
    if (Test-Path $link) { Remove-Item $link -Force; Write-Host '[OK] 已取消開機自動啟動' -ForegroundColor Green } else { Write-Host '本來就沒有設定開機自動啟動' }
    exit 0
}
$shell = New-Object -ComObject WScript.Shell
$s = $shell.CreateShortcut($link)
$s.TargetPath = 'powershell.exe'
$s.Arguments = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$(Join-Path $PSScriptRoot 'start-pos.ps1')`" -NoBrowser -Quiet"
$s.WorkingDirectory = $root
$s.WindowStyle = 7
$s.Description = '羽球館 POS：登入後在背景啟動'
$s.Save()
Write-Host "[OK] 已設定開機自動啟動：$link" -ForegroundColor Green
