# Registers the GCIP Barchart Collector to start at Windows logon and restart on failure.
# It runs in your user session (not as a service) so the browser window can be shown
# when Barchart needs you to log in or complete a security check.
#
#   powershell -ExecutionPolicy Bypass -File scripts\install_task.ps1

$ErrorActionPreference = "Stop"
$project = Split-Path -Parent $PSScriptRoot
$pythonw = Join-Path $project ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $pythonw)) { throw "Virtual environment not found: $pythonw. Run scripts\setup.cmd first." }

$taskName = "GCIP Barchart Collector"
$action = New-ScheduledTaskAction -Execute $pythonw -Argument "-m collector run" -WorkingDirectory $project
$trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$settings = New-ScheduledTaskSettingsSet `
    -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings `
    -Principal $principal -Description "Collects Barchart reports for GCIP. Dashboard: http://127.0.0.1:8765/" -Force | Out-Null

Write-Host "Installed scheduled task '$taskName'. It starts at your next logon."
Write-Host "Start it now with:  Start-ScheduledTask -TaskName '$taskName'"
