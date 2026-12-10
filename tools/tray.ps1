# 系統匣圖示：顯示 POS 是否正常，右鍵可以開啟頁面、重新啟動、關閉。由 start-pos.ps1 在背景啟動。
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
$created = $false
$mutex = New-Object System.Threading.Mutex($true, 'Local\CourtPOSTray', [ref]$created)
if (-not $created) { exit 0 }   # 已經有一個圖示

$root = Split-Path -Parent $PSScriptRoot
$port = if ($env:POS_PORT) { [int]$env:POS_PORT } else { 3200 }
$url = "http://localhost:$port"

function New-PosIcon([string]$hex) {
    $bmp = New-Object System.Drawing.Bitmap 32, 32
    $g = [System.Drawing.Graphics]::FromImage($bmp)
    $g.SmoothingMode = 'AntiAlias'
    $g.TextRenderingHint = 'AntiAliasGridFit'
    $g.Clear([System.Drawing.Color]::Transparent)
    $brush = New-Object System.Drawing.SolidBrush ([System.Drawing.ColorTranslator]::FromHtml($hex))
    $g.FillRectangle($brush, 1, 1, 30, 30)
    $pen = New-Object System.Drawing.Pen ([System.Drawing.Color]::White), 2
    $g.DrawRectangle($pen, 4, 4, 23, 23)
    $font = New-Object System.Drawing.Font 'Microsoft JhengHei', 13, ([System.Drawing.FontStyle]::Bold), ([System.Drawing.GraphicsUnit]::Pixel)
    $fmt = New-Object System.Drawing.StringFormat
    $fmt.Alignment = 'Center'; $fmt.LineAlignment = 'Center'
    $g.DrawString('羽', $font, [System.Drawing.Brushes]::White, (New-Object System.Drawing.RectangleF 0, 1, 32, 32), $fmt)
    $g.Dispose()
    return [System.Drawing.Icon]::FromHandle($bmp.GetHicon())
}
$iconOk = New-PosIcon '#1f5a44'
$iconBad = New-PosIcon '#b3401f'

function Test-Pos {
    try { $h = Invoke-RestMethod "http://127.0.0.1:$port/api/health" -TimeoutSec 2; return $h.app -eq 'courtpos' } catch { return $false }
}

$tray = New-Object System.Windows.Forms.NotifyIcon
$tray.Icon = $iconOk
$tray.Text = '羽球館 POS'
$tray.Visible = $true

$menu = New-Object System.Windows.Forms.ContextMenuStrip
$status = $menu.Items.Add('檢查中…'); $status.Enabled = $false
[void]$menu.Items.Add('-')
$open = $menu.Items.Add('開啟 POS')
$restart = $menu.Items.Add('重新啟動服務')
$logs = $menu.Items.Add('開啟日誌資料夾')
[void]$menu.Items.Add('-')
$quit = $menu.Items.Add('關閉 POS（停止服務）')
$tray.ContextMenuStrip = $menu

function Update-Status {
    if (Test-Pos) { $tray.Icon = $iconOk; $tray.Text = '羽球館 POS：運作中'; $status.Text = '● 運作中  ' + $url }
    else { $tray.Icon = $iconBad; $tray.Text = '羽球館 POS：沒有回應'; $status.Text = '● 沒有回應（可按「重新啟動服務」）' }
}

$open.add_Click({ Start-Process $url })
$tray.add_DoubleClick({ Start-Process $url })
$logs.add_Click({ Start-Process (Join-Path $root 'data\logs') })
$restart.add_Click({
    $tray.ShowBalloonTip(2000, '羽球館 POS', '正在重新啟動服務…', 'Info')
    & (Join-Path $PSScriptRoot 'stop-pos.ps1') -Quiet
    Start-Sleep -Milliseconds 800
    & (Join-Path $PSScriptRoot 'start-pos.ps1') -NoBrowser -Quiet
    Update-Status
})
$quit.add_Click({
    $ans = [System.Windows.Forms.MessageBox]::Show('確定要關閉 POS？關閉後櫃台就不能結帳，要再雙擊 start-pos.cmd 才會開。', '關閉 POS', 'YesNo', 'Question')
    if ($ans -eq 'Yes') {
        & (Join-Path $PSScriptRoot 'stop-pos.ps1') -Quiet
        $tray.Visible = $false
        [System.Windows.Forms.Application]::Exit()
    }
})

$timer = New-Object System.Windows.Forms.Timer
$timer.Interval = 10000
$timer.add_Tick({ Update-Status })
$timer.Start()
Update-Status

[System.Windows.Forms.Application]::Run()
$tray.Dispose()
$mutex.ReleaseMutex()
