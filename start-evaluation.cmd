@echo off
setlocal EnableExtensions
chcp 65001 >nul
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
  echo Project environment is missing. Running setup first...
  call setup.cmd
  if errorlevel 1 exit /b 1
)

if not exist ".env" copy ".env.example" ".env" >nul

powershell.exe -NoProfile -Command "if (Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue) { exit 1 }"
if errorlevel 1 (
  echo Port 8000 is already in use.
  echo Stop the normal start.cmd window with Ctrl+C, then run this file again.
  pause
  exit /b 1
)

set "APP_EVALUATION_MODE=true"
set "APP_HOST=0.0.0.0"
set "APP_PORT=8000"
if not defined EVALUATION_MAX_RUNS_PER_PARTICIPANT set "EVALUATION_MAX_RUNS_PER_PARTICIPANT=20"

if not defined EVALUATION_ACCESS_CODE (
  for /f "usebackq delims=" %%I in (`powershell.exe -NoProfile -Command "Get-Random -Minimum 100000 -Maximum 999999"`) do set "EVALUATION_ACCESS_CODE=%%I"
)

set "EVALUATION_LAN_IP="
for /f "usebackq delims=" %%I in (`powershell.exe -NoProfile -Command "Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.IPAddress -ne '127.0.0.1' -and $_.IPAddress -notlike '169.254*' } | Sort-Object InterfaceMetric | Select-Object -First 1 -ExpandProperty IPAddress"`) do set "EVALUATION_LAN_IP=%%I"

if not defined EVALUATION_LAN_IP set "EVALUATION_LAN_IP=YOUR-LAN-IP"

echo.
echo ============================================================
echo  Lizhi Research Agent - Small Group Evaluation
echo ============================================================
echo  Tester URL : http://%EVALUATION_LAN_IP%:8000/
echo  Access code: %EVALUATION_ACCESS_CODE%
echo  Question cap: %EVALUATION_MAX_RUNS_PER_PARTICIPANT% per browser
echo  Admin URL  : http://127.0.0.1:8000/admin
echo.
echo  Keep this window open during testing.
echo  If Windows Firewall asks, allow Private networks only.
echo  Do not expose port 8000 directly to the public Internet.
echo  Press Ctrl+C to stop the evaluation service.
echo ============================================================
echo.

".venv\Scripts\python.exe" -m uvicorn backend.main:app --host 0.0.0.0 --port 8000
