$ErrorActionPreference = "Stop"

$TaskName = "RemotePCAgent"
$AgentDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$AgentPath = Join-Path $AgentDir "agent.py"

$PyCmd = Get-Command pythonw.exe -ErrorAction SilentlyContinue
if (-not $PyCmd) {
    $Py = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($Py) {
        $Candidate = Join-Path (Split-Path -Parent $Py.Source) "pythonw.exe"
        if (Test-Path $Candidate) {
            $PythonExe = $Candidate
        } else {
            $PythonExe = $Py.Source
        }
    }
} else {
    $PythonExe = $PyCmd.Source
}

if (-not $PythonExe) {
    Write-Error "Could not find pythonw.exe or python.exe in PATH."
    exit 1
}

$IsAdmin = ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator
)
$RunLevel = if ($IsAdmin) { "Highest" } else { "Limited" }

$Action = New-ScheduledTaskAction `
    -Execute $PythonExe `
    -Argument "`"$AgentPath`"" `
    -WorkingDirectory $AgentDir

$Trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME

$Settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -MultipleInstances IgnoreNew

$Principal = New-ScheduledTaskPrincipal `
    -UserId "$env:USERDOMAIN\$env:USERNAME" `
    -LogonType Interactive `
    -RunLevel $RunLevel

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $Action `
    -Trigger $Trigger `
    -Settings $Settings `
    -Principal $Principal `
    -Description "Starts Remote PC Agent automatically when Windows logs in." `
    -Force | Out-Null

Write-Host "Installed startup task '$TaskName' (RunLevel=$RunLevel) using $PythonExe"
Write-Host "It will start automatically every time you boot and log into Windows."
