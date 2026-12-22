@echo off
if not exist "%~dp0.venv\Scripts\python.exe" (
  echo Run setup.cmd first.
  pause
  exit /b 1
)
"%~dp0.venv\Scripts\python.exe" "%~dp0server\voice.py" %*
set result=%errorlevel%
if "%~1"=="" pause
exit /b %result%
