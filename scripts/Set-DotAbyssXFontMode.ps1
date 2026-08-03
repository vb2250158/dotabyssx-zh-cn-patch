[CmdletBinding()]
param(
    [Parameter(Mandatory)]
    [ValidateSet('MicrosoftYaHei', 'Original')]
    [string]$Mode,

    [Parameter(Mandatory)]
    [string]$GameRoot
)

$ErrorActionPreference = 'Stop'
$resolvedGameRoot = [System.IO.Path]::GetFullPath($GameRoot)
$gameExe = Join-Path $resolvedGameRoot 'ドットアビスX.exe'
if (-not (Test-Path -LiteralPath $gameExe -PathType Leaf)) {
    throw "ドットアビスX executable not found: $gameExe"
}

$configPath = Join-Path $resolvedGameRoot 'AutoTranslator\Fonts\DotAbyssX.font-mode.txt'
$configDirectory = Split-Path -Parent $configPath
New-Item -ItemType Directory -Path $configDirectory -Force | Out-Null

$temporaryPath = Join-Path $configDirectory (
    '.DotAbyssX.font-mode.' + [Guid]::NewGuid().ToString('N') + '.tmp'
)
try {
    [System.IO.File]::WriteAllText(
        $temporaryPath,
        $Mode + [Environment]::NewLine,
        [System.Text.UTF8Encoding]::new($false)
    )
    [System.IO.File]::Move($temporaryPath, $configPath, $true)
}
finally {
    if (Test-Path -LiteralPath $temporaryPath -PathType Leaf) {
        Remove-Item -LiteralPath $temporaryPath -Force
    }
}

[ordered]@{
    mode = $Mode
    configPath = $configPath
    hotReloadExpectedWithinSeconds = 2
} | ConvertTo-Json
