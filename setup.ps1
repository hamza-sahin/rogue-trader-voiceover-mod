<#
.SYNOPSIS
    Installs the Rogue Trader narrator: its own Python, the speech model, the line list and the mod.
.DESCRIPTION
    Everything stays in this folder except three small files in the game's mod folder. Safe to run again: it
    only does what is missing, rebuilds the line list (after a game update, for example) and keeps your voice.
.PARAMETER GamePath
    The game's folder, if it is not found by itself.
.PARAMETER SkipVoice
    Do not choose a voice now; run voice.cmd later.
.PARAMETER Uninstall
    Remove the mod from the game. Delete this folder afterwards to remove the rest.
.EXAMPLE
    .\setup.cmd -GamePath "E:\Games\Warhammer 40,000 Rogue Trader"
#>
[CmdletBinding()]
param(
    [string]$GamePath,
    [switch]$SkipVoice,
    [switch]$Uninstall
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'      # Windows PowerShell downloads many times slower with its bar
$Root = $PSScriptRoot
$GameName = 'Warhammer 40,000 Rogue Trader'
$ModsDir = Join-Path $env:USERPROFILE 'AppData\LocalLow\Owlcat Games\Warhammer 40000 Rogue Trader\UnityModManager'
$ModDir = Join-Path $ModsDir 'RTNarrator'
$UvVersion = '0.12.23'
$UvSha256 = '75d05de6762778c31ee183398de7dd15093fad0ed90b1f236d8205ea5ec00c90'
$NeedGB = 15

function Write-Step([string]$Text) { Write-Host "`n== $Text" -ForegroundColor Cyan }

function Stop-Setup([string]$Text) {
    Write-Host "`n$Text" -ForegroundColor Yellow
    exit 1
}

function Test-GameFolder([string]$Path) { $Path -and (Test-Path -LiteralPath (Join-Path $Path 'WH40KRT_Data')) }

function Find-Game {
    $candidates = @()
    foreach ($key in 'HKCU:\Software\Valve\Steam', 'HKLM:\SOFTWARE\WOW6432Node\Valve\Steam') {
        $p = Get-ItemProperty -Path $key -ErrorAction SilentlyContinue
        $steam = if ($p.SteamPath) { $p.SteamPath } else { $p.InstallPath }
        if (-not $steam) { continue }
        $candidates += Join-Path $steam "steamapps\common\$GameName"
        $vdf = Join-Path $steam 'steamapps\libraryfolders.vdf'
        if (Test-Path -LiteralPath $vdf) {
            foreach ($m in [regex]::Matches((Get-Content -LiteralPath $vdf -Raw -Encoding UTF8), '"path"\s+"([^"]+)"')) {
                $candidates += Join-Path $m.Groups[1].Value.Replace('\\', '\') "steamapps\common\$GameName"
            }
        }
    }
    foreach ($g in Get-ItemProperty -Path 'HKLM:\SOFTWARE\WOW6432Node\GOG.com\Games\*' -ErrorAction SilentlyContinue) {
        if ($g.path) { $candidates += $g.path }
    }
    $candidates | Where-Object { Test-GameFolder $_ } | Select-Object -First 1
}

function Invoke-Tool([string]$Exe, [string[]]$Arguments, [string]$Failed) {
    $before = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'      # Windows PowerShell treats anything on stderr as an error
    & $Exe @Arguments
    $code = $LASTEXITCODE
    $ErrorActionPreference = $before
    if ($code -ne 0) { Stop-Setup $Failed }
}

if (Get-Process -Name WH40KRT -ErrorAction SilentlyContinue) { Stop-Setup 'Rogue Trader is running. Close it and start setup again.' }

if ($Uninstall) {
    if (Test-Path -LiteralPath $ModDir) {
        Remove-Item -LiteralPath $ModDir -Recurse -Force
        Write-Host "Removed the mod from the game. You can now delete $Root"
    }
    else { Write-Host 'The mod is not installed in the game.' }
    exit 0
}

Write-Step 'Checking this PC'
$gpu = & { $ErrorActionPreference = 'SilentlyContinue'; nvidia-smi --query-gpu=name,memory.total --format=csv,noheader 2>$null } | Select-Object -First 1
if (-not $gpu) { Stop-Setup 'No NVIDIA graphics card (or no NVIDIA driver) was found. The speech model needs one.' }
Write-Host "Graphics card: $gpu"
if (-not $GamePath) { $GamePath = Find-Game }
if (-not (Test-GameFolder $GamePath)) {
    Stop-Setup "The game was not found. Run setup with its folder, for example:`n  .\setup.cmd -GamePath `"E:\Games\$GameName`""
}
Write-Host "Game: $GamePath"
if (-not (Test-Path -LiteralPath $ModsDir)) { Stop-Setup "The game's mod folder does not exist yet. Start the game once, close it, and run setup again." }
$dll = 'mod\RTNarrator.dll', 'plugin\bin\Release\RTNarrator.dll' | ForEach-Object { Join-Path $Root $_ } |
    Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
if (-not $dll) { Stop-Setup 'RTNarrator.dll is missing. Download the zip from the Releases page, or build it: dotnet build plugin -c Release' }

$python = Join-Path $Root '.venv\Scripts\python.exe'
$ready = Join-Path $Root '.venv\ready.txt'
$requirements = Join-Path $Root 'server\requirements.txt'
$wanted = (Get-FileHash -LiteralPath $requirements).Hash
$works = (Test-Path -LiteralPath $python) -and (& { $ErrorActionPreference = 'SilentlyContinue'; & $python -c 'print(1)' 2>$null }) -eq '1'
if (-not (Test-Path -LiteralPath $ready)) {
    $free = [math]::Floor((Get-Item -LiteralPath $Root).PSDrive.Free / 1GB)
    if ($free -lt $NeedGB) { Stop-Setup "This drive has $free GB free; setup needs about $NeedGB GB. Move this folder to a drive with more space." }
}
if (-not $works -or -not (Test-Path -LiteralPath $ready) -or (Get-Content -LiteralPath $ready -Raw).Trim() -ne $wanted) {
    Write-Step 'Installing Python and the speech libraries (about 3 GB to download the first time)'
    $env:UV_CACHE_DIR = Join-Path $Root '.cache\uv'
    $env:UV_PYTHON_INSTALL_DIR = Join-Path $Root '.python'
    $uv = Join-Path $Root '.cache\uv-tool\uv.exe'
    if (-not (Test-Path -LiteralPath $uv)) {
        $folder = Split-Path $uv
        New-Item -ItemType Directory -Force $folder | Out-Null
        $zip = Join-Path $folder 'uv.zip'
        [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
        Invoke-WebRequest -UseBasicParsing -Uri "https://github.com/astral-sh/uv/releases/download/$UvVersion/uv-x86_64-pc-windows-msvc.zip" -OutFile $zip
        if ((Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash -ne $UvSha256) {
            Remove-Item -LiteralPath $zip -Force
            Stop-Setup 'The download of uv (the Python installer) is damaged. Run setup again.'
        }
        Expand-Archive -LiteralPath $zip -DestinationPath $folder -Force
        Remove-Item -LiteralPath $zip -Force
    }
    if (-not $works) {      # new, or this folder was moved: --allow-existing repairs it and keeps the packages
        Invoke-Tool $uv @('venv', '--allow-existing', '--no-config', '--managed-python', '--python', '3.12', (Join-Path $Root '.venv')) 'Python could not be installed. Check your internet connection and run setup again.'
    }
    Invoke-Tool $uv @('pip', 'install', '--no-config', '--index-strategy', 'unsafe-best-match', '--python', $python, '-r', $requirements) 'The speech libraries could not be installed. Check your internet connection and run setup again.'
    Set-Content -LiteralPath $ready -Value $wanted -Encoding ASCII
    Remove-Item -LiteralPath $env:UV_CACHE_DIR -Recurse -Force -ErrorAction SilentlyContinue
}

Write-Step "Building the line list from your game's files"
Invoke-Tool $python @((Join-Path $Root 'server\build_lines.py'), $GamePath) 'The line list could not be built (see above).'

Write-Step 'Installing the mod'
New-Item -ItemType Directory -Force $ModDir | Out-Null
foreach ($f in $dll, (Join-Path (Split-Path $dll) 'Info.json')) {
    Copy-Item -LiteralPath $f -Destination $ModDir -Force
    Unblock-File -LiteralPath (Join-Path $ModDir (Split-Path $f -Leaf))
}
[IO.File]::WriteAllText((Join-Path $ModDir 'folder.txt'), $Root, (New-Object Text.UTF8Encoding $false))
Write-Host $ModDir

$voices = Join-Path $Root 'voices\narrator'
New-Item -ItemType Directory -Force $voices | Out-Null
$voice = Join-Path $Root 'server\voice.py'
if (-not $SkipVoice -and -not (Test-Path -LiteralPath (Join-Path $Root 'data\voice.json'))) {
    $mine = Get-ChildItem -LiteralPath $voices -File | Where-Object { $_.Extension -in '.wav', '.mp3', '.flac', '.ogg' }
    if ($mine) {
        Write-Step 'Cloning your recording (downloads the speech model, about 2.5 GB, the first time)'
        Invoke-Tool $python @($voice, 'clone') 'The voice could not be made (see above). Fix it and run: voice.cmd clone'
    }
    else {
        Write-Step 'No recordings in voices\narrator yet: using a built-in voice (downloads about 2.5 GB)'
        Invoke-Tool $python @($voice, 'builtin') 'The built-in voice could not be set up (see above). Try again with: voice.cmd builtin'
    }
}

if (Test-Path -LiteralPath (Join-Path $Root 'data\voice.json')) {
    Write-Host "`nDone. Start the game; the narrator is ready about 20 seconds after it loads." -ForegroundColor Green
}
else { Write-Host "`nDone, except for the voice: run voice.cmd builtin or voice.cmd clone before you play." -ForegroundColor Yellow }
Write-Host "Your own narrator: put recordings in $voices and run voice.cmd clone"
Write-Host 'In the game, Ctrl+F10 opens the mod settings.'
