@echo off
rem Stops the crosshair from starting with Windows.
powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "Remove-Item (Join-Path ([Environment]::GetFolderPath('Startup')) 'Gray Crosshair.lnk') -ErrorAction SilentlyContinue"
echo Autostart removed.
pause
