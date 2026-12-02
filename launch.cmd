:: Launcher script with auto restart and logging
:: (c) Neuronic 2023

@echo off

:::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::
echo ============================================================
echo  Neuron Launcher
echo ============================================================

:: Optional parameter: an alternate settings file to use instead of
:: settings.py, e.g.  launch.cmd settings-edit.py
:: Captured here (before any cd) so a bare filename resolves relative to
:: wherever launch.cmd was run from.
SET "ALT_SETTINGS=%~f1"

:: Always clear any NEURON_SETTINGS_FILE left over from a previous run in
:: this same shell session first. Without this, running `launch.cmd
:: settings-edit.py` once and then plain `launch.cmd` later in the same
:: window would silently keep reusing settings-edit.py instead of falling
:: back to settings.py.
SET "NEURON_SETTINGS_FILE="

IF "%ALT_SETTINGS%"=="" (
    echo Settings file: settings.py [default]
) ELSE (
    IF EXIST "%ALT_SETTINGS%" (
        echo Settings file: %ALT_SETTINGS%
        SET "NEURON_SETTINGS_FILE=%ALT_SETTINGS%"
    ) ELSE (
        echo WARNING: settings file not found: %ALT_SETTINGS%
        echo Falling back to settings.py [default]
    )
)

:::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::
:: Only one Launch at a time. Two running together (e.g. a double-click)
:: each restart OBS, kill each other's freshly started OBS, and start two
:: guards - which breaks OBS's virtual camera. So if another launch.cmd that
:: started before this one is still running, this one exits. It checks the
:: running processes (not a lock file), so a Launch that was closed partway
:: never leaves anything behind that blocks the next one.
powershell -NoProfile -Command "$all = Get-CimInstance Win32_Process; $ps = $all | Where-Object { $_.ProcessId -eq $PID }; $me = $all | Where-Object { $_.ProcessId -eq $ps.ParentProcessId }; $other = $all | Where-Object { $_.Name -eq 'cmd.exe' -and $_.CommandLine -match 'launch\.cmd' -and $me -and $_.ProcessId -ne $me.ProcessId -and ($_.CreationDate -lt $me.CreationDate -or ($_.CreationDate -eq $me.CreationDate -and $_.ProcessId -lt $me.ProcessId)) } | Select-Object -First 1; if ($other) { Write-Host ('Another Launch, started at ' + $other.CreationDate.ToString('HH:mm:ss') + ', is still running.'); exit 1 } else { exit 0 }"
if errorlevel 1 (
    echo Not starting a second one. If that Launch window is stuck, close it and try again.
    timeout /t 8 /nobreak >nul
    exit /b
)
:: Remove the lock folder older versions of this script used, if present.
rmdir "%TEMP%\neuron-launch.lock" 2>nul

:::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::
echo.
echo Stopping any previously running python.exe processes...
taskkill /IM python.exe /F

:::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::
echo.
echo Pulling latest scripts from git...
cd /D "%USERPROFILE%\Documents\Neuronic\neuron-scripts"
git pull

:::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::
:: COMMENT & UNCOMMENT BELOW SCRIPTS BASED ON THE APP FUNCTIONALITIES
:::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::
:: Check for latest archive for those that are deployed as ZIP files if
:: audit_settings.checkForUpdate is True
:: e.g. Used for Unity EXEs

echo.
echo Checking for app archive updates...
py -3 "%USERPROFILE%\Documents\Neuronic\neuron-scripts\archive_update.py"

:::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::
:: Start OBS Studio, for exhibits that use it (settings.startObs)

py -3 -c "import settings_loader, settings, sys; sys.exit(0 if getattr(settings, 'startObs', False) else 1)"
if not errorlevel 1 (
    echo.
    echo Starting OBS...
    call "%USERPROFILE%\Documents\Neuronic\neuron-scripts\start_obs.cmd"
) else (
    echo.
    echo settings.startObs is False - skipping OBS.
)

:::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::
:: Report status to PulseBoard - optional, only if settings.sheetID is set

py -3 -c "import settings_loader, settings, sys; sys.exit(0 if str(getattr(settings, 'sheetID', '') or '').strip() else 1)"
if not errorlevel 1 (
    echo.
    echo Starting pulse monitor - PulseBoard status reports...
    start /min cmd /c py -3 "%USERPROFILE%\Documents\Neuronic\neuron-scripts\pulse.py"
) else (
    echo.
    echo settings.sheetID is blank - PulseBoard is off, skipping status reports.
)

:::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::
:: Background folder cleanup - only started if settings.cleanupFolders is
:: non-empty.

py -3 -c "import settings_loader, settings, sys; sys.exit(0 if getattr(settings, 'cleanupFolders', []) else 1)"
if not errorlevel 1 (
    echo.
    echo Starting background folder cleanup...
    start /min cmd /c py -3 "%USERPROFILE%\Documents\Neuronic\neuron-scripts\clean_up_folder.py" --loop
) else (
    echo.
    echo settings.cleanupFolders is empty - skipping background cleanup.
)

:::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::
:: Optional per-deployment hook to launch any auxiliary apps this exhibit
:: needs, before guard.py locks down the desktop. Not required - only runs
:: if launch_aux.cmd actually exists (copy launch_aux.cmd.sample to
:: launch_aux.cmd and customize it to use this).

if exist "%~dp0launch_aux.cmd" (
    echo.
    echo Running launch_aux.cmd...
    call "%~dp0launch_aux.cmd"
)

:::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::
:: Run and monitor the app

echo.
echo Starting guard (app monitor / kiosk lockdown)...
start /min cmd /c py -3 "%USERPROFILE%\Documents\Neuronic\neuron-scripts\guard.py"

echo.
echo ============================================================
echo  Launch complete. Press Ctrl+Shift+S in the app to quit.
echo ============================================================
:::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::
