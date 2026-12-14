# GCIP Barchart Collector - uninstall.
#   powershell -ExecutionPolicy Bypass -File scripts\uninstall.ps1 [-RemoveProgram]
#
# Removes the startup task and the Start-menu shortcuts. Collected files, settings,
# the database and the Barchart login are kept unless you delete the folders yourself.
# -RemoveProgram also deletes the program's Python environment (.venv).
param([switch]$RemoveProgram)
$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot

Unregister-ScheduledTask -TaskName "GCIP Barchart Collector" -Confirm:$false -ErrorAction SilentlyContinue
Write-Host "Startup task removed."
$menu = Join-Path ([Environment]::GetFolderPath("Programs")) "GCIP Barchart Collector"
if (Test-Path $menu) { Remove-Item -Recurse -Force $menu; Write-Host "Start-menu shortcuts removed." }
try { Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8765/api/control/stop" -Headers @{"X-Collector" = "1"} -TimeoutSec 5 | Out-Null; Write-Host "Collector stopped." } catch { }
if ($RemoveProgram) {
    Start-Sleep -Seconds 3
    Remove-Item -Recurse -Force (Join-Path $root ".venv") -ErrorAction SilentlyContinue
    Write-Host "Program environment removed."
}
Write-Host ""
Write-Host "Kept: $root\config, $root\data, $root\browser_profiles and your collected files."
