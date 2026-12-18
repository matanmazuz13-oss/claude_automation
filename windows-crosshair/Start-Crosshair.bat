@echo off
rem Starts the gray full-screen crosshair (runs in the background, icon near the clock).
start "" powershell.exe -NoProfile -STA -ExecutionPolicy Bypass -WindowStyle Hidden -File "%~dp0crosshair.ps1"
