@echo off
title Open Firewall Port 5001 for Dialab Autolyser 450
color 0a

echo =========================================================================
echo   Opening TCP Port 5001 (Dialab Autolyser 450 Analyzer) in Windows Firewall
echo =========================================================================
echo.

netsh advfirewall firewall delete rule name="Autolyser450 Port 5001" >nul 2>&1
netsh advfirewall firewall add rule name="Autolyser450 Port 5001" dir=in action=allow protocol=TCP localport=5001 profile=any
if %errorlevel% equ 0 (
    echo [SUCCESS] Port 5001 is now OPEN for Dialab Autolyser 450!
) else (
    echo [WARNING] Could not add firewall rule. Right-click this file and select "Run as Administrator".
)

echo.
pause
