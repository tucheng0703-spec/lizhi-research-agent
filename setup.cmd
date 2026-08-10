@echo off
setlocal
cd /d "%~dp0"

set "PYTHON313=%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
if not exist "%PYTHON313%" (
  echo [ERROR] PyCharm Python 3.13 was not found:
  echo %PYTHON313%
  echo Open PyCharm and verify the configured interpreter.
  pause
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  echo Creating local Python 3.13 environment...
  "%PYTHON313%" -m venv .venv
  if errorlevel 1 goto :failed
)

echo Installing project dependencies with uv...
"%PYTHON313%" -m uv pip install --python ".venv\Scripts\python.exe" -r requirements.txt
if errorlevel 1 goto :failed

if not exist ".env" copy ".env.example" ".env" >nul
echo.
echo Setup complete. Run start.cmd to open the local workspace.
exit /b 0

:failed
echo.
echo [ERROR] Setup failed. Review the message above.
pause
exit /b 1
