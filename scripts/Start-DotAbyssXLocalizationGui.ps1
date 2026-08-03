[CmdletBinding()]
param(
    [string]$GameRoot = 'G:\DMMGame\dotabyss_x_cl',
    [switch]$Probe
)

$ErrorActionPreference = 'Stop'
$resolvedGameRoot = [System.IO.Path]::GetFullPath($GameRoot)
$projectRoot = Split-Path -Parent $PSScriptRoot
$workspaceRoot = Split-Path -Parent $projectRoot
$runtimeRoot = Join-Path $workspaceRoot 'translation-work\runtime-live'
$queuePath = Join-Path $runtimeRoot 'queue.jsonl'
$resourceStatePath = Join-Path $runtimeRoot 'resource-state.json'
$watcherScript = Join-Path $PSScriptRoot 'watch_runtime_translation.py'
$overlayScript = Join-Path $PSScriptRoot 'session_resource_overlay.py'
$fontModeScript = Join-Path $PSScriptRoot 'Set-DotAbyssXFontMode.ps1'
$python = Join-Path $env:LOCALAPPDATA 'CodexTools\dotabyss-localization\.venv\Scripts\python.exe'
$fontModePath = Join-Path $resolvedGameRoot 'AutoTranslator\Fonts\DotAbyssX.font-mode.txt'
$bridgePath = Join-Path $resolvedGameRoot 'Mods\DotAbyssXZhFontBridge.dll'

function Get-ExactProcess {
    param([Parameter(Mandatory)][ValidateSet('game', 'watcher', 'luna', 'overlay')][string]$Kind)

    if ($Kind -eq 'game') {
        return @(Get-Process -Name 'ドットアビスX' -ErrorAction SilentlyContinue)
    }

    $needle = switch ($Kind) {
        'watcher' { 'watch_runtime_translation.py' }
        'luna' { 'run_luna_translation_worker.py' }
        'overlay' { 'session_resource_overlay.py arm' }
    }
    return @(
        Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
            Where-Object {
                $_.Name -eq 'python.exe' -and
                $_.CommandLine -like ('*' + $needle + '*') -and
                $_.CommandLine -like ('*' + $resolvedGameRoot + '*')
            }
    )
}

function Get-QueueSummary {
    $total = 0
    $pending = 0
    $translating = 0
    $reviewed = 0
    $failed = 0
    $uiTotal = 0
    $uiPending = 0
    $uiTranslating = 0
    $uiReviewed = 0
    if (Test-Path -LiteralPath $queuePath -PathType Leaf) {
        foreach ($line in [System.IO.File]::ReadLines($queuePath, [System.Text.Encoding]::UTF8)) {
            if ([string]::IsNullOrWhiteSpace($line)) {
                continue
            }
            try {
                $row = $line | ConvertFrom-Json
                $total++
                $isUi = @($row.notes | Where-Object { [string]$_ -like 'downloaded-ui:*' }).Count -gt 0
                if ($isUi) {
                    $uiTotal++
                }
                switch ([string]$row.status) {
                    'reviewed' {
                        $reviewed++
                        if ($isUi) { $uiReviewed++ }
                    }
                    'failed' { $failed++ }
                    'translating' {
                        $translating++
                        if ($isUi) { $uiTranslating++ }
                    }
                    default {
                        $pending++
                        if ($isUi) { $uiPending++ }
                    }
                }
            }
            catch {
                $failed++
            }
        }
    }
    return [ordered]@{
        total = $total
        reviewed = $reviewed
        pending = $pending
        translating = $translating
        outstanding = $pending + $translating
        failed = $failed
        uiTotal = $uiTotal
        uiReviewed = $uiReviewed
        uiPending = $uiPending
        uiTranslating = $uiTranslating
        path = $queuePath
    }
}

