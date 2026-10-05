param([string]$Version = 'v0.5.6')
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$pythonPath = Join-Path $projectRoot '.venv\Scripts\python.exe'
$voiceRoot = Join-Path $env:LOCALAPPDATA 'ShortsStudio\VoiceStudio'
if (-not (Test-Path -LiteralPath $pythonPath)) { throw 'Create the main project .venv first.' }
if (-not (Get-Command git -ErrorAction SilentlyContinue)) { throw 'Install Git before running this script.' }
if (-not (Test-Path -LiteralPath $voiceRoot)) {
    & git clone --depth 1 --filter=blob:none --sparse --branch $Version https://github.com/debpalash/VoiceStudio.git $voiceRoot
    if ($LASTEXITCODE -ne 0) { throw 'VoiceStudio download failed.' }
}
$originUrl = & git -C $voiceRoot remote get-url origin
if ($LASTEXITCODE -ne 0 -or $originUrl.TrimEnd('/') -ne 'https://github.com/debpalash/VoiceStudio.git') {
    throw 'The existing runtime does not match the official VoiceStudio repository.'
}
& git -C $voiceRoot sparse-checkout set backend omnivoice bin docs/install
if ($LASTEXITCODE -ne 0) { throw 'Could not prepare the VoiceStudio source checkout.' }
& $pythonPath -m pip install uv
if ($LASTEXITCODE -ne 0) { throw 'Could not install the uv runtime manager.' }
Push-Location -LiteralPath $voiceRoot
try {
    & $pythonPath -m uv sync --locked --no-default-groups --python $pythonPath
    if ($LASTEXITCODE -ne 0) { throw 'VoiceStudio dependency installation failed.' }
} finally { Pop-Location }
Write-Host 'VoiceStudio is installed separately. Open Voice & Dub and click Start voice engine.'
