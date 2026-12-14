# Build the distributable zip: dist\GCIP_Barchart_Collector_<version>.zip
#   powershell -ExecutionPolicy Bypass -File scripts\build_release.ps1
# The zip contains the source, default configuration, scripts, documentation and tests.
# It never contains your data, database, logs, Python environment or Barchart login.
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$version = (& (Join-Path $root ".venv\Scripts\python.exe") -c "import sys; sys.path.insert(0, r'$root'); import collector; print(collector.__version__)").Trim()
$name = "GCIP_Barchart_Collector_$version"
$stage = Join-Path $root "dist\$name"
if (Test-Path $stage) { Remove-Item -Recurse -Force $stage }
New-Item -ItemType Directory -Force $stage | Out-Null

foreach ($item in @("collector", "scripts", "docs", "tests", "requirements.txt", "README.md", "pytest.ini", "Install.cmd", "Start Collector.cmd")) {
    Copy-Item -Recurse (Join-Path $root $item) (Join-Path $stage $item)
}
New-Item -ItemType Directory -Force (Join-Path $stage "config") | Out-Null
foreach ($f in @("settings.yaml", "reports.yaml", "templates.yaml")) { Copy-Item (Join-Path $root "config\$f") (Join-Path $stage "config\$f") }
Get-ChildItem $stage -Recurse -Directory -Filter "__pycache__" | Remove-Item -Recurse -Force
Get-ChildItem $stage -Recurse -Directory -Filter ".pytest_cache" | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue

$zip = Join-Path $root "dist\$name.zip"
if (Test-Path $zip) { Remove-Item -Force $zip }
Compress-Archive -Path $stage -DestinationPath $zip
Remove-Item -Recurse -Force $stage
$hash = (Get-FileHash $zip -Algorithm SHA256).Hash
Write-Host "Built $zip"
Write-Host "SHA-256 $hash"
