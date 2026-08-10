@echo off
setlocal EnableExtensions
cd /d "%~dp0"

if exist ".venv\Scripts\python.exe" goto :install

py -3.13 -c "import sys; raise SystemExit(0 if sys.version_info[:2] == (3, 13) else 1)" >nul 2>&1
if not errorlevel 1 (
  echo Creating a private Python 3.13 environment with the Windows launcher...
  py -3.13 -m venv .venv
  if errorlevel 1 goto :failed
  goto :install
)

if exist "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" (
  echo Creating a private Python 3.13 environment...
  "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" -m venv .venv
  if errorlevel 1 goto :failed
  goto :install
)

python -c "import sys; raise SystemExit(0 if sys.version_info[:2] == (3, 13) else 1)" >nul 2>&1
if not errorlevel 1 (
  echo Creating a private Python 3.13 environment...
  python -m venv .venv
  if errorlevel 1 goto :failed
  goto :install
)

echo.
echo [ERROR] Python 3.13 was not found.
echo Install Python 3.13 from python.org and select "Add python.exe to PATH".
echo Then run this file again.
pause
exit /b 1

:install
echo Installing required packages into this project only...
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto :failed
if not exist ".env" copy ".env.example" ".env" >nul
echo.
echo Setup complete. Run start-personal-evaluation.cmd.
exit /b 0

:failed
echo.
echo [ERROR] Setup failed. Keep this window open and send its screenshot to the product owner.
pause
exit /b 1
