$ErrorActionPreference = "Stop"

$RunKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"
$RunName = "PCHelper"
$LegacyTasks = @("RemotePCAgent", "PCHelperStartup")
$AgentDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$ExePath = Join-Path $AgentDir "RemotePCAgent.exe"
$AgentPath = Join-Path $AgentDir "agent.py"

if (Test-Path $ExePath) {
    $StartupCmd = "`"$ExePath`" --tray --no-replace"
    $RunnerDesc = $ExePath
} else {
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
        Write-Error "Could not find RemotePCAgent.exe, pythonw.exe, or python.exe."
        exit 1
    }

    $StartupCmd = "`"$PythonExe`" `"$AgentPath`" --tray --no-replace"
    $RunnerDesc = $PythonExe
}

if (-not (Test-Path $RunKey)) {
    New-Item -Path $RunKey -Force | Out-Null
}
Set-ItemProperty -Path $RunKey -Name $RunName -Value $StartupCmd

# Remove or disable any legacy logon scheduled tasks so Windows never launches a duplicate at sign-in.
foreach ($t in $LegacyTasks) {
    if (Get-ScheduledTask -TaskName $t -ErrorAction SilentlyContinue) {
        try {
            Stop-ScheduledTask -TaskName $t -ErrorAction SilentlyContinue
            Unregister-ScheduledTask -TaskName $t -Confirm:$false -ErrorAction Stop
        } catch {
            Disable-ScheduledTask -TaskName $t -ErrorAction SilentlyContinue | Out-Null
        }
    }
}

Write-Host "Configured single logon startup entry HKCU Run\\$RunName using $RunnerDesc"
Write-Host "It will start quietly in the system tray whenever Windows signs in."
