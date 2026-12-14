@echo off
rem Opens the collector's own browser profile so you can log in to Barchart once.
cd /d "%~dp0.."
.venv\Scripts\python -m collector login
