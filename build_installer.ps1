param(
    [switch]$SkipAgentBuild
)

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (-not $SkipAgentBuild) {
    & (Join-Path $PSScriptRoot "build_exe.ps1")
}

$agentExe = Join-Path $PSScriptRoot "RemotePCAgent.exe"
if (-not (Test-Path $agentExe)) {
    Write-Error "RemotePCAgent.exe missing. Build it first."
    exit 1
}

Write-Host "Building PC_Helper_Setup.exe installer..."
python -m PyInstaller `
    --noconsole `
    --onefile `
    --noconfirm `
    --clean `
    --name PC_Helper_Setup `
    --icon app_logo.ico `
    --add-data "RemotePCAgent.exe;." `
    --add-data "app_logo.ico;." `
    --add-data "app_logo.png;." `
    --hidden-import win_ui `
    --hidden-import ui.theme `
    --hidden-import ui.components `
    installer.py

if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

$distSetup = Join-Path $PSScriptRoot "dist\PC_Helper_Setup.exe"
$outSetup = Join-Path $PSScriptRoot "PC_Helper_Setup.exe"
Copy-Item -Path $distSetup -Destination $outSetup -Force
Remove-Item -Path (Join-Path $PSScriptRoot "build"), (Join-Path $PSScriptRoot "dist"), (Join-Path $PSScriptRoot "PC_Helper_Setup.spec") -Recurse -Force -ErrorAction SilentlyContinue

Write-Host "Built Installer: $outSetup" -ForegroundColor Green
