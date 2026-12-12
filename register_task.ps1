# Registers a Windows Task Scheduler job that runs run_daily.ps1 every day at 11:00; run_daily.ps1 ends it by 20:00
# (this PC's clock is set to Central Europe / Belgrade, so 11:00 local = 11am Belgrade).
# Re-run to update. Remove with: Unregister-ScheduledTask -TaskName 'estScra Daily Scraper' -Confirm:$false
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$tz = (Get-TimeZone).Id
if ($tz -ne 'Central Europe Standard Time') {
    Write-Warning "PC timezone is '$tz', not Belgrade ('Central Europe Standard Time'): 11:00 here is NOT 11am Belgrade. Adjust -At or the system timezone."
}
$action = New-ScheduledTaskAction -Execute 'powershell.exe' `
    -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$root\run_daily.ps1`"" `
    -WorkingDirectory $root
$trigger = New-ScheduledTaskTrigger -Daily -At '11:00'
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Hours 12) -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName 'estScra Daily Scraper' -Action $action -Trigger $trigger -Settings $settings `
    -Description 'Montenegro property scraper (KSI-Montenegro/estScra), daily 11:00-20:00 Belgrade time' -Force | Out-Null
Get-ScheduledTask -TaskName 'estScra Daily Scraper' | Get-ScheduledTaskInfo | Format-List TaskName, NextRunTime
