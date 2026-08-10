@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
set "PYTHONUTF8=1"

if not exist ".venv\Scripts\python.exe" (
  echo Project environment is missing. Running setup first...
  call setup.cmd
  if errorlevel 1 exit /b 1
)

if "%~1"=="" (
  ".venv\Scripts\python.exe" -X utf8 -m backend.agents.cli
) else (
  ".venv\Scripts\python.exe" -X utf8 -m backend.agents.cli %*
)
