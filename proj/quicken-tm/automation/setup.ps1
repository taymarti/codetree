# Briefing Binder - Quicken export setup. Run once in PowerShell (not as admin):
#   powershell -ExecutionPolicy Bypass -File "<this folder>\setup.ps1"
$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$script = Join-Path $here "quicken_export.py"

if (-not (Get-Command py -ErrorAction SilentlyContinue)) {
  Write-Host "Installing Python 3.12 (winget)..."
  winget install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements
  Write-Host "Close and reopen PowerShell, then run setup.ps1 again."; exit
}
py -3 -m pip install --user --upgrade pywinauto keyring pillow

$ans = Read-Host "Does Quicken ask for a data-file password when it opens? (y/N)"
if ($ans -match '^[yY]') { py -3 -c "import keyring,getpass; keyring.set_password('quicken-binder','datafile',getpass.getpass('Quicken data-file password: '))" }
$ans = Read-Host "Does One Step Update ask for your Password Vault password? (y/N)"
if ($ans -match '^[yY]') { py -3 -c "import keyring,getpass; keyring.set_password('quicken-binder','vault',getpass.getpass('Password Vault password: '))" }

$pyw = (Get-Command pyw -ErrorAction SilentlyContinue).Source
if (-not $pyw) { $pyw = (Get-Command py).Source }
# The export drives the Quicken UI, so it is run by hand (shortcut below); the books sync is scheduled by setup_books_sync.ps1.
$lnk = Join-Path ([Environment]::GetFolderPath("Desktop")) "Quicken Export for Binder.lnk"
$ws = New-Object -ComObject WScript.Shell; $s = $ws.CreateShortcut($lnk)
$s.TargetPath = $pyw; $s.Arguments = "-3 `"$script`""; $s.WorkingDirectory = $here; $s.Save()
Write-Host "Desktop shortcut created. Test now: close Quicken, then double-click the shortcut and watch it run."
