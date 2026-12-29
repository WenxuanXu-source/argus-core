# 注册「ARGUS Watchdog」计划任务：每 2 分钟运行 watchdog.py，Core 宕机时自愈。
# 用法（避开执行策略）：
#   powershell -NoProfile -ExecutionPolicy Bypass -File "F:\Xu Wenxuan\ARGUS\scripts\register_watchdog.ps1"
$ErrorActionPreference = "Stop"
$py = "F:\Xu Wenxuan\ARGUS\core\.venv\Scripts\python.exe"
$wd = "F:\Xu Wenxuan\ARGUS\scripts\watchdog.py"
$core = "F:\Xu Wenxuan\ARGUS\core"

$action = New-ScheduledTaskAction -Execute $py -Argument "`"$wd`"" -WorkingDirectory $core
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 2)
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 5)

# 优先 S4U（无论是否登录都运行，需管理员）；失败则回退到当前用户交互式（登录时运行）。
try {
    $principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType S4U -RunLevel Highest
    Register-ScheduledTask -TaskName "ARGUS Watchdog" -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Force | Out-Null
    Write-Output "registered ARGUS Watchdog (S4U, runs whether logged on or not)"
} catch {
    $principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
    Register-ScheduledTask -TaskName "ARGUS Watchdog" -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Force | Out-Null
    Write-Output "registered ARGUS Watchdog (Interactive, runs when logged on; S4U needs admin)"
}