@echo off
rem GCIP Barchart Collector - double-click to start.
rem First run on a PC: installs everything, registers the background task, then opens the dashboard.
rem Later runs: starts the collector if needed and opens the dashboard in your browser.
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\launch.ps1"
