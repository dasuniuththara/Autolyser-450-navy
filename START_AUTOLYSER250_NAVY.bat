@echo off
title Dialab Autolyser 250 - Navy Hospital HHIMS Bridge
cd /d "%~dp0"
if exist "Autolyser_250_Navy_Bridge.exe" (
    echo Starting Dialab Autolyser 250 Navy Hospital HHIMS Bridge...
    start "" "Autolyser_250_Navy_Bridge.exe"
) else (
    echo Starting Python Bridge...
    python run_system.py
)
