param(
    [switch]$SkipFirewall,
    [switch]$SkipStartup,
    [switch]$SkipAssistant,
    [switch]$NoLaunch
)

$ErrorActionPreference = "Stop"
$AgentDir = Split-Path -Parent $MyInvocation.MyCommand.Path

Write-Host "========================================" -ForegroundColor Cyan
Write-Host "  Remote PC Agent - Windows Setup" -ForegroundColor Cyan
Write-Host "========================================" -ForegroundColor Cyan

# 1. Check Python 3.10+
$PyCmd = Get-Command python.exe -ErrorAction SilentlyContinue
if (-not $PyCmd) {
    Write-Error "Python was not found in PATH. Install Python 3.10+ from https://www.python.org/downloads/ and re-run this script."
    exit 1
}

$VerText = & $PyCmd.Source -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')"
$VerParts = $VerText.Split('.')
if ([int]$VerParts[0] -lt 3 -or ([int]$VerParts[0] -eq 3 -and [int]$VerParts[1] -lt 10)) {
    Write-Error "Python 3.10+ is required (found $VerText)."
    exit 1
}
Write-Host "[OK] Python $VerText at $($PyCmd.Source)" -ForegroundColor Green

# 2. Install Python dependencies
$ReqFile = Join-Path $AgentDir "requirements.txt"
Write-Host "Installing dependencies from requirements.txt..."
& $PyCmd.Source -m pip install --upgrade -r $ReqFile
if ($LASTEXITCODE -ne 0) {
    Write-Error "pip install failed."
    exit $LASTEXITCODE
}
Write-Host "[OK] Python dependencies installed." -ForegroundColor Green

$AsstReqFile = Join-Path $AgentDir "requirements-assistant.txt"
if (-not $SkipAssistant -and (Test-Path $AsstReqFile)) {
    Write-Host "Installing optional AI Assistant dependencies from requirements-assistant.txt..."
    & $PyCmd.Source -m pip install --upgrade -r $AsstReqFile
    if ($LASTEXITCODE -ne 0) {
        Write-Host "[WARN] Optional assistant dependencies had an issue; base remote control still works." -ForegroundColor Yellow
    } else {
        Write-Host "[OK] Assistant dependencies installed." -ForegroundColor Green
    }
}

# 3. Configure Windows Firewall (requires Admin; warn cleanly if unelevated)
if (-not $SkipFirewall) {
    $IsAdmin = ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
        [Security.Principal.WindowsBuiltInRole]::Administrator
    )
    if ($IsAdmin) {
        New-NetFirewallRule -DisplayName "Remote PC Agent (WebSocket)" -Direction Inbound -Protocol TCP -LocalPort 8765 -Action Allow -Profile Private,Domain -ErrorAction SilentlyContinue | Out-Null
        New-NetFirewallRule -DisplayName "Remote PC Agent (Discovery)" -Direction Inbound -Protocol UDP -LocalPort 54545 -Action Allow -Profile Private,Domain -ErrorAction SilentlyContinue | Out-Null
        Write-Host "[OK] Windows Firewall rules added (TCP 8765, UDP 54545)." -ForegroundColor Green
    } else {
        Write-Host "[INFO] Not running as Administrator -- skipping automatic firewall rules (Windows will prompt on first run)." -ForegroundColor Yellow
    }
}

# 4. Register startup task
if (-not $SkipStartup) {
    & (Join-Path $AgentDir "install_startup.ps1")
}

# 5. Optionally start now
if (-not $NoLaunch) {
    $ans = Read-Host "Start Remote PC Agent now? (Y/n)"
    if ($ans -eq "" -or $ans -match "^[yY]") {
        Start-Process -FilePath (Join-Path $AgentDir "start_agent.bat") -WorkingDirectory $AgentDir
        Write-Host "[OK] Remote PC Agent started (check your system tray icon for pairing PIN)." -ForegroundColor Green
    }
}
