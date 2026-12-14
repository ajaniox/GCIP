@echo off
rem Starts the collector in this console window and opens the dashboard.
cd /d "%~dp0.."
.venv\Scripts\python -m collector run --open-dashboard
