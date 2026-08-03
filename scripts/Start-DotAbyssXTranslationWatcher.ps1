[CmdletBinding()]
param(
    [Parameter(Mandatory)]
    [string]$GameRoot,

    [string]$QueuePath,

    [string]$ResourceStatePath,

    [ValidateRange(1, 8)]
    [int]$LunaConcurrency = 8,

    [switch]$AutoTranslateWithLuna,

    [switch]$Watch,

    [switch]$Execute
)

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$resolvedGameRoot = [System.IO.Path]::GetFullPath($GameRoot)
$watcher = Join-Path $PSScriptRoot 'watch_runtime_translation.py'
$python = Join-Path $env:LOCALAPPDATA 'CodexTools\dotabyss-localization\.venv\Scripts\python.exe'

if (-not $QueuePath) {
    $QueuePath = Join-Path (Split-Path -Parent $projectRoot) 'translation-work\runtime-live\queue.jsonl'
}
$resolvedQueuePath = [System.IO.Path]::GetFullPath($QueuePath)
if (-not $ResourceStatePath) {
    $ResourceStatePath = Join-Path (Split-Path -Parent $projectRoot) 'translation-work\runtime-live\resource-state.json'
}
$resolvedResourceStatePath = [System.IO.Path]::GetFullPath($ResourceStatePath)

if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw "Localization Python runtime not found: $python"
}
if (-not (Test-Path -LiteralPath $watcher -PathType Leaf)) {
    throw "Runtime translation watcher not found: $watcher"
}
if (-not (Test-Path -LiteralPath (Join-Path $resolvedGameRoot 'ドットアビスX.exe') -PathType Leaf)) {
    throw "ドットアビスX executable not found under: $resolvedGameRoot"
}

if ($Watch -and -not $Execute) {
    [ordered]@{
        mode = 'dry-run'
        action = 'watch'
        gameRoot = $resolvedGameRoot
        queuePath = $resolvedQueuePath
        resourceStatePath = $resolvedResourceStatePath
        lunaConcurrency = $LunaConcurrency
        commandReady = $true
        note = 'Pass -Execute to keep runtime capture and downloaded-resource discovery running.'
    } | ConvertTo-Json
    exit 0
}

$arguments = @(
    $watcher,
    '--game-root', $resolvedGameRoot,
    '--queue', $resolvedQueuePath,
    '--scan-downloaded-resources',
    '--resource-state', $resolvedResourceStatePath
    '--scan-downloaded-textures'
)
if ($Watch) {
    $arguments += '--watch'
}
if ($AutoTranslateWithLuna) {
    $arguments += @(
        '--auto-translate-with-luna',
        '--luna-concurrency', [string]$LunaConcurrency
    )
}

& $python @arguments
exit $LASTEXITCODE
