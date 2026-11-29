$ErrorActionPreference = "Stop"

$TaskName = "RemotePCAgent"
if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Host "Removed startup task '$TaskName'."
} else {
    Write-Host "Startup task '$TaskName' is not installed."
}
