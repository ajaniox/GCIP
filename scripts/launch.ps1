# GCIP Barchart Collector - one-click launcher. Double-click "Start Collector.cmd" in the project folder.
#
#   First run on a PC (or after a new version changed requirements.txt):
#     installs Python packages and Chromium, checks the configuration, adds Start-menu shortcuts,
#     registers the background task (starts at Windows logon, restarts on failure),
#     starts the collector and opens the dashboard in your browser.
#   Every later run:
#     starts the collector if it is not running, and opens the dashboard.
#
# Collected files go to <project folder>\Downloads by default. Change it, or add a OneDrive
# folder that receives a copy of every file, on the dashboard's Settings page.

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$venvPy = Join-Path $root ".venv\Scripts\python.exe"
$venvPyw = Join-Path $root ".venv\Scripts\pythonw.exe"
$marker = Join-Path $root ".venv\gcip_installed.txt"
$taskName = "GCIP Barchart Collector"

function Fail($text) {
    Write-Host ""
    Write-Host "  $text" -ForegroundColor Red
    Write-Host "  Log: $root\logs\collector.log"
    Read-Host "  Press Enter to close" | Out-Null
    exit 1
}

function Test-Installed {
    if (-not (Test-Path $venvPyw) -or -not (Test-Path $marker)) { return $false }
    $want = (Get-FileHash (Join-Path $root "requirements.txt") -Algorithm SHA256).Hash
    if ((Get-Content $marker -Raw).Trim() -ne $want) { return $false }
    # A .venv copied from another PC points at a Python that does not exist here.
    $ErrorActionPreference = "Continue"
    & $venvPy -c "import collector.config, playwright, fastapi" 2>&1 | Out-Null
    if ($LASTEXITCODE -ne 0) { return $false }
    if (-not (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue)) { return $false }
    return $true
}

# ---------------------------------------------------------------- install (first run only)
$firstRun = -not (Test-Installed)
if ($firstRun) {
    Write-Host "GCIP Barchart Collector: first run on this PC - installing (a few minutes)..." -ForegroundColor Cyan
    try {
        & (Join-Path $PSScriptRoot "install.ps1")
    } catch {
        Fail "Installation failed: $($_.Exception.Message)"
    }
    if (-not (Test-Installed)) { Fail "Installation did not complete (see the messages above)." }
}

# ---------------------------------------------------------------- start the collector if needed
$ErrorActionPreference = "Continue"   # Python warnings on stderr must not stop the launcher
$info = @(& $venvPy -c "from collector.config import load_settings; s = load_settings(); print(s.api.host); print(s.api.port); print(s.data_root_path)" 2>&1 | ForEach-Object { "$_".Trim() })
$ok = ($LASTEXITCODE -eq 0)
$ErrorActionPreference = "Stop"
if (-not $ok) { Fail "config\settings.yaml has a problem:`n  $($info -join "`n  ")" }
$apiHost, $apiPort, $dataRoot = $info[-3], $info[-2], $info[-1]
$url = "http://${apiHost}:${apiPort}/"

function Test-Up {
    try { Invoke-WebRequest -UseBasicParsing -Uri $url -TimeoutSec 2 | Out-Null; return $true } catch { return $false }
}
function Wait-Up($seconds) {
    $deadline = (Get-Date).AddSeconds($seconds)
    while ((Get-Date) -lt $deadline) {
        if (Test-Up) { return $true }
        Start-Sleep -Milliseconds 1000
    }
    return $false
}

if (-not (Test-Up)) {
    Write-Host "Starting the collector..."
    # Through the scheduled task, so Windows restarts it if it ever stops.
    try { Start-ScheduledTask -TaskName $taskName } catch { }
    if (-not (Wait-Up 45)) {
        # Task Scheduler disabled or blocked by policy: start it directly. A second copy
        # exits on its own if the first one was only slow to start (single-instance lock).
        Start-Process -FilePath $venvPyw -ArgumentList "-m", "collector", "run" -WorkingDirectory $root
        if (-not (Wait-Up 60)) { Fail "The collector did not start." }
    }
}

# ---------------------------------------------------------------- open the dashboard
Start-Process $url
if ($firstRun) {
    Write-Host ""
    Write-Host "  Ready. Dashboard: $url" -ForegroundColor Green
    Write-Host "  The collector now starts by itself at every Windows logon."
    Write-Host "  If Barchart asks you to log in, do it in the collector's browser window (once)."
    Write-Host "  Files are saved to $dataRoot - change it, or add a OneDrive folder, on the Settings page."
    Read-Host "  Press Enter to close this window" | Out-Null
}
exit 0
