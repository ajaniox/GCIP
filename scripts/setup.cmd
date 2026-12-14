@echo off
rem One-time setup: virtual environment, packages and the Chromium browser.
cd /d "%~dp0.."
if not exist .venv\Scripts\python.exe (
  python -m venv .venv || goto :error
)
.venv\Scripts\python -m pip install --upgrade pip || goto :error
.venv\Scripts\python -m pip install -r requirements.txt || goto :error
.venv\Scripts\python -m playwright install chromium || goto :error
.venv\Scripts\python -m collector check
echo.
echo Setup complete. Next: scripts\login.cmd
exit /b 0
:error
echo Setup failed.
exit /b 1
