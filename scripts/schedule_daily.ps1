<#
Schedules `brand daily --quiet` in Windows Task Scheduler.

  Install (runs every day at 08:40, or pass -Time "07:15"):
    powershell -ExecutionPolicy Bypass -File scripts\schedule_daily.ps1

  Run it once now to test:
    Start-ScheduledTask -TaskName BrandEngineerDaily

  Check the last result (0 = ok, 1 = a step failed, 2 = already running):
    Get-ScheduledTaskInfo -TaskName BrandEngineerDaily

  Remove:
    powershell -ExecutionPolicy Bypass -File scripts\schedule_daily.ps1 -Remove

The task runs as you, only while you're logged in (Ollama runs in your
session too). If the PC was off or asleep at the scheduled time, it runs as
soon as it can. Output goes to data\logs\ and data\digest\latest.md.
#>
param(
    [string]$Time = "08:40",
    [string]$BrandExe = "",
    [string]$TaskName = "BrandEngineerDaily",
    [switch]$Remove
)

$ErrorActionPreference = "Stop"

if ($Remove) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Host "Removed scheduled task $TaskName."
    exit 0
}

$root = Split-Path -Parent $PSScriptRoot
# Find brand.exe: -BrandExe if given, else the project's .venv, else wherever `brand` is on PATH.
$brand = $BrandExe
if (-not $brand) {
    $venvBrand = Join-Path $root ".venv\Scripts\brand.exe"
    if (Test-Path $venvBrand) {
        $brand = $venvBrand
    } else {
        $cmd = Get-Command brand -ErrorAction SilentlyContinue
        if ($cmd) { $brand = $cmd.Source }
    }
}
if (-not $brand -or -not (Test-Path $brand)) {
    throw "Couldn't find brand.exe. Install it (pip install -e "".[dev]"" in this folder) or pass -BrandExe C:\path\to\brand.exe"
}

$action = New-ScheduledTaskAction -Execute $brand -Argument "daily --quiet" -WorkingDirectory $root
$trigger = New-ScheduledTaskTrigger -Daily -At $Time
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 3) -MultipleInstances IgnoreNew

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
    -Description "Brand Engineer: collect, annotate, build strategy, generate ideas, write digest." -Force | Out-Null

Write-Host "Scheduled $TaskName daily at $Time."
Write-Host "Runs: $brand daily --quiet"
Write-Host "Test now: Start-ScheduledTask -TaskName $TaskName"
Write-Host "Digest:   $root\data\digest\latest.md"
