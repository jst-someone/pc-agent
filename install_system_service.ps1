param(
    [string]$UserAccount = "$env:USERDOMAIN\$env:USERNAME"
)

$ErrorActionPreference = "Stop"

function Test-IsAdmin {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = [Security.Principal.WindowsPrincipal]$identity
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

if (-not (Test-IsAdmin)) {
    Write-Host "Requesting Administrator elevation to install RemotePC System Broker..." -ForegroundColor Yellow
    $argList = "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`" -UserAccount `"$UserAccount`""
    $proc = Start-Process -FilePath "powershell.exe" -Verb RunAs -Wait -PassThru -ArgumentList $argList
    exit $proc.ExitCode
}

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$SrcBroker = Join-Path $ScriptDir "system_broker.py"
$SrcWorker = Join-Path $ScriptDir "winlogon_worker.py"
if (-not (Test-Path $SrcBroker) -or -not (Test-Path $SrcWorker)) {
    Write-Error "system_broker.py / winlogon_worker.py not found in $ScriptDir"
    exit 1
}

$PythonCmd = Get-Command pythonw.exe -ErrorAction SilentlyContinue
if (-not $PythonCmd) {
    $PythonCmd = Get-Command python.exe -ErrorAction SilentlyContinue
}
if (-not $PythonCmd) {
    Write-Error "pythonw.exe / python.exe not found in PATH."
    exit 1
}
$PythonExe = $PythonCmd.Source

# Copy SYSTEM-executed broker & worker into ProgramData\RemotePC (admin-write only)
$DataDir = Join-Path $env:ProgramData "RemotePC"
if (-not (Test-Path $DataDir)) {
    New-Item -ItemType Directory -Path $DataDir -Force | Out-Null
}
$BrokerScript = Join-Path $DataDir "system_broker.py"
$WorkerScript = Join-Path $DataDir "winlogon_worker.py"
Copy-Item -Path $SrcBroker -Destination $BrokerScript -Force
Copy-Item -Path $SrcWorker -Destination $WorkerScript -Force

$KeyFile = Join-Path $DataDir "broker.key"
if (-not (Test-Path $KeyFile)) {
    $bytes = New-Object byte[] 32
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try {
        $rng.GetBytes($bytes)
    } finally {
        $rng.Dispose()
    }
    $hex = -join ($bytes | ForEach-Object { $_.ToString("x2") })
    [System.IO.File]::WriteAllText($KeyFile, $hex, [System.Text.Encoding]::ASCII)
}

# Lock down ACLs on ProgramData\RemotePC, broker scripts, and broker.key so only SYSTEM/Admins can write
& icacls $DataDir /inheritance:r /grant:r "NT AUTHORITY\SYSTEM:(OI)(CI)(F)" "BUILTIN\Administrators:(OI)(CI)(F)" "${UserAccount}:(R)" | Out-Null
& icacls $BrokerScript /inheritance:r /grant:r "NT AUTHORITY\SYSTEM:(R)" "BUILTIN\Administrators:(F)" | Out-Null
& icacls $WorkerScript /inheritance:r /grant:r "NT AUTHORITY\SYSTEM:(R)" "BUILTIN\Administrators:(F)" | Out-Null
& icacls $KeyFile /inheritance:r /grant:r "NT AUTHORITY\SYSTEM:(R)" "BUILTIN\Administrators:(F)" "${UserAccount}:(R)" | Out-Null

# Allow SYSTEM service to invoke SendSAS (Ctrl+Alt+Del)
$SystemPolicyKey = "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System"
if (-not (Test-Path $SystemPolicyKey)) {
    New-Item -Path $SystemPolicyKey -Force | Out-Null
}
New-ItemProperty -Path $SystemPolicyKey -Name "SoftwareSASGeneration" -Value 1 -PropertyType DWord -Force | Out-Null

# Register Session-0 SYSTEM scheduled task
$TaskName = "RemotePCSystemBroker"
$Action = New-ScheduledTaskAction -Execute $PythonExe -Argument "`"$BrokerScript`"" -WorkingDirectory $DataDir
$Trigger = New-ScheduledTaskTrigger -AtStartup
$Principal = New-ScheduledTaskPrincipal -UserId "NT AUTHORITY\SYSTEM" -LogonType ServiceAccount -RunLevel Highest
$Settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 5 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -MultipleInstances IgnoreNew

Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Principal $Principal -Settings $Settings -Force | Out-Null
Start-ScheduledTask -TaskName $TaskName

Write-Host "RemotePC System Broker installed and started as NT AUTHORITY\SYSTEM." -ForegroundColor Green
Write-Host "Lock screen (Win+L / Lock PC) capture and Windows PIN unlock are now enabled." -ForegroundColor Cyan
