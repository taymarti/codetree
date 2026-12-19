# Keep the Books app running in the background, with no windows. Registers two Task Scheduler tasks,
# each started at sign-in and restarted by Windows if its supervisor dies:
#   "Books Deephaven"  tools\serve_deephaven.py  Deephaven on 127.0.0.1:10001 (native, no Docker)
#   "Books Web"        tools\serve_web.py        the React app on 127.0.0.1:4011 (tailscale serve points here)
# Run once in PowerShell (not as admin), after `pixi install` in deephaven\:
#   powershell -ExecutionPolicy Bypass -File tools\setup_tasks.ps1
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$pyw = Join-Path $root ".venv\Scripts\pythonw.exe"   # the supervisors need only the standard library
$user = "$env:USERDOMAIN\$env:USERNAME"

$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
  -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew `
  -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user

foreach ($task in @(
    @{ Name = "Books Deephaven"; Script = "serve_deephaven.py"; Log = "deephaven\server.log" },
    @{ Name = "Books Web"; Script = "serve_web.py"; Log = "web\server.log" })) {
  $action = New-ScheduledTaskAction -Execute $pyw -Argument "`"$root\tools\$($task.Script)`"" -WorkingDirectory $root
  Register-ScheduledTask -TaskName $task.Name -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Force | Out-Null
  Start-ScheduledTask -TaskName $task.Name
  Write-Host "Scheduled '$($task.Name)' at sign-in and started it. Log: $($task.Log)"
}