function Get-OverlaySummary {
    if (-not (Test-Path -LiteralPath $python -PathType Leaf) -or
        -not (Test-Path -LiteralPath $overlayScript -PathType Leaf)) {
        return [ordered]@{
            available = $false
            entryCount = 0
            appliedCount = 0
            missingCount = 0
            error = '会话资源覆盖工具不可用'
        }
    }
    try {
        $raw = (& $python $overlayScript inspect --game-root $resolvedGameRoot 2>$null) -join [Environment]::NewLine
        $result = $raw | ConvertFrom-Json
        return [ordered]@{
            available = $true
            entryCount = [int]$result.entryCount
            appliedCount = [int]$result.alreadyAppliedCount
            missingCount = [int]$result.entryCount - [int]$result.alreadyAppliedCount
            error = $null
        }
    }
    catch {
        return [ordered]@{
            available = $false
            entryCount = 0
            appliedCount = 0
            missingCount = 0
            error = $_.Exception.Message
        }
    }
}

function Get-LatestWatcherState {
    $latest = Get-ChildItem -LiteralPath $runtimeRoot -Filter 'watcher-*.out.log' -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTime -Descending |
        Select-Object -First 1
    if (-not $latest) {
        return $null
    }
    $lines = @(Get-Content -LiteralPath $latest.FullName -Tail 30 -Encoding UTF8 -ErrorAction SilentlyContinue)
    [array]::Reverse($lines)
    foreach ($line in $lines) {
        if ($line.TrimStart().StartsWith('{')) {
            try {
                return $line | ConvertFrom-Json
            }
            catch {
                continue
            }
        }
    }
    return $null
}

function Get-StatusSnapshot {
    param([switch]$Deep)

    $gameProcesses = @(Get-ExactProcess -Kind game)
    $watcherProcesses = @(Get-ExactProcess -Kind watcher)
    $lunaProcesses = @(Get-ExactProcess -Kind luna)
    $overlayProcesses = @(Get-ExactProcess -Kind overlay)
    $queue = Get-QueueSummary
    $fontMode = 'Unknown'
    if (Test-Path -LiteralPath $fontModePath -PathType Leaf) {
        $fontMode = ([System.IO.File]::ReadAllText($fontModePath, [System.Text.Encoding]::UTF8)).Trim()
    }
    if ($Deep -or -not $script:LastOverlaySummary) {
        $script:LastOverlaySummary = Get-OverlaySummary
    }
    $latestWatcher = Get-LatestWatcherState

    return [ordered]@{
        generatedAt = (Get-Date).ToString('o')
        game = [ordered]@{
            running = $gameProcesses.Count -gt 0
            processIds = @($gameProcesses | ForEach-Object { $_.Id })
        }
        bridge = [ordered]@{
            installed = Test-Path -LiteralPath $bridgePath -PathType Leaf
            path = $bridgePath
        }
        font = [ordered]@{
            mode = $fontMode
            hotReload = $true
            configPath = $fontModePath
        }
        watcher = [ordered]@{
            running = $watcherProcesses.Count -gt 0
            processIds = @($watcherProcesses | ForEach-Object { $_.ProcessId })
            lastTriggerStatus = if ($latestWatcher) { [string]$latestWatcher.lunaTriggerStatus } else { 'unknown' }
        }
        luna = [ordered]@{
            running = $lunaProcesses.Count -gt 0
            processIds = @($lunaProcesses | ForEach-Object { $_.ProcessId })
            fastMode = $true
            batchSize = 100
            interactiveBatchSize = 10
            reasoningEffort = 'low'
        }
        queue = $queue
        overlay = $script:LastOverlaySummary
        overlayWorker = [ordered]@{
            running = $overlayProcesses.Count -gt 0
            processIds = @($overlayProcesses | ForEach-Object { $_.ProcessId })
        }
        safety = [ordered]@{
            resourceMutationAllowed = $gameProcesses.Count -eq 0
            gameLaunchOwnedByUser = $true
        }
    }
}

