[CmdletBinding()]
param(
    [Parameter(Mandatory)]
    [string]$GameRoot
)

# Builds the X-edition-only TextMeshPro font bridge.
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$project = Join-Path $projectRoot 'src\DotAbyssZhFontBridge\DotAbyssZhFontBridge.csproj'
$output = Join-Path $projectRoot 'build\mod'
$resolvedGameRoot = [System.IO.Path]::GetFullPath($GameRoot)
$loaderReferenceRoot = Join-Path $projectRoot 'staging\MelonLoader-0.7.3\MelonLoader'
$il2CppReferenceRoot = Join-Path $resolvedGameRoot 'MelonLoader\Il2CppAssemblies'

if (-not (Test-Path -LiteralPath (Join-Path $il2CppReferenceRoot 'Unity.TextMeshPro.dll'))) {
    throw 'Generated IL2CPP assemblies are missing. Start the game with MelonLoader once before building.'
}
if (-not (Test-Path -LiteralPath (Join-Path $loaderReferenceRoot 'net6\MelonLoader.dll'))) {
    throw 'Staged MelonLoader references are missing.'
}

dotnet build $project -c Release -o $output -p:LoaderReferenceRoot="$loaderReferenceRoot" -p:Il2CppReferenceRoot="$il2CppReferenceRoot"
exit $LASTEXITCODE
