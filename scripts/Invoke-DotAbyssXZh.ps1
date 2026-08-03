[CmdletBinding()]
param(
    [ValidateSet('Inspect', 'Build', 'Install', 'Restore')]
    [string]$Mode = 'Inspect',

    [string]$SourcePath,

    [string]$BackupPath
)

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$runtimeRoot = Join-Path $env:LOCALAPPDATA 'CodexTools\dotabyss-localization\.venv'
$pythonPath = Join-Path $runtimeRoot 'Scripts\python.exe'
$fullTranslationsPath = Join-Path $projectRoot 'translations\zh-CN.full.json'
$partialTranslationsPath = Join-Path $projectRoot 'translations\zh-CN.partial.json'
$legacyTranslationsPath = Join-Path $projectRoot 'translations\zh-CN.wisteria.json'
$patchScript = Join-Path $PSScriptRoot 'patch_master.py'
$dictionaryScript = Join-Path $PSScriptRoot 'generate_xunity_text.py'
$buildDir = Join-Path $projectRoot 'build'
$backupDir = Join-Path $projectRoot 'backups'

if (Test-Path -LiteralPath $fullTranslationsPath -PathType Leaf) {
    $translationsPath = $fullTranslationsPath
    $translationPackage = 'full'
    $dictionaryFileName = 'dotabyssx.full.zh-CN.txt'
}
elseif (Test-Path -LiteralPath $partialTranslationsPath -PathType Leaf) {
    $translationsPath = $partialTranslationsPath
    $translationPackage = 'partial'
    $dictionaryFileName = 'dotabyssx.partial.zh-CN.txt'
}
else {
    $translationsPath = $legacyTranslationsPath
    $translationPackage = 'wisteria-prototype'
    $dictionaryFileName = 'wisteria.zh-CN.txt'
}

if (-not (Test-Path -LiteralPath $pythonPath)) {
    throw "Python environment is missing. Run: py -3.10 -m venv `"$runtimeRoot`", then install `"$projectRoot\requirements.txt`"."
}

$sourceArgs = @()
if ($SourcePath) {
    $sourceArgs = @('--source', $SourcePath)
}

if ($Mode -eq 'Inspect') {
    & $pythonPath $patchScript @sourceArgs --translations $translationsPath --output (Join-Path $buildDir 'master-data.inspect.dat') --report (Join-Path $buildDir 'inspect-report.json')
    if ($LASTEXITCODE -ne 0) {
        exit $LASTEXITCODE
    }
    Remove-Item -LiteralPath (Join-Path $buildDir 'master-data.inspect.dat') -Force
    exit 0
}

if ($Mode -eq 'Build') {
    New-Item -ItemType Directory -Path $buildDir -Force | Out-Null
    & $pythonPath $patchScript @sourceArgs --translations $translationsPath --output (Join-Path $buildDir 'master-data.zh-CN.dat') --report (Join-Path $buildDir 'patch-report.json')
    if ($LASTEXITCODE -ne 0) {
        exit $LASTEXITCODE
    }
    $dictionaryOutput = Join-Path $buildDir $dictionaryFileName
    if ($translationPackage -eq 'wisteria-prototype') {
        & $pythonPath $dictionaryScript --translations $translationsPath --output $dictionaryOutput
        exit $LASTEXITCODE
    }
    if (-not (Test-Path -LiteralPath $dictionaryOutput -PathType Leaf)) {
        throw "The $translationPackage runtime dictionary is missing. Run translation-work\scripts\export_client_mod.py before Build."
    }
    exit 0
}

$runningGame = Get-Process -Name 'ドットアビスX' -ErrorAction SilentlyContinue
if ($runningGame) {
    throw 'ドットアビスX is still running. Exit the game normally before Install or Restore.'
}

if ($Mode -eq 'Install') {
    New-Item -ItemType Directory -Path $backupDir -Force | Out-Null
    & $pythonPath $patchScript @sourceArgs --translations $translationsPath --apply --backup-dir $backupDir --report (Join-Path $buildDir 'install-report.json')
    exit $LASTEXITCODE
}

if (-not $BackupPath) {
    throw 'Restore mode requires -BackupPath.'
}

& $pythonPath $patchScript @sourceArgs --translations $translationsPath --restore $BackupPath
exit $LASTEXITCODE
