# Metlink Reliability Tracker - create the nightly pipeline task
#
# Creates a task called "Metlink Nightly" that runs etl/run_pipeline.py at
# 1:00am every day (after live collection stops at 00:30). If the laptop is
# off or asleep at 1am, it runs as soon as possible afterwards.
#
# Run once from the project folder, in a normal (not administrator) PowerShell:
#     .\scripts\setup_nightly.ps1
#
# Useful commands afterwards:
#     Start-ScheduledTask -TaskName "Metlink Nightly"      # run it right now
#     Get-ScheduledTaskInfo -TaskName "Metlink Nightly"    # last result / next run
#     Get-Content logs\pipeline_<yyyyMMdd>.log             # what happened

$ProjectDir = Split-Path -Parent $PSScriptRoot
$Pythonw    = Join-Path $ProjectDir ".venv\Scripts\pythonw.exe"
$TaskName   = "Metlink Nightly"

if (-not (Test-Path $Pythonw)) {
    Write-Error "Could not find $Pythonw. Create the .venv first."
    exit 1
}

$action = New-ScheduledTaskAction `
    -Execute $Pythonw `
    -Argument "etl\run_pipeline.py" `
    -WorkingDirectory $ProjectDir

$trigger = New-ScheduledTaskTrigger -Daily -At 1:00am

$settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 30)

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $action `
    -Trigger $trigger `
    -Settings $settings `
    -Description "Nightly transform + load of Metlink data into MySQL (metlink_dw)" `
    -Force | Out-Null

Write-Host "Scheduled task '$TaskName' created. Runs daily at 1:00am."
Write-Host "To test it now:  Start-ScheduledTask -TaskName '$TaskName'"
