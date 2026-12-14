# GCIP Barchart Collector - installer / upgrader for Windows 10 and 11.
#
#   Double-click Install.cmd, or:
#   powershell -ExecutionPolicy Bypass -File scripts\install.ps1 [-InstallDir <folder>] [-DataDir <folder>]
#                                                               [-NoStartup] [-NoShortcuts] [-Quiet]
#
# What it does (nothing needs administrator rights):
#   1. checks for Python 3.11+ (offers to install it with winget if it is missing)
#   2. copies the application to the install folder (default: this folder)
#      - an upgrade keeps config\*.yaml, data\, logs\ and the Barchart browser profile
#   3. creates the private Python environment, installs the packages and Chromium
#   4. sets the data folder, checks the configuration
#   5. creates Start-menu shortcuts and starts the collector at Windows logon
# It does not change antivirus settings, does not need a server and stores no passwords.

param(
    [string]$InstallDir = "",
    [string]$DataDir = "",
    [switch]$NoStartup,
    [switch]$NoShortcuts,
    [switch]$Quiet
)
$ErrorActionPreference = "Stop"
$source = Split-Path -Parent $PSScriptRoot
if (-not $InstallDir) { $InstallDir = $source }
$InstallDir = [IO.Path]::GetFullPath($InstallDir)

function Say($text) { Write-Host "  $text" }
function Step($text) { Write-Host ""; Write-Host "== $text" -ForegroundColor Cyan }

# ---------------------------------------------------------------- 1. Python
Step "Checking Python"
function Find-Python {
    $cands = @(@("py", "-3"), @("python"))
    # Python installed without "Add python.exe to PATH" and without the py launcher: look in the usual folders.
    $roots = @("$env:LOCALAPPDATA\Programs\Python", "$env:ProgramFiles", "${env:ProgramFiles(x86)}") | Where-Object { $_ -and (Test-Path $_) }
    foreach ($root in $roots) {
        Get-ChildItem $root -Directory -Filter "Python3*" -ErrorAction SilentlyContinue |
            Sort-Object { [int](($_.Name -replace '\D', '') + '0') } -Descending |
            ForEach-Object { $exe = Join-Path $_.FullName "python.exe"; if (Test-Path $exe) { $cands += ,@($exe) } }
    }
    foreach ($cand in $cands) {
        try {
            $exe = $cand[0]; $args2 = @($cand | Select-Object -Skip 1)
            $v = & $exe @args2 -c "import sys; print('%d.%d' % sys.version_info[:2]); print(sys.executable)" 2>$null
            if ($LASTEXITCODE -eq 0 -and $v) {
                $parts = $v -split "`r?`n"
                $ver = [version]$parts[0]
                if ($ver -ge [version]"3.11") { return $parts[1].Trim() }
            }
        } catch { }
    }
    return $null
}
$python = Find-Python
if (-not $python) {
    Say "Python 3.11 or newer was not found."
    $answer = if ($Quiet) { "n" } else { Read-Host "  Install Python 3.12 now with winget? (y/n)" }
    if ($answer -match "^[yY]") {
        winget install --id Python.Python.3.12 -e --scope user --accept-package-agreements --accept-source-agreements
        $env:Path = [Environment]::GetEnvironmentVariable("Path", "User") + ";" + [Environment]::GetEnvironmentVariable("Path", "Machine")
        $python = Find-Python
    }
    if (-not $python) { throw "Please install Python 3.12 from https://www.python.org/downloads/ (tick 'Add python.exe to PATH') and run the installer again." }
}
Say "Using $python"

# ---------------------------------------------------------------- 2. files
Step "Installing to $InstallDir"
$upgrade = Test-Path (Join-Path $InstallDir "config\settings.yaml")
if ($InstallDir -ne $source) {
    New-Item -ItemType Directory -Force $InstallDir | Out-Null
    $copy = @("collector", "scripts", "docs", "tests", "requirements.txt", "README.md", "pytest.ini", "Install.cmd", "Start Collector.cmd")
    foreach ($item in $copy) {
        $from = Join-Path $source $item
        if (Test-Path $from) {
            $to = Join-Path $InstallDir $item
            if (Test-Path $to -PathType Container) { Remove-Item -Recurse -Force $to }
            Copy-Item -Recurse -Force $from $to
        }
    }
    # Configuration: keep the user's files on an upgrade; add files that are new in this version.
    $cfgTo = Join-Path $InstallDir "config"
    New-Item -ItemType Directory -Force $cfgTo | Out-Null
    foreach ($f in Get-ChildItem (Join-Path $source "config") -File) {
        $dest = Join-Path $cfgTo $f.Name
        if (-not (Test-Path $dest)) { Copy-Item $f.FullName $dest; Say "added config\$($f.Name)" }
        else { Say "kept your config\$($f.Name)" }
    }
    Get-ChildItem $InstallDir -Recurse -Directory -Filter "__pycache__" | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
} else {
    Say "Installing in place."
}
if ($upgrade) { Say "Existing installation found: settings, reports, data and the Barchart login are kept." }

