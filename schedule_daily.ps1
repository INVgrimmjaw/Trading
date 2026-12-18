# Registers (or updates) a Windows scheduled task that runs the Signal Desk daily job
# every weekday evening: refresh NSE filings and delivery data, scan your lists,
# send one alert summary, score the prediction journal.
#
#   powershell -ExecutionPolicy Bypass -File schedule_daily.ps1            # 19:00 on weekdays
#   powershell -ExecutionPolicy Bypass -File schedule_daily.ps1 -Time 18:30
#   powershell -ExecutionPolicy Bypass -File schedule_daily.ps1 -Remove
#
# Runs as you, only when you are logged on (no stored password). If the PC is off or
# asleep at that time, the job runs as soon as it is available again.
# NSE publishes the day's delivery file in the evening, so 19:00 IST or later is best.
param(
    [string]$Time = "19:00",
    [switch]$Remove
)
$ErrorActionPreference = "Stop"
$TaskName = "SignalDesk Daily Scan"

if ($Remove) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host "Removed scheduled task '$TaskName'."
    exit 0
}

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Backend = Join-Path $Root "backend"
$Python = Join-Path $Root ".venv\Scripts\pythonw.exe"   # no console window
if (-not (Test-Path $Python)) { $Python = Join-Path $Root ".venv\Scripts\python.exe" }
if (-not (Test-Path $Python)) { throw "Python virtual environment not found at $Root\.venv. Create it first (see README)." }

$Action = New-ScheduledTaskAction -Execute $Python -Argument "-m app.daily" -WorkingDirectory $Backend
$Trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday, Tuesday, Wednesday, Thursday, Friday -At $Time
$Settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -DontStopIfGoingOnBatteries -AllowStartIfOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Hours 2) -MultipleInstances IgnoreNew
$Principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Settings $Settings `
    -Principal $Principal -Description "Signal Desk: end-of-day scan, alerts and journal scoring" -Force | Out-Null
Write-Host "Scheduled '$TaskName' on weekdays at $Time."
Write-Host "Log: $Root\userdata\daily.log    Run now: Start-ScheduledTask -TaskName '$TaskName'"
