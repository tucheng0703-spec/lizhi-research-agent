@echo off
setlocal EnableExtensions
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
  call setup-portable.cmd
  if errorlevel 1 exit /b 1
)

".venv\Scripts\python.exe" scripts\build_personal_package.py
if errorlevel 1 (
  echo [ERROR] Package build failed.
  pause
  exit /b 1
)

echo.
echo The clean personal package is ready in the dist folder.
pause
