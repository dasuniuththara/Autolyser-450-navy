@echo off
title Open Firewall Ports 5002 and 5150 for Dialab Autolyser 250
color 0a

echo =========================================================================
echo   Opening TCP Ports 5002 (Analyzer) and 5155 (Web UI) in Windows Firewall
echo =========================================================================
echo.

netsh advfirewall firewall delete rule name="Autolyser250 Port 5002" >nul 2>&1
netsh advfirewall firewall add rule name="Autolyser250 Port 5002" dir=in action=allow protocol=TCP localport=5002 profile=any
set "R1=%errorlevel%"

netsh advfirewall firewall delete rule name="Autolyser250 WebUI 5155" >nul 2>&1
netsh advfirewall firewall add rule name="Autolyser250 WebUI 5155" dir=in action=allow protocol=TCP localport=5155 profile=any
set "R2=%errorlevel%"

if %R1% equ 0 if %R2% equ 0 (
    echo [SUCCESS] Ports 5002 and 5155 are OPEN for Dialab Autolyser 250!
) else (
    echo [WARNING] Could not add firewall rules. Right-click this file and select "Run as Administrator".
)

echo.
pause
