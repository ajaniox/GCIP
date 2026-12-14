# Installing the GCIP Barchart Collector

Works on Windows 10 and 11, on 8 GB and 16 GB computers. No administrator rights,
no server, no extra subscription. Antivirus stays on: the collector is ordinary Python
code run from its own folder, not a packed executable.

## Install

1. Unzip `GCIP_Barchart_Collector_<version>.zip` where the program should live
   (for example `C:\GCIP\BarchartCollector`).
2. Double-click **Start Collector.cmd**. The first time on a PC it:
   * checks for Python 3.11 or newer and offers to install Python 3.12 with `winget` if missing
     (or install it from https://www.python.org/downloads/ and tick *Add python.exe to PATH*);
   * creates the program's private Python environment (`.venv`), installs the packages and Chromium;
   * uses `<program folder>\Downloads` as the data folder (change it, or add a OneDrive folder that gets a copy
     of every file, on the dashboard's **Settings** page, then press **Restart**);
   * checks the configuration;
   * adds **Start > GCIP Barchart Collector** shortcuts;
   * registers the collector to start at Windows logon (restarted automatically if it ever stops);
   * starts the collector and opens the dashboard at http://127.0.0.1:8765/.

   Every later double-click only starts the collector if it is not running and opens the dashboard.
   (**Install.cmd** still does the install step alone, with no browser.)
3. If Barchart asks you to log in, do it in the collector's browser window (once), or use
   Start > GCIP Barchart Collector > **Log in to Barchart**. Press **Resume** to start scheduled collection.

Options (PowerShell): `scripts\install.ps1 -InstallDir <folder> -DataDir <folder> -NoStartup -NoShortcuts`.

## Upgrade

Unzip the new version over the old folder and double-click **Start Collector.cmd** (it reinstalls by itself
when the package list changed), or run **Install.cmd** again,
pointing at the existing folder if different (`Install.cmd "C:\GCIP\BarchartCollector"`).
Your `config\*.yaml`, database, logs, collected files and Barchart login are kept;
configuration files that are new in the version are added. Press **Restart** on the dashboard.

## Uninstall

Start > GCIP Barchart Collector > **Uninstall**. It removes the startup task and the shortcuts and stops the
collector. Settings, the database, the Barchart login and every collected file are kept; delete the program
folder and the data folder yourself if you want them gone.

## Building the zip (developer)

```
powershell -ExecutionPolicy Bypass -File scripts\build_release.ps1
```
creates `dist\GCIP_Barchart_Collector_<version>.zip` with the source, default configuration, scripts,
documentation and tests. It never includes data, logs, the database or the browser profile.

## Running the tests (developer)

```
.venv\Scripts\python -m pytest
```
The tests use a fake browser and never contact Barchart.
