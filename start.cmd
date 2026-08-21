@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
  echo Project environment is missing. Running setup first...
  call setup.cmd
  if errorlevel 1 exit /b 1
)

if not exist ".env" copy ".env.example" ".env" >nul

rem A process launched from an older Explorer/Codex session may not inherit a
rem newly-added Windows user variable. Read the user's DeepSeek-compatible key
rem without printing it or persisting it into the repository.
if not defined OPENAI_API_KEY (
  for /f "tokens=2,*" %%A in ('reg query "HKCU\Environment" /v OPENAI_API_KEY 2^>nul ^| findstr /R /C:"OPENAI_API_KEY"') do set "OPENAI_API_KEY=%%B"
)

echo Starting Lizhi Research Workspace at http://127.0.0.1:8000
echo Press Ctrl+C to stop.
".venv\Scripts\python.exe" -m uvicorn backend.main:app --host 127.0.0.1 --port 8000

