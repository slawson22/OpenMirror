@echo off
cd /d "%~dp0"
where py >nul 2>&1
if errorlevel 1 (
  set "PYTHON=python"
) else (
  set "PYTHON=py -3"
)
if not exist ".venv\Scripts\python.exe" (
  %PYTHON% -m venv .venv
  if errorlevel 1 goto fail
)
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto fail
".venv\Scripts\python.exe" app.py %*
if errorlevel 1 goto fail
exit /b 0
:fail
echo LocalLink could not start. Check Python, internet for the initial install, and free ports.
pause
exit /b 1
