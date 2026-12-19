# Schedule the Quicken download + QIF export (quicken_export.py --if-due).
#
# Triggers: nightly 1:30 AM, every unlock (after 1 min) and every sign-in (after 2 min).
# The export drives the Quicken UI, which Windows refuses behind the lock screen, so the
# nightly run usually finds the PC locked and skips; the next unlock then does the export.
# --if-due makes every run a quiet no-op when locked or already exported today, so this
# exports at most once a day. A successful export runs books_sync.py straight away.
#
# Run once in PowerShell (not as admin):
#   powershell -ExecutionPolicy Bypass -File "<this folder>\setup_export_task.ps1"
$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$script = Join-Path $here "quicken_export.py"
$pyw = (Get-Command pyw -ErrorAction SilentlyContinue).Source
if (-not $pyw) { $pyw = (Get-Command py).Source }
$user = "$env:USERDOMAIN\$env:USERNAME"

$action = New-ScheduledTaskAction -Execute $pyw -Argument "-3 `"$script`" --if-due" -WorkingDirectory $here

$nightly = New-ScheduledTaskTrigger -Daily -At 1:30am
$logon = New-ScheduledTaskTrigger -AtLogOn -User $user
$logon.Delay = "PT2M"
$cls = Get-CimClass -Namespace Root/Microsoft/Windows/TaskScheduler -ClassName MSFT_TaskSessionStateChangeTrigger
$unlock = New-CimInstance -CimClass $cls -ClientOnly
$unlock.StateChange = 8   # TASK_SESSION_UNLOCK
$unlock.UserId = $user
$unlock.Delay = "PT1M"
$unlock.Enabled = $true

$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -DontStopOnIdleEnd -AllowStartIfOnBatteries `
              -ExecutionTimeLimit (New-TimeSpan -Minutes 25) -MultipleInstances IgnoreNew
# Interactive = runs in your signed-in desktop session (required for UI automation).
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive
Register-ScheduledTask -TaskName "Quicken Export" -Action $action -Trigger @($nightly, $logon, $unlock) `
  -Settings $settings -Principal $principal -Force | Out-Null
Write-Host "Scheduled 'Quicken Export': nightly 1:30 AM, on unlock, and at sign-in (once a day, --if-due)."
Write-Host "Test now: Start-ScheduledTask 'Quicken Export'  (log in automation\logs\<date>.log)"
