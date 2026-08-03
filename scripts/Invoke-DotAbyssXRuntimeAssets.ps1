[CmdletBinding()]
param(
    [ValidateSet('Inspect', 'Build', 'Install', 'Restore')]
    [string]$Mode = 'Inspect',

    [string]$ManifestPath
)

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$runtimeRoot = Join-Path $env:LOCALAPPDATA 'CodexTools\dotabyss-localization\.venv'
$pythonPath = Join-Path $runtimeRoot 'Scripts\python.exe'
$patchScript = Join-Path $PSScriptRoot 'patch_runtime_assets.py'
$sourcePath = Join-Path (Split-Path -Parent $projectRoot) 'translation-work\runtime-assets\source.jsonl'
$translationPath = Join-Path (Split-Path -Parent $projectRoot) 'translation-work\runtime-assets\translations.jsonl'
$reportPath = Join-Path $projectRoot 'build\runtime-assets-report.json'

foreach ($requiredPath in @($pythonPath, $patchScript, $sourcePath, $translationPath)) {
    if (-not (Test-Path -LiteralPath $requiredPath -PathType Leaf)) {
        throw "Required runtime-asset localization file is missing: $requiredPath"
    }
}

if ($Mode -eq 'Inspect') {
    $rows = Get-Content -LiteralPath $translationPath -Encoding UTF8 |
        Where-Object { $_.Trim() } |
        ForEach-Object { $_ | ConvertFrom-Json }
    [ordered]@{
        sourcePath = $sourcePath
        translationPath = $translationPath
        total = @($rows).Count
        reviewed = @($rows | Where-Object status -eq 'reviewed').Count
        pending = @($rows | Where-Object status -eq 'pending').Count
        buildReportExists = Test-Path -LiteralPath $reportPath -PathType Leaf
        gameRunning = [bool](Get-Process -Name 'ドットアビスX' -ErrorAction SilentlyContinue)
    } | ConvertTo-Json
    exit 0
}

if ($Mode -in @('Install', 'Restore')) {
    if (Get-Process -Name 'ドットアビスX' -ErrorAction SilentlyContinue) {
        throw 'ドットアビスX is still running. Exit the game normally before Install or Restore.'
    }
}

if ($Mode -eq 'Build') {
    & $pythonPath $patchScript build
    exit $LASTEXITCODE
}

if ($Mode -eq 'Install') {
    & $pythonPath $patchScript install
    exit $LASTEXITCODE
}

if (-not $ManifestPath) {
    throw 'Restore mode requires -ManifestPath.'
}

$resolvedManifest = [System.IO.Path]::GetFullPath($ManifestPath)
if (-not (Test-Path -LiteralPath $resolvedManifest -PathType Leaf)) {
    throw "Manifest not found: $resolvedManifest"
}

& $pythonPath $patchScript restore --manifest $resolvedManifest
exit $LASTEXITCODE
