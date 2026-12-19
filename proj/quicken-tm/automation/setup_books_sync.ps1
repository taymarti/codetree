# Replace the 2:40 AM Quicken GUI task with a UI-free books sync at 3:00 AM.
# Run once in PowerShell:  powershell -ExecutionPolicy Bypass -File "<this folder>\setup_books_sync.ps1"
$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
Unregister-ScheduledTask -TaskName "Briefing Binder - Quicken Export" -Confirm:$false -ErrorAction SilentlyContinue
$repo = Split-Path -Parent $here   # the quicken-tm project root
$py = Join-Path $repo ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $py)) { $py = Join-Path $repo ".venv\Scripts\python.exe" }
$action  = New-ScheduledTaskAction -Execute $py -Argument "`"$here\books_sync.py`"" -WorkingDirectory $here
$trigger = New-ScheduledTaskTrigger -Daily -At 3:00am
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 20)
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive
Register-ScheduledTask -TaskName "Quicken Books Sync" -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Force | Out-Null
Write-Host "Removed 'Briefing Binder - Quicken Export'. Scheduled 'Quicken Books Sync' daily 3:00 AM."
Write-Host "Test now: Start-ScheduledTask 'Quicken Books Sync'  (log in automation\logs\books-<date>.log)"
