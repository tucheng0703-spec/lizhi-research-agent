@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
  echo Project environment is missing. Running setup first...
  call setup.cmd
  if errorlevel 1 exit /b 1
)

if not exist ".env" copy ".env.example" ".env" >nul

echo Starting Lizhi Research Workspace at http://127.0.0.1:8000
echo Press Ctrl+C to stop.
".venv\Scripts\python.exe" -m uvicorn backend.main:app --host 127.0.0.1 --port 8000

