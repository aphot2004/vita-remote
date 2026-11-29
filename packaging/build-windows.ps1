# Build VitaRemote.exe and Vita-Remote-<ver>-Windows.zip into release-out\.
# Usage (PowerShell, repo root or anywhere): packaging\build-windows.ps1 [-Version 2.2.0]
param([string]$Version = $(if ($env:VR_VERSION) { $env:VR_VERSION } else { "2.2.0" }))
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")
$Version = $Version.TrimStart("v")
$Out = "release-out"
$Pyi = (Get-Command pyinstaller -ErrorAction SilentlyContinue).Source
if (-not $Pyi) {
  python -m venv "$Out\.venv"; & "$Out\.venv\Scripts\pip" install -q "pyinstaller>=6,<7"
  $Pyi = "$Out\.venv\Scripts\pyinstaller.exe"
}
$env:VR_VERSION = $Version
& $Pyi --noconfirm --clean --distpath "$Out\app" --workpath "$Out\build" packaging\vita-remote.spec
if ($LASTEXITCODE) { throw "pyinstaller failed" }
& "$Out\app\VitaRemote.exe" selftest
if ($LASTEXITCODE) { throw "frozen selftest failed" }
$Zip = "$Out\Vita-Remote-$Version-Windows.zip"
Compress-Archive -Force -Path "$Out\app\VitaRemote.exe", LICENSE, THIRD_PARTY_NOTICES.md -DestinationPath $Zip
Write-Host "built: $Zip"