function Start-TranslationWatcher {
    if (@(Get-ExactProcess -Kind watcher).Count -gt 0) {
        return
    }
    if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
        throw "找不到本机翻译 Python：$python"
    }
    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
    $outLog = Join-Path $runtimeRoot "watcher-$stamp.out.log"
    $errLog = Join-Path $runtimeRoot "watcher-$stamp.err.log"
    $arguments = @(
        $watcherScript,
        '--game-root', $resolvedGameRoot,
        '--queue', $queuePath,
        '--scan-downloaded-resources',
        '--resource-state', $resourceStatePath,
        '--scan-downloaded-textures',
        '--watch',
        '--auto-translate-with-luna',
        '--luna-concurrency', '8'
    )
    Start-Process -FilePath $python -ArgumentList $arguments -WindowStyle Hidden `
        -RedirectStandardOutput $outLog -RedirectStandardError $errLog | Out-Null
}

function Stop-TranslationWatcher {
    $processes = @(Get-ExactProcess -Kind watcher | Sort-Object ProcessId -Descending)
    foreach ($process in $processes) {
        try {
            Stop-Process -Id $process.ProcessId -Force -ErrorAction Stop
        }
        catch [Microsoft.PowerShell.Commands.ProcessCommandException] {
            # Stopping the wrapper can naturally end its child first.
        }
    }
}

function Set-GameFontMode {
    param([Parameter(Mandatory)][ValidateSet('MicrosoftYaHei', 'Original')][string]$Mode)
    & $fontModeScript -Mode $Mode -GameRoot $resolvedGameRoot | Out-Null
}

function Start-SessionOverlay {
    if (@(Get-ExactProcess -Kind game).Count -gt 0) {
        throw '游戏仍在运行，不能替换 UnityFS/TextAsset 资源。'
    }
    if (@(Get-ExactProcess -Kind overlay).Count -gt 0) {
        return
    }
    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
    $outLog = Join-Path $runtimeRoot "overlay-$stamp.out.log"
    $errLog = Join-Path $runtimeRoot "overlay-$stamp.err.log"
    Start-Process -FilePath $python -ArgumentList @(
        $overlayScript, 'arm', '--game-root', $resolvedGameRoot
    ) -WindowStyle Hidden -RedirectStandardOutput $outLog -RedirectStandardError $errLog | Out-Null
}

function Restore-SessionOverlay {
    if (@(Get-ExactProcess -Kind game).Count -gt 0) {
        throw '游戏仍在运行，不能恢复资源。'
    }
    if (@(Get-ExactProcess -Kind overlay).Count -gt 0) {
        throw '会话覆盖监视器仍在运行；它会在游戏退出后自动恢复，请稍候。'
    }
    & $python $overlayScript recover --game-root $resolvedGameRoot | Out-Null
}

if ($Probe) {
    Get-StatusSnapshot -Deep | ConvertTo-Json -Depth 8
    exit 0
}

$script:LastOverlaySummary = [ordered]@{
    available = $false
    entryCount = 0
    appliedCount = 0
    missingCount = 0
    error = '状态刷新中'
}
$script:OverlayProbeProcess = $null
$script:OverlayProbeOut = Join-Path $runtimeRoot 'gui-overlay-inspect.json'
$script:OverlayProbeErr = Join-Path $runtimeRoot 'gui-overlay-inspect.err.log'

function Start-OverlayProbe {
    if ($script:OverlayProbeProcess -and -not $script:OverlayProbeProcess.HasExited) {
        return
    }
    $script:OverlayProbeProcess = Start-Process -FilePath $python -ArgumentList @(
        $overlayScript, 'inspect', '--game-root', $resolvedGameRoot
    ) -WindowStyle Hidden -RedirectStandardOutput $script:OverlayProbeOut `
        -RedirectStandardError $script:OverlayProbeErr -PassThru
}

