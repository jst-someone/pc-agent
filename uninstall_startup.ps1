$ErrorActionPreference = "SilentlyContinue"

$RunKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"
if (Get-ItemProperty -Path $RunKey -Name "PCHelper" -ErrorAction SilentlyContinue) {
    Remove-ItemProperty -Path $RunKey -Name "PCHelper" -ErrorAction SilentlyContinue
    Write-Host "Removed HKCU Run startup entry 'PCHelper'."
}

foreach ($TaskName in @("RemotePCAgent", "PCHelperStartup")) {
    if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
        Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
        Write-Host "Removed startup task '$TaskName'."
    }
}
