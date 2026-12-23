$ErrorActionPreference = 'Stop'
$TaskName = 'NSE Research Paper Pilot'
if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
    throw "A task named '$TaskName' already exists."
}
$Python = & python -c 'import sys; print(sys.executable)'
$Runner = Join-Path $PSScriptRoot 'run_scheduled.py'
$Action = New-ScheduledTaskAction -Execute $Python -Argument ('"{0}"' -f $Runner) -WorkingDirectory $PSScriptRoot
$Ist = [TimeSpan]::FromMinutes(330)
$Start = [DateTimeOffset]::new(2026, 12, 2, 17, 0, 0, $Ist)
$End = [DateTimeOffset]::new(2027, 1, 2, 17, 0, 0, $Ist)
$Triggers = foreach ($Hour in 17, 18, 19) {
    $Trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At $Start.AddHours($Hour - 17).LocalDateTime
    $Trigger.EndBoundary = $End.AddHours($Hour - 16).ToString('yyyy-MM-ddTHH:mm:sszzz')
    $Trigger
}
$Settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 10)
Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Triggers -Settings $Settings -Description 'Reconcile end-of-day virtual NSE trades and queue future simulated orders.'