function Complete-OverlayProbe {
    if (-not $script:OverlayProbeProcess -or -not $script:OverlayProbeProcess.HasExited) {
        return $false
    }
    try {
        $raw = [System.IO.File]::ReadAllText($script:OverlayProbeOut, [System.Text.Encoding]::UTF8)
        $result = $raw | ConvertFrom-Json
        $script:LastOverlaySummary = [ordered]@{
            available = $true
            entryCount = [int]$result.entryCount
            appliedCount = [int]$result.alreadyAppliedCount
            missingCount = [int]$result.entryCount - [int]$result.alreadyAppliedCount
            error = $null
        }
    }
    catch {
        $script:LastOverlaySummary = [ordered]@{
            available = $false
            entryCount = 0
            appliedCount = 0
            missingCount = 0
            error = $_.Exception.Message
        }
    }
    finally {
        $script:OverlayProbeProcess.Dispose()
        $script:OverlayProbeProcess = $null
    }
    return $true
}

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
[System.Windows.Forms.Application]::EnableVisualStyles()

$colors = @{
    Window = [System.Drawing.Color]::FromArgb(15, 23, 42)
    Panel = [System.Drawing.Color]::FromArgb(30, 41, 59)
    PanelAlt = [System.Drawing.Color]::FromArgb(17, 24, 39)
    Text = [System.Drawing.Color]::FromArgb(241, 245, 249)
    Muted = [System.Drawing.Color]::FromArgb(148, 163, 184)
    Accent = [System.Drawing.Color]::FromArgb(139, 92, 246)
    Good = [System.Drawing.Color]::FromArgb(34, 197, 94)
    Warn = [System.Drawing.Color]::FromArgb(245, 158, 11)
    Bad = [System.Drawing.Color]::FromArgb(239, 68, 68)
    Button = [System.Drawing.Color]::FromArgb(51, 65, 85)
}

function New-Label {
    param(
        [string]$Text,
        [int]$X,
        [int]$Y,
        [int]$Width,
        [int]$Height,
        [float]$Size = 10,
        [System.Drawing.FontStyle]$Style = [System.Drawing.FontStyle]::Regular,
        [System.Drawing.Color]$Color = $colors.Text
    )
    $label = [System.Windows.Forms.Label]::new()
    $label.Text = $Text
    $label.Location = [System.Drawing.Point]::new($X, $Y)
    $label.Size = [System.Drawing.Size]::new($Width, $Height)
    $label.Font = [System.Drawing.Font]::new('Microsoft YaHei UI', $Size, $Style)
    $label.ForeColor = $Color
    $label.BackColor = [System.Drawing.Color]::Transparent
    return $label
}

function New-Button {
    param([string]$Text, [int]$X, [int]$Y, [int]$Width, [int]$Height = 36)
    $button = [System.Windows.Forms.Button]::new()
    $button.Text = $Text
    $button.Location = [System.Drawing.Point]::new($X, $Y)
    $button.Size = [System.Drawing.Size]::new($Width, $Height)
    $button.Font = [System.Drawing.Font]::new('Microsoft YaHei UI', 9)
    $button.FlatStyle = [System.Windows.Forms.FlatStyle]::Flat
    $button.FlatAppearance.BorderSize = 0
    $button.BackColor = $colors.Button
    $button.ForeColor = $colors.Text
    $button.Cursor = [System.Windows.Forms.Cursors]::Hand
    return $button
}

function New-StatusCard {
    param([string]$Title, [int]$X, [int]$Y, [int]$Width)
    $panel = [System.Windows.Forms.Panel]::new()
    $panel.Location = [System.Drawing.Point]::new($X, $Y)
    $panel.Size = [System.Drawing.Size]::new($Width, 92)
    $panel.BackColor = $colors.Panel
    $titleLabel = New-Label -Text $Title -X 16 -Y 12 -Width ($Width - 32) -Height 22 -Size 9 -Color $colors.Muted
    $valueLabel = New-Label -Text '读取中…' -X 16 -Y 40 -Width ($Width - 32) -Height 34 -Size 14 -Style Bold
    $panel.Controls.Add($titleLabel)
    $panel.Controls.Add($valueLabel)
    return [ordered]@{ Panel = $panel; Value = $valueLabel }
}

