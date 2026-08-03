[CmdletBinding()]
param(
    [Parameter(Mandatory)]
    [string]$GameRoot
)

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$resolvedGameRoot = [System.IO.Path]::GetFullPath($GameRoot)
$gameExe = Join-Path $resolvedGameRoot 'ドットアビスX.exe'
$source = Join-Path $projectRoot 'build\mod\DotAbyssXZhFontBridge.dll'
$destination = Join-Path $resolvedGameRoot 'Mods\DotAbyssXZhFontBridge.dll'

if (-not (Test-Path -LiteralPath $gameExe -PathType Leaf)) {
    throw "Game executable not found: $gameExe"
}
if (-not (Test-Path -LiteralPath $source -PathType Leaf)) {
    throw "Built font bridge is missing: $source"
}
if (Get-Process -Name 'ドットアビスX' -ErrorAction SilentlyContinue) {
    throw 'ドットアビスX is still running. Exit the game before updating the bridge.'
}

$timestamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$backupRoot = Join-Path $projectRoot "backups\runtime-bridge\$timestamp"
$backup = Join-Path $backupRoot 'DotAbyssXZhFontBridge.dll'
$hadOriginal = Test-Path -LiteralPath $destination -PathType Leaf
$originalSha256 = $null

New-Item -ItemType Directory -Path $backupRoot -Force | Out-Null
New-Item -ItemType Directory -Path (Split-Path -Parent $destination) -Force | Out-Null
if ($hadOriginal) {
    Copy-Item -LiteralPath $destination -Destination $backup
    $originalSha256 = (Get-FileHash -Algorithm SHA256 -LiteralPath $destination).Hash
}

$temporary = Join-Path (
    Split-Path -Parent $destination
) ('.DotAbyssXZhFontBridge.' + [guid]::NewGuid().ToString('N') + '.tmp')
try {
    Copy-Item -LiteralPath $source -Destination $temporary
    $sourceSha256 = (Get-FileHash -Algorithm SHA256 -LiteralPath $source).Hash
    $temporarySha256 = (Get-FileHash -Algorithm SHA256 -LiteralPath $temporary).Hash
    if ($temporarySha256 -ne $sourceSha256) {
        throw 'Temporary bridge copy failed SHA-256 verification.'
    }
    [System.IO.File]::Move($temporary, $destination, $true)
}
finally {
    if (Test-Path -LiteralPath $temporary -PathType Leaf) {
        Remove-Item -LiteralPath $temporary -Force
    }
}

$installedSha256 = (Get-FileHash -Algorithm SHA256 -LiteralPath $destination).Hash
if ($installedSha256 -ne $sourceSha256) {
    throw 'Installed bridge failed SHA-256 verification.'
}

$manifest = [ordered]@{
    schemaVersion = 1
    createdAt = (Get-Date).ToString('o')
    gameRoot = $resolvedGameRoot
    destination = $destination
    hadOriginal = $hadOriginal
    originalSha256 = $originalSha256
    backup = if ($hadOriginal) { $backup } else { $null }
    installedSha256 = $installedSha256
}
$manifestPath = Join-Path $backupRoot 'update-manifest.json'
$manifest | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $manifestPath -Encoding utf8

[ordered]@{
    updated = $destination
    installedSha256 = $installedSha256
    manifest = $manifestPath
} | ConvertTo-Json
