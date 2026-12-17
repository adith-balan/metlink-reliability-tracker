# Metlink Reliability Tracker - quick health check
#
# Shows, in one go:
#   1. Are the scheduled tasks on, and did their last run succeed?
#   2. How much data has been collected today, and are there any gaps?
#   3. Did the last nightly pipeline finish OK?
#
# Run from anywhere in PowerShell:
#     C:\Projects\metlink-reliability-tracker\scripts\check_status.ps1

$Project = Split-Path -Parent $PSScriptRoot
$LogDir  = Join-Path $Project "logs"
$Today   = Get-Date -Format yyyyMMdd
$Culture = [Globalization.CultureInfo]::InvariantCulture

# ---------------------------------------------------------------- 1. tasks
Write-Host "`n=== 1. Scheduled tasks ===" -ForegroundColor Cyan
$results = @{ 0 = "OK"; 267009 = "Running now"; 267011 = "Not run yet"; 1 = "FAILED" }
$tasks = Get-ScheduledTask -TaskName "Metlink*" -ErrorAction SilentlyContinue
if (-not $tasks) {
    Write-Host "No Metlink tasks found! Run scripts\setup_scheduler.ps1 and scripts\setup_nightly.ps1" -ForegroundColor Red
} else {
    $tasks | ForEach-Object {
        $info = $_ | Get-ScheduledTaskInfo
        $res = $results[[int]$info.LastTaskResult]
        if (-not $res) { $res = "Code $($info.LastTaskResult)" }
        [pscustomobject]@{
            Task       = $_.TaskName
            State      = $_.State
            LastRun    = $info.LastRunTime
            LastResult = $res
            NextRun    = $info.NextRunTime
        }
    } | Format-Table -AutoSize
}

# ---------------------------------------------------- 2. today's collection
Write-Host "=== 2. Today's collection ===" -ForegroundColor Cyan
$extractLog = Join-Path $LogDir "extract_$Today.log"
if (-not (Test-Path $extractLog)) {
    Write-Host "No collection log for today yet (collection starts at 5:30am)." -ForegroundColor Yellow
} else {
    $okLines = Select-String -Path $extractLog -Pattern "Poll OK"
    $times = @($okLines | ForEach-Object {
        [datetime]::ParseExact($_.Line.Substring(0, 19), "yyyy-MM-dd HH:mm:ss", $Culture)
    })
    $problems = @(Select-String -Path $extractLog -Pattern "WARNING|ERROR")

    # Expected polls so far: one every 2 minutes since 05:30 (max 570 a day)
    $start = (Get-Date).Date.AddHours(5).AddMinutes(30)
    $elapsed = ((Get-Date) - $start).TotalMinutes
    $expected = [math]::Max(0, [math]::Min([math]::Floor($elapsed / 2) + 1, 570))
    $coverage = if ($expected -gt 0) { [math]::Round($times.Count / $expected * 100, 1) } else { 0 }

    if ($times.Count -gt 0) {
        $minsAgo = [math]::Round(((Get-Date) - $times[-1]).TotalMinutes, 0)
        Write-Host ("Polls today:      {0} of {1} expected so far ({2}% coverage)" -f $times.Count, $expected, $coverage)
        Write-Host ("First poll:       {0:HH:mm}" -f $times[0])
        Write-Host ("Latest poll:      {0:HH:mm}  ({1} min ago)" -f $times[-1], $minsAgo)
        if ($minsAgo -gt 5 -and $elapsed -gt 0) {
            Write-Host "  -> No poll in the last 5 minutes. Is the laptop awake and online?" -ForegroundColor Red
        }
        $gaps = for ($i = 1; $i -lt $times.Count; $i++) {
            $gap = ($times[$i] - $times[$i - 1]).TotalMinutes
            if ($gap -gt 5) { "{0:HH:mm} to {1:HH:mm}  ({2:N0} min)" -f $times[$i - 1], $times[$i], $gap }
        }
        if ($gaps) {
            Write-Host "Gaps over 5 min:" -ForegroundColor Yellow
            $gaps | ForEach-Object { Write-Host "  $_" -ForegroundColor Yellow }
        } else {
            Write-Host "Gaps over 5 min:  none" -ForegroundColor Green
        }
    }
    Write-Host ("Warnings/errors:  {0}" -f $problems.Count)
}

# ------------------------------------------------- 3. last nightly pipeline
Write-Host "`n=== 3. Last nightly pipeline ===" -ForegroundColor Cyan
$pipeLog = Get-ChildItem (Join-Path $LogDir "pipeline_*.log") -ErrorAction SilentlyContinue |
           Sort-Object Name | Select-Object -Last 1
if (-not $pipeLog) {
    Write-Host "No pipeline runs yet." -ForegroundColor Yellow
} else {
    Write-Host "Log: $($pipeLog.Name)"
    $finish = Select-String -Path $pipeLog.FullName -Pattern "Finished" | Select-Object -Last 1
    $fails  = Select-String -Path $pipeLog.FullName -Pattern "FAILED" -CaseSensitive
    if ($finish) { Write-Host ($finish.Line.Substring(30)) }
    if ($fails) {
        Write-Host "Failures found:" -ForegroundColor Red
        $fails | ForEach-Object { Write-Host "  $($_.Line)" -ForegroundColor Red }
    }
}
Write-Host ""