$form = [System.Windows.Forms.Form]::new()
$form.Text = '点阵深渊X · 汉化伴侣'
$form.StartPosition = [System.Windows.Forms.FormStartPosition]::CenterScreen
$form.ClientSize = [System.Drawing.Size]::new(1000, 680)
$form.MinimumSize = [System.Drawing.Size]::new(1016, 719)
$form.BackColor = $colors.Window
$form.ForeColor = $colors.Text
$form.Font = [System.Drawing.Font]::new('Microsoft YaHei UI', 9)

$form.Controls.Add((New-Label -Text '点阵深渊X · 汉化伴侣' -X 28 -Y 20 -Width 500 -Height 38 -Size 20 -Style Bold))
$form.Controls.Add((New-Label -Text '动态监听、Luna 全文翻译、字体热切换与会话资源覆盖' -X 30 -Y 61 -Width 700 -Height 24 -Size 10 -Color $colors.Muted))

$gameCard = New-StatusCard -Title '游戏' -X 28 -Y 102 -Width 220
$queueCard = New-StatusCard -Title '翻译队列' -X 262 -Y 102 -Width 220
$workerCard = New-StatusCard -Title '监听器 / Luna' -X 496 -Y 102 -Width 220
$overlayCard = New-StatusCard -Title '资源挂载' -X 730 -Y 102 -Width 242
foreach ($card in @($gameCard, $queueCard, $workerCard, $overlayCard)) {
    $form.Controls.Add($card.Panel)
}
$queueCard.Value.Font = [System.Drawing.Font]::new('Microsoft YaHei UI', 10, [System.Drawing.FontStyle]::Bold)
$queueCard.Value.Location = [System.Drawing.Point]::new(16, 36)
$queueCard.Value.Size = [System.Drawing.Size]::new(188, 48)

$fontPanel = [System.Windows.Forms.Panel]::new()
$fontPanel.Location = [System.Drawing.Point]::new(28, 214)
$fontPanel.Size = [System.Drawing.Size]::new(944, 92)
$fontPanel.BackColor = $colors.PanelAlt
$fontPanel.Controls.Add((New-Label -Text '字体热切换' -X 18 -Y 14 -Width 160 -Height 24 -Size 11 -Style Bold))
$fontValue = New-Label -Text '读取中…' -X 18 -Y 47 -Width 260 -Height 24 -Size 10 -Color $colors.Muted
$fontPanel.Controls.Add($fontValue)
$yaheiButton = New-Button -Text '微软雅黑（推荐）' -X 548 -Y 27 -Width 174
$originalButton = New-Button -Text '游戏原字体' -X 736 -Y 27 -Width 174
$fontPanel.Controls.Add($yaheiButton)
$fontPanel.Controls.Add($originalButton)
$form.Controls.Add($fontPanel)

$actionPanel = [System.Windows.Forms.Panel]::new()
$actionPanel.Location = [System.Drawing.Point]::new(28, 322)
$actionPanel.Size = [System.Drawing.Size]::new(944, 102)
$actionPanel.BackColor = $colors.PanelAlt
$actionPanel.Controls.Add((New-Label -Text '运行控制' -X 18 -Y 13 -Width 160 -Height 24 -Size 11 -Style Bold))
$watcherButton = New-Button -Text '启动翻译监听' -X 18 -Y 51 -Width 170
$overlayButton = New-Button -Text '挂载最新资源' -X 202 -Y 51 -Width 170
$restoreButton = New-Button -Text '恢复会话资源' -X 386 -Y 51 -Width 170
$refreshButton = New-Button -Text '完整刷新' -X 570 -Y 51 -Width 160
$diagnosticsButton = New-Button -Text '展开诊断' -X 744 -Y 51 -Width 166
foreach ($button in @($watcherButton, $overlayButton, $restoreButton, $refreshButton, $diagnosticsButton)) {
    $actionPanel.Controls.Add($button)
}
$form.Controls.Add($actionPanel)

