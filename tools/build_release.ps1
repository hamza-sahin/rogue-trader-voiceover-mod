<#
.SYNOPSIS
    Builds the mod and packs dist\RogueTraderNarrator.zip: the last commit's files plus the built DLL.
.DESCRIPTION
    Set the environment variable RTGame if the game is not in Steam's default folder.
#>
[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot
$out = Join-Path $root 'dist\RogueTraderNarrator'
if (Test-Path -LiteralPath (Join-Path $root 'dist')) { Remove-Item -LiteralPath (Join-Path $root 'dist') -Recurse -Force }

& dotnet build (Join-Path $root 'plugin') -c Release
if ($LASTEXITCODE -ne 0) { throw 'The build failed.' }

# From the last commit, so nothing uncommitted slips in and .cmd files get Windows line endings.
$dist = Split-Path $out
New-Item -ItemType Directory -Force $dist | Out-Null
$source = Join-Path $dist 'source.zip'
& git -C $root archive --format=zip -o $source HEAD setup.cmd setup.ps1 voice.cmd README.md LICENSE THIRD-PARTY.md LICENSES docs server voices tools/check_decode.py
if ($LASTEXITCODE -ne 0) { throw 'git archive failed.' }
Expand-Archive -LiteralPath $source -DestinationPath $out
Remove-Item -LiteralPath $source
foreach ($d in 'mod', 'voices\narrator') { New-Item -ItemType Directory -Force (Join-Path $out $d) | Out-Null }
Copy-Item -Path (Join-Path $root 'plugin\bin\Release\RTNarrator.dll'), (Join-Path $root 'plugin\bin\Release\Info.json') -Destination (Join-Path $out 'mod')

$zip = Join-Path $root 'dist\RogueTraderNarrator.zip'
Compress-Archive -Path $out -DestinationPath $zip
Write-Host "$zip ($([math]::Round((Get-Item -LiteralPath $zip).Length / 1KB)) KB)"
