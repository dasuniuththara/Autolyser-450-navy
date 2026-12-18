@echo off
cd /d "%~dp0"
title Dialab Autolyser 450 - Navy Hospital HHIMS Bridge Installer
echo =========================================================================
echo   Dialab Autolyser 450 - Navy Hospital HHIMS Bridge (DU Works)
echo   1-Click Hospital PC Installer (Hardened Build)
echo =========================================================================
echo.

set "TARGET_DIR=C:\Autolyser_450_Navy_Bridge"
echo [1/4] Creating installation folder: %TARGET_DIR%...
if not exist "%TARGET_DIR%" mkdir "%TARGET_DIR%"

echo [2/4] Installing application engine, database, and encrypted config...
taskkill /F /IM Autolyser_450_Navy_Bridge.exe 2>nul
timeout /t 1 /nobreak >nul
copy /y "Autolyser_450_Navy_Bridge.exe" "%TARGET_DIR%\" >nul
copy /y "START_AUTOLYSER450_NAVY.bat" "%TARGET_DIR%\" >nul
copy /y "OPEN_FIREWALL_PORTS.bat" "%TARGET_DIR%\" >nul
if not exist "%TARGET_DIR%\config.ini" copy /y "config.ini" "%TARGET_DIR%\" >nul
if exist "bridge_local.db" if not exist "%TARGET_DIR%\bridge_local.db" copy /y "bridge_local.db" "%TARGET_DIR%\" >nul

echo [3/4] Opening Firewall Ports 5000/5001 and Creating Desktop / Auto-Startup Shortcuts...
netsh advfirewall firewall delete rule name="Autolyser450 Port 5001" >nul 2>&1
netsh advfirewall firewall add rule name="Autolyser450 Port 5001" dir=in action=allow protocol=TCP localport=5001 profile=any >nul 2>&1
netsh advfirewall firewall delete rule name="Autolyser450 Port 5000" >nul 2>&1
netsh advfirewall firewall add rule name="Autolyser450 Port 5000" dir=in action=allow protocol=TCP localport=5000 profile=any >nul 2>&1

powershell -NoProfile -ExecutionPolicy Bypass -Command "$ws = New-Object -ComObject WScript.Shell; $d = [System.Environment]::GetFolderPath('Desktop'); $s = $ws.CreateShortcut((Join-Path $d 'Dialab Autolyser 450 - Navy HHIMS Bridge.lnk')); $s.TargetPath = '%TARGET_DIR%\Autolyser_450_Navy_Bridge.exe'; $s.WorkingDirectory = '%TARGET_DIR%'; $s.Description = 'Dialab Autolyser 450 - Navy Hospital HHIMS Bridge'; $s.Save(); $sm = [System.Environment]::GetFolderPath('Programs'); $f = Join-Path $sm 'Dialab Autolyser 450'; if (!(Test-Path $f)) { New-Item -ItemType Directory -Path $f -Force | Out-Null }; $ss = $ws.CreateShortcut((Join-Path $f 'Dialab Autolyser 450 - Navy HHIMS Bridge.lnk')); $ss.TargetPath = '%TARGET_DIR%\Autolyser_450_Navy_Bridge.exe'; $ss.WorkingDirectory = '%TARGET_DIR%'; $ss.Description = 'Dialab Autolyser 450 - Navy Hospital HHIMS Bridge'; $ss.Save(); $st = [System.Environment]::GetFolderPath('Startup'); $su = $ws.CreateShortcut((Join-Path $st 'Dialab Autolyser 450 - Auto Bridge.lnk')); $su.TargetPath = '%TARGET_DIR%\Autolyser_450_Navy_Bridge.exe'; $su.Arguments = '--no-browser'; $su.WorkingDirectory = '%TARGET_DIR%'; $su.WindowStyle = 7; $su.Description = 'Auto-Start Dialab Autolyser 450 Navy HHIMS Bridge (Zero-Touch)'; $su.Save()"

echo [4/4] Starting Dialab Autolyser 450 Navy Bridge (Zero-Touch Auto Mode)...
start "" "%TARGET_DIR%\Autolyser_450_Navy_Bridge.exe"

echo.
echo =========================================================================
echo   SUCCESS! Dialab Autolyser 450 Bridge is installed at %TARGET_DIR%
echo   - Auto-Start on Boot: Enabled (Windows Startup — Zero MLT clicks needed)
echo   - Desktop Shortcut:   "Dialab Autolyser 450 - Navy HHIMS Bridge"
echo   - Protocol Mode:      AUTO (ASTM + Variable Serial Auto-Convert)
echo   - HHIMS Target:       10.40.3.52:3306 / hhims_navy_new (Encrypted)
echo   - Management UI:      http://127.0.0.1:5156 (Admin PIN Protected)
echo =========================================================================
echo.
pause