$noticePanel = [System.Windows.Forms.Panel]::new()
$noticePanel.Location = [System.Drawing.Point]::new(28, 440)
$noticePanel.Size = [System.Drawing.Size]::new(944, 62)
$noticePanel.BackColor = [System.Drawing.Color]::FromArgb(49, 46, 129)
$noticeLabel = New-Label -Text '读取安全状态…' -X 18 -Y 18 -Width 908 -Height 28 -Size 10
$noticePanel.Controls.Add($noticeLabel)
$form.Controls.Add($noticePanel)

$diagnosticsPanel = [System.Windows.Forms.Panel]::new()
$diagnosticsPanel.Location = [System.Drawing.Point]::new(28, 518)
$diagnosticsPanel.Size = [System.Drawing.Size]::new(944, 132)
$diagnosticsPanel.BackColor = $colors.PanelAlt
$diagnosticsPanel.Visible = $false
$diagnosticsText = [System.Windows.Forms.TextBox]::new()
$diagnosticsText.Location = [System.Drawing.Point]::new(14, 12)
$diagnosticsText.Size = [System.Drawing.Size]::new(742, 106)
$diagnosticsText.Multiline = $true
$diagnosticsText.ReadOnly = $true
$diagnosticsText.ScrollBars = [System.Windows.Forms.ScrollBars]::Vertical
$diagnosticsText.BackColor = [System.Drawing.Color]::FromArgb(2, 6, 23)
$diagnosticsText.ForeColor = $colors.Text
$diagnosticsText.Font = [System.Drawing.Font]::new('Consolas', 9)
$openLogsButton = New-Button -Text '打开日志目录' -X 770 -Y 12 -Width 158
$copyStatusButton = New-Button -Text '复制状态 JSON' -X 770 -Y 58 -Width 158
$diagnosticsPanel.Controls.Add($diagnosticsText)
$diagnosticsPanel.Controls.Add($openLogsButton)
$diagnosticsPanel.Controls.Add($copyStatusButton)
$form.Controls.Add($diagnosticsPanel)

$statusLabel = New-Label -Text '准备就绪' -X 30 -Y 654 -Width 940 -Height 20 -Size 8 -Color $colors.Muted
$form.Controls.Add($statusLabel)

$toolTip = [System.Windows.Forms.ToolTip]::new()
$toolTip.SetToolTip($overlayButton, '仅在游戏退出时可用；挂载后由你手动启动游戏。')
$toolTip.SetToolTip($restoreButton, '仅在游戏退出且会话监视器不运行时可用。')
$toolTip.SetToolTip($yaheiButton, '约 2 秒热切换，无需重启游戏。')
$toolTip.SetToolTip($watcherButton, '持续监听新下载剧情，并用 Luna 快速模式翻译。')

function Set-CardState {
    param($Label, [string]$Text, [ValidateSet('good', 'warn', 'bad', 'muted')][string]$State)
    $Label.Text = $Text
    $Label.ForeColor = switch ($State) {
        'good' { $colors.Good }
        'warn' { $colors.Warn }
        'bad' { $colors.Bad }
        default { $colors.Muted }
    }
}

