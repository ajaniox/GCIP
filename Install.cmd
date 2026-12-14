@echo off
rem GCIP Barchart Collector - double-click to install or upgrade.
rem Optional: Install.cmd "C:\Program Folder" to install somewhere else.
cd /d "%~dp0"
if "%~1"=="" (
  powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\install.ps1"
) else (
  powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\install.ps1" -InstallDir "%~1"
)
echo.
pause
