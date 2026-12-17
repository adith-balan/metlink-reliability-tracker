# Metlink Reliability Tracker - create the Windows scheduled task
#
# Creates a task called "Metlink Extract" that runs the extract script every
# 2 minutes in the background (no window). The script itself skips the hours
# outside 05:30 to 00:30, so overnight runs do nothing.
#
# Run once from the project folder, in a normal (not administrator) PowerShell:
#     .\scripts\setup_scheduler.ps1
#
# Useful commands afterwards:
#     Get-ScheduledTaskInfo -TaskName "Metlink Extract"   # last/next run time
#     Disable-ScheduledTask -TaskName "Metlink Extract"   # pause collection
#     Enable-ScheduledTask  -TaskName "Metlink Extract"   # resume collection
#     Unregister-ScheduledTask -TaskName "Metlink Extract" -Confirm:$false   # remove

$ProjectDir = Split-Path -Parent $PSScriptRoot
$Pythonw    = Join-Path $ProjectDir ".venv\Scripts\pythonw.exe"   # pythonw = no console window
$TaskName   = "Metlink Extract"

if (-not (Test-Path $Pythonw)) {
    Write-Error "Could not find $Pythonw. Create the .venv first."
    exit 1
}

$action = New-ScheduledTaskAction `
    -Execute $Pythonw `
    -Argument "etl\extract_realtime.py --once" `
    -WorkingDirectory $ProjectDir

# Start in 1 minute, then repeat every 2 minutes with no end date
$trigger = New-ScheduledTaskTrigger `
    -Once -At (Get-Date).AddMinutes(1) `
    -RepetitionInterval (New-TimeSpan -Minutes 2)

$settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 5)

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $action `
    -Trigger $trigger `
    -Settings $settings `
    -Description "Polls Metlink GTFS-RT trip updates every 2 minutes (service hours only)" `
    -Force | Out-Null

Write-Host "Scheduled task '$TaskName' created. First run in about 1 minute, then every 2 minutes."
Write-Host "Check progress with:  Get-Content logs\extract_$(Get-Date -Format yyyyMMdd).log -Tail 5"