function Refresh-Ui {
    param([switch]$Deep)
    try {
        if ($Deep) {
            Start-OverlayProbe
        }
        [void](Complete-OverlayProbe)
        $snapshot = Get-StatusSnapshot
        $script:LastSnapshot = $snapshot

        if ($snapshot.game.running) {
            Set-CardState $gameCard.Value '运行中' good
        }
        else {
            Set-CardState $gameCard.Value '已退出' muted
        }

        if ($snapshot.queue.outstanding -eq 0 -and $snapshot.queue.failed -eq 0) {
            Set-CardState $queueCard.Value (
                "{0} / {0} 完成`r`nUI {1} / {1}" -f
                    $snapshot.queue.reviewed,
                    $snapshot.queue.uiReviewed
            ) good
        }
        elseif ($snapshot.queue.failed -gt 0) {
            Set-CardState $queueCard.Value (
                "已 {0} · 待 {1} · 异常 {2}`r`nUI {3} / {4}" -f
                    $snapshot.queue.reviewed,
                    $snapshot.queue.pending,
                    $snapshot.queue.failed,
                    $snapshot.queue.uiReviewed,
                    $snapshot.queue.uiTotal
            ) bad
        }
        else {
            Set-CardState $queueCard.Value (
                "已 {0} · 待 {1} · 译 {2}`r`nUI {3} / {4}" -f
                    $snapshot.queue.reviewed,
                    $snapshot.queue.pending,
                    $snapshot.queue.translating,
                    $snapshot.queue.uiReviewed,
                    $snapshot.queue.uiTotal
            ) warn
        }

        if ($snapshot.watcher.running) {
            $workerText = if ($snapshot.luna.running) {
                "监听中 · Luna ×{0} 翻译中" -f $snapshot.luna.processIds.Count
            }
            else {
                '监听中 · Luna 待命'
            }
            Set-CardState $workerCard.Value $workerText good
        }
        else {
            Set-CardState $workerCard.Value '监听器未运行' bad
        }

        if (-not $snapshot.overlay.available) {
            Set-CardState $overlayCard.Value '状态不可用' bad
        }
        elseif ($snapshot.overlay.missingCount -eq 0) {
            Set-CardState $overlayCard.Value ("{0} / {0} 已挂载" -f $snapshot.overlay.entryCount) good
        }
        else {
            Set-CardState $overlayCard.Value ("{0} / {1} 已挂载" -f $snapshot.overlay.appliedCount, $snapshot.overlay.entryCount) warn
        }

        $fontValue.Text = switch ($snapshot.font.mode) {
            'MicrosoftYaHei' { '当前：微软雅黑 · 支持中文 · 可热切换' }
            'Original' { '当前：游戏原字体 · 简体字可能缺字' }
            default { '当前：未知' }
        }

        $watcherButton.Text = if ($snapshot.watcher.running) { '停止翻译监听' } else { '启动翻译监听' }
        $overlayButton.Enabled = $snapshot.safety.resourceMutationAllowed -and -not $snapshot.overlayWorker.running
        $restoreButton.Enabled = $snapshot.safety.resourceMutationAllowed -and -not $snapshot.overlayWorker.running

        if ($snapshot.game.running -and $snapshot.overlay.missingCount -gt 0) {
            $noticePanel.BackColor = [System.Drawing.Color]::FromArgb(120, 53, 15)
            $noticeLabel.Text = "当前有 $($snapshot.overlay.missingCount) 个新资源未挂载：请退出游戏后点击挂载最新资源。"
        }
        elseif ($snapshot.game.running) {
            $noticePanel.BackColor = [System.Drawing.Color]::FromArgb(20, 83, 45)
            $noticeLabel.Text = '游戏运行中：字体和词典可热更新；UnityFS/TextAsset 按钮已安全锁定。'
        }
        elseif ($snapshot.overlayWorker.running) {
            $noticePanel.BackColor = [System.Drawing.Color]::FromArgb(49, 46, 129)
            $noticeLabel.Text = '最新资源已挂载并等待游戏启动；请由你手动启动游戏。'
        }
        else {
            $noticePanel.BackColor = [System.Drawing.Color]::FromArgb(49, 46, 129)
            $noticeLabel.Text = '游戏已退出：现在可以安全挂载最新剧情和贴图资源。'
        }

        $diagnosticsText.Text = ($snapshot | ConvertTo-Json -Depth 8)
        $statusLabel.Text = '最后刷新：' + (Get-Date).ToString('HH:mm:ss')
    }
    catch {
        $statusLabel.Text = '刷新失败：' + $_.Exception.Message
        $statusLabel.ForeColor = $colors.Bad
    }
}

