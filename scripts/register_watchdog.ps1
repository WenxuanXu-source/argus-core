$ErrorActionPreference = "Stop"
$py = "F:\Xu Wenxuan\ARGUS\core\.venv\Scripts\python.exe"
$wd = "F:\Xu Wenxuan\ARGUS\scripts\watchdog.py"
$core = "F:\Xu Wenxuan\ARGUS\core"

$action = New-ScheduledTaskAction -Execute $py -Argument "`"$wd`"" -WorkingDirectory $core
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 2)
$startupTrigger = New-ScheduledTaskTrigger -AtStartup
$triggers = @($trigger, $startupTrigger)
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 5)

try {
    $principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType S4U -RunLevel Highest
    Register-ScheduledTask -TaskName "ARGUS Watchdog" -Action $action -Trigger $triggers -Settings $settings -Principal $principal -Force | Out-Null
    Write-Output "registered ARGUS Watchdog (S4U, runs whether logged on or not)"
} catch {
    $principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
    Register-ScheduledTask -TaskName "ARGUS Watchdog" -Action $action -Trigger $triggers -Settings $settings -Principal $principal -Force | Out-Null
    Write-Output "registered ARGUS Watchdog (Interactive, runs when logged on; S4U needs admin)"
}