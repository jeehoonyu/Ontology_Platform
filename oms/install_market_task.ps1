$ErrorActionPreference = "Stop"
$python = Join-Path (Split-Path (Get-Command python.exe).Source) "pythonw.exe"
$script = Join-Path $PSScriptRoot "daily_markets.py"
$action = New-ScheduledTaskAction -Execute $python -Argument ('"' + $script + '"') -WorkingDirectory $PSScriptRoot
$trigger = @(
    New-ScheduledTaskTrigger -Daily -At "16:30"
    New-ScheduledTaskTrigger -Daily -At "17:15"
)
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 1)
Register-ScheduledTask -TaskName "OntologyPlatform-Markets" -Action $action -Trigger $trigger -Settings $settings -Description "Archive daily market news and closes for 100 companies"