function Invoke-UiAction {
    param([Parameter(Mandatory)][scriptblock]$Action, [string]$SuccessMessage)
    $form.UseWaitCursor = $true
    try {
        & $Action
        $statusLabel.ForeColor = $colors.Good
        $statusLabel.Text = $SuccessMessage
    }
    catch {
        $statusLabel.ForeColor = $colors.Bad
        $statusLabel.Text = $_.Exception.Message
        [System.Windows.Forms.MessageBox]::Show(
            $_.Exception.Message,
            '点阵深渊X · 汉化伴侣',
            [System.Windows.Forms.MessageBoxButtons]::OK,
            [System.Windows.Forms.MessageBoxIcon]::Warning
        ) | Out-Null
    }
    finally {
        $form.UseWaitCursor = $false
        Start-OverlayProbe
        Refresh-Ui
    }
}

$yaheiButton.Add_Click({
    Invoke-UiAction -Action { Set-GameFontMode -Mode MicrosoftYaHei } -SuccessMessage '已切换为微软雅黑，约 2 秒后热刷新。'
})
$originalButton.Add_Click({
    Invoke-UiAction -Action { Set-GameFontMode -Mode Original } -SuccessMessage '已切换为游戏原字体，约 2 秒后热刷新。'
})
$watcherButton.Add_Click({
    if (@(Get-ExactProcess -Kind watcher).Count -gt 0) {
        Invoke-UiAction -Action { Stop-TranslationWatcher } -SuccessMessage '翻译监听器已停止。'
    }
    else {
        Invoke-UiAction -Action { Start-TranslationWatcher; Start-Sleep -Milliseconds 700 } -SuccessMessage '翻译监听器已启动，Luna 快速模式待命。'
    }
})
$overlayButton.Add_Click({
    Invoke-UiAction -Action { Start-SessionOverlay; Start-Sleep -Seconds 2 } -SuccessMessage '最新资源已挂载；请手动启动游戏。'
})
$restoreButton.Add_Click({
    Invoke-UiAction -Action { Restore-SessionOverlay } -SuccessMessage '会话资源已恢复。'
})
$refreshButton.Add_Click({
    Start-OverlayProbe
    Refresh-Ui -Deep
    $statusLabel.Text = '正在后台核验全部资源哈希…'
})
$diagnosticsButton.Add_Click({
    $diagnosticsPanel.Visible = -not $diagnosticsPanel.Visible
    $diagnosticsButton.Text = if ($diagnosticsPanel.Visible) { '收起诊断' } else { '展开诊断' }
})
$openLogsButton.Add_Click({
    if (-not (Test-Path -LiteralPath $runtimeRoot)) {
        New-Item -ItemType Directory -Path $runtimeRoot -Force | Out-Null
    }
    Invoke-Item -LiteralPath $runtimeRoot
})
$copyStatusButton.Add_Click({
    if ($script:LastSnapshot) {
        [System.Windows.Forms.Clipboard]::SetText(($script:LastSnapshot | ConvertTo-Json -Depth 8))
        $statusLabel.ForeColor = $colors.Good
        $statusLabel.Text = '状态 JSON 已复制。'
    }
})

$timer = [System.Windows.Forms.Timer]::new()
$timer.Interval = 2500
$timer.Add_Tick({ Refresh-Ui })
$timer.Start()
$form.Add_Shown({ Start-OverlayProbe; Refresh-Ui })
$form.Add_FormClosed({ $timer.Stop(); $timer.Dispose() })

[void]$form.ShowDialog()
