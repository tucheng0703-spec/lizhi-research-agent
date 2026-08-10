@echo off
setlocal EnableExtensions
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
  call setup-portable.cmd
  if errorlevel 1 exit /b 1
)

if not exist ".env" copy ".env.example" ".env" >nul

powershell.exe -NoProfile -Command "if (Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue) { exit 1 }"
if errorlevel 1 (
  echo Port 8000 is already in use.
  echo Close the other Lizhi window with Ctrl+C, then run this file again.
  pause
  exit /b 1
)

set "APP_EVALUATION_MODE=true"
set "EVALUATION_PROFILE=personal_local"
set "EVALUATION_ACCESS_CODE="
set "APP_HOST=127.0.0.1"
set "APP_PORT=8000"
if not defined EVALUATION_MAX_RUNS_PER_PARTICIPANT set "EVALUATION_MAX_RUNS_PER_PARTICIPANT=20"

echo.
echo ============================================================
echo  Lizhi Research Agent - Personal Local Evaluation
echo ============================================================
echo  Open: http://127.0.0.1:8000/
echo  Your literature and database stay on this computer.
echo  Configure your own folder from the Local Literature page.
echo  Press Ctrl+C to stop.
echo ============================================================
echo.

start "" /b powershell.exe -NoProfile -WindowStyle Hidden -Command "Start-Sleep -Seconds 3; Start-Process 'http://127.0.0.1:8000/'"
".venv\Scripts\python.exe" -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
