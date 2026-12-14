# Removes the GCIP Barchart Collector scheduled task (data and settings are kept).
$taskName = "GCIP Barchart Collector"
Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
Write-Host "Removed scheduled task '$taskName'."
