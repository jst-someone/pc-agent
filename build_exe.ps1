param(
    [switch]$InstallFirewall
)

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$pyi = python -c "import PyInstaller; print(PyInstaller.__version__)" 2>$null
if ($LASTEXITCODE -ne 0) {
    Write-Host "PyInstaller is not installed. Run: python -m pip install pyinstaller" -ForegroundColor Yellow
    exit 1
}

$targetExe = Join-Path $PSScriptRoot "RemotePCAgent.exe"

# Stop any running RemotePCAgent.exe before overwriting it
Get-Process -Name "RemotePCAgent" -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep -Milliseconds 300

Write-Host "Building RemotePCAgent.exe via PyInstaller ($pyi)..."
python -m PyInstaller `
    --noconsole `
    --onefile `
    --noconfirm `
    --clean `
    --name RemotePCAgent `
    --icon app_logo.ico `
    --add-data "app_logo.png;." `
    --add-data "app_logo.ico;." `
    --add-data "protocol\assistant-protocol.v1.json;protocol" `
    --add-data "assistant\voice\models\hey_onyx.onnx;assistant\voice\models" `
    --add-data "assistant\voice\kokoro_worker.py;assistant\voice" `
    --collect-submodules assistant `
    --hidden-import adb_bridge `
    --hidden-import capture `
    --hidden-import crypto_utils `
    --hidden-import discovery `
    --hidden-import files `
    --hidden-import input_control `
    --hidden-import main_app_ui `
    --hidden-import mobile_viewer `
    --hidden-import pairing `
    --hidden-import pc_audio `
    --hidden-import phone_link `
    --hidden-import phone_link_ui `
    --hidden-import pc_monitor `
    --hidden-import system_broker `
    --hidden-import tray `
    --hidden-import win_helpers `
    --hidden-import win_ui `
    --hidden-import winlogon_worker `
    --collect-submodules ui `
    --hidden-import pystray._win32 `
    --hidden-import PIL._tkinter_finder `
    --hidden-import cryptography `
    --hidden-import websockets `
    --hidden-import httpx `
    --hidden-import keyring `
    --hidden-import keyring.backends.Windows `
    --copy-metadata keyring `
    --hidden-import sounddevice `
    --hidden-import webrtcvad `
    --hidden-import mss `
    --hidden-import pyautogui `
    --hidden-import numpy `
    --hidden-import send2trash `
    --collect-all openwakeword `
    --collect-all onnxruntime `
    --exclude-module scipy `
    --exclude-module sklearn `
    --exclude-module matplotlib `
    --exclude-module pandas `
    --exclude-module torch `
    --exclude-module pytest `
    --exclude-module tkinter.test `
    agent.py

if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

$distExe = Join-Path $PSScriptRoot "dist\RemotePCAgent.exe"
if (-not (Test-Path $distExe)) {
    Write-Error "Expected build output missing: $distExe"
    exit 1
}

Copy-Item -Path $distExe -Destination $targetExe -Force
Remove-Item -Path (Join-Path $PSScriptRoot "build"), (Join-Path $PSScriptRoot "dist"), (Join-Path $PSScriptRoot "RemotePCAgent.spec") -Recurse -Force -ErrorAction SilentlyContinue

Write-Host "Built: $targetExe" -ForegroundColor Green

if ($InstallFirewall) {
    netsh advfirewall firewall add rule name="Remote PC Agent (TCP 8765)" dir=in action=allow protocol=TCP localport=8765 profile=private | Out-Null
    netsh advfirewall firewall add rule name="Remote PC Discovery (UDP 54545)" dir=in action=allow protocol=UDP localport=54545 profile=private | Out-Null
    Write-Host "Added Windows Firewall rules for private networks." -ForegroundColor Green
}
