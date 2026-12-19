@echo off
rem Start the finance tools: Deephaven serving the data (native, no Docker), the Books web app, and Fava (ledger editing).
rem Deephaven and the Books app normally run already: the "Books Deephaven" and "Books Web" tasks start them at
rem sign-in (tools\setup_tasks.ps1). Running a task that is already running does nothing.
cd /d "%~dp0"
echo Refreshing dashboard data...
".venv\Scripts\python.exe" tools\export_tables.py
if not exist "deephaven\.pixi\envs\default\python.exe" (
  echo Setting up Deephaven's Java and Python, first time only...
  pushd deephaven
  pixi install
  popd
)
echo Starting Deephaven on http://localhost:10001 ...
schtasks /Run /TN "Books Deephaven" >nul 2>&1 || start "Deephaven" /min "deephaven\.pixi\envs\default\python.exe" deephaven\run_server.py
echo Starting the Books app on http://localhost:4011 ...
if not exist "web\node_modules" call npm --prefix web install --no-audit --no-fund
schtasks /Run /TN "Books Web" >nul 2>&1 || start "Books app" /min cmd /c "npm --prefix web run dev"
echo Starting Fava on http://localhost:5000 (for editing the ledger) ...
start "Fava - Personal Books" /min ".venv\Scripts\fava.exe" ledger\main.beancount
echo Waiting for Deephaven to come up...
timeout /t 25 /nobreak >nul
start "" "http://localhost:4011"
echo Done. If the app can't reach the books server yet, give Deephaven a minute and press Retry.
echo Logs: deephaven\server.log and web\server.log
echo Old deephaven.ui dashboard: http://localhost:10001/iframe/widget/?name=finance_dashboard
timeout /t 15
