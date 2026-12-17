@echo off
cd /d "%~dp0"
title Dialab Autolyser 250 - Navy Hospital HHIMS Bridge Installer
echo =========================================================================
echo   Dialab Autolyser 250 - Navy Hospital HHIMS Bridge (DU Works)
echo   1-Click Hospital PC Installer (Hardened Build)
echo =========================================================================
echo.

set "TARGET_DIR=C:\Autolyser_250_Navy_Bridge"
echo [1/4] Creating installation folder: %TARGET_DIR%...
if not exist "%TARGET_DIR%" mkdir "%TARGET_DIR%"

echo [2/4] Installing application engine, database, and encrypted config...
taskkill /F /IM Autolyser_250_Navy_Bridge.exe 2>nul
timeout /t 1 /nobreak >nul
copy /y "Autolyser_250_Navy_Bridge.exe" "%TARGET_DIR%\" >nul
copy /y "START_AUTOLYSER250_NAVY.bat" "%TARGET_DIR%\" >nul
copy /y "OPEN_FIREWALL_PORTS.bat" "%TARGET_DIR%\" >nul
if not exist "%TARGET_DIR%\config.ini" copy /y "config.ini" "%TARGET_DIR%\" >nul
if exist "bridge_local.db" if not exist "%TARGET_DIR%\bridge_local.db" copy /y "bridge_local.db" "%TARGET_DIR%\" >nul

echo [3/4] Opening Firewall Port 5002 and Creating Shortcuts...
netsh advfirewall firewall delete rule name="Autolyser250 Port 5002" >nul 2>&1
netsh advfirewall firewall add rule name="Autolyser250 Port 5002" dir=in action=allow protocol=TCP localport=5002 profile=any >nul 2>&1

powershell -NoProfile -ExecutionPolicy Bypass -Command "$ws = New-Object -ComObject WScript.Shell; $d = [System.Environment]::GetFolderPath('Desktop'); $s = $ws.CreateShortcut((Join-Path $d 'Dialab Autolyser 250 - Navy HHIMS Bridge.lnk')); $s.TargetPath = '%TARGET_DIR%\Autolyser_250_Navy_Bridge.exe'; $s.WorkingDirectory = '%TARGET_DIR%'; $s.Description = 'Dialab Autolyser 250 - Navy Hospital HHIMS Bridge'; $s.Save(); $sm = [System.Environment]::GetFolderPath('Programs'); $f = Join-Path $sm 'Dialab Autolyser 250'; if (!(Test-Path $f)) { New-Item -ItemType Directory -Path $f -Force | Out-Null }; $ss = $ws.CreateShortcut((Join-Path $f 'Dialab Autolyser 250 - Navy HHIMS Bridge.lnk')); $ss.TargetPath = '%TARGET_DIR%\Autolyser_250_Navy_Bridge.exe'; $ss.WorkingDirectory = '%TARGET_DIR%'; $ss.Description = 'Dialab Autolyser 250 - Navy Hospital HHIMS Bridge'; $ss.Save()"

echo [4/4] Starting Dialab Autolyser 250 Navy Bridge...
start "" "%TARGET_DIR%\Autolyser_250_Navy_Bridge.exe"

echo.
echo =========================================================================
echo   SUCCESS! Dialab Autolyser 250 Bridge is installed at %TARGET_DIR%
echo   - Desktop Shortcut:   "Dialab Autolyser 250 - Navy HHIMS Bridge"
echo   - HHIMS Target:       10.40.3.52:3306 / hhims_navy_new (Encrypted)
echo   - Management UI:      http://127.0.0.1:5155 (Admin PIN Protected)
echo =========================================================================
echo.
pause