# ---------------------------------------------------------------- 3. environment
Step "Preparing the Python environment (a few minutes the first time)"
$venvDir = Join-Path $InstallDir ".venv"
$venvPy = Join-Path $venvDir "Scripts\python.exe"
if (Test-Path $venvPy) {
    # A .venv copied from another PC points at a Python that does not exist here: rebuild it.
    $ok = $false
    try { & $venvPy -c "import sys" 2>$null; $ok = ($LASTEXITCODE -eq 0) } catch { }
    if (-not $ok) {
        Say "The existing Python environment does not work on this PC (copied from another computer?). Rebuilding it."
        Remove-Item -Recurse -Force $venvDir
    }
}
if (-not (Test-Path $venvPy)) { & $python -m venv $venvDir; if ($LASTEXITCODE) { throw "could not create the Python environment" } }
& $venvPy -m pip install --upgrade pip --quiet --disable-pip-version-check
& $venvPy -m pip install -r (Join-Path $InstallDir "requirements.txt") --quiet --disable-pip-version-check
if ($LASTEXITCODE) { throw "package installation failed (check the internet connection and try again)" }
Say "Packages installed."
& $venvPy -m playwright install chromium
if ($LASTEXITCODE) { throw "Chromium installation failed" }
Say "Chromium installed."

# ---------------------------------------------------------------- 4. configuration
Step "Configuration"
Push-Location $InstallDir
try {
    if ($DataDir) {
        $d = $DataDir -replace "\\", "/"
        & $venvPy -c "from collector.config import update_settings_file; update_settings_file({'data_root': r'$d'})"
        Say "Data folder set to $DataDir"
    } else {
        Say "Data folder: settings.yaml data_root (default: $InstallDir\Downloads). Change it, or add a OneDrive folder, on the dashboard's Settings page."
    }
    & $venvPy -m collector check
    if ($LASTEXITCODE) { throw "the configuration check failed (see the message above)" }
} finally { Pop-Location }

# ---------------------------------------------------------------- 5. shortcuts and startup
if (-not $NoShortcuts) {
    Step "Start-menu shortcuts"
    $menu = Join-Path ([Environment]::GetFolderPath("Programs")) "GCIP Barchart Collector"
    New-Item -ItemType Directory -Force $menu | Out-Null
    $shell = New-Object -ComObject WScript.Shell
    function Link($name, $target, $arguments, $icon) {
        $l = $shell.CreateShortcut((Join-Path $menu "$name.lnk"))
        $l.TargetPath = $target; $l.Arguments = $arguments; $l.WorkingDirectory = $InstallDir
        if ($icon) { $l.IconLocation = $icon }
        $l.Save()
    }
    $pyw = Join-Path $InstallDir ".venv\Scripts\pythonw.exe"
    Link "Barchart Collector" $pyw "-m collector run --open-dashboard" ""
    Link "Collector dashboard" "http://127.0.0.1:8765/" "" ""
    Link "Log in to Barchart" (Join-Path $InstallDir "scripts\login.cmd") "" ""
    Link "Uninstall Barchart Collector" "powershell.exe" "-ExecutionPolicy Bypass -File `"$(Join-Path $InstallDir 'scripts\uninstall.ps1')`"" ""
    Say "Created in Start > GCIP Barchart Collector"
}
if (-not $NoStartup) {
    Step "Start with Windows"
    & powershell -ExecutionPolicy Bypass -File (Join-Path $InstallDir "scripts\install_task.ps1")
}

# Marker read by scripts\launch.ps1 ("Start Collector.cmd"): installation finished for this requirements.txt.
# A changed requirements.txt (new version unzipped over the old one) makes the launcher install again.
(Get-FileHash (Join-Path $InstallDir "requirements.txt") -Algorithm SHA256).Hash |
    Set-Content -Encoding ascii (Join-Path $venvDir "gcip_installed.txt")

Step "Done"
if (-not $upgrade) {
    Say "Next steps:"
    Say "  1. Double-click 'Start Collector.cmd' (starts the collector and opens the dashboard at http://127.0.0.1:8765/)"
    Say "  2. If Barchart asks you to log in, do it in the collector's browser window (once)"
} else {
    Say "Upgrade complete. Restart the collector (dashboard: Restart) to use the new version."
}
