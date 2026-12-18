@echo off
rem Makes the crosshair start automatically when Windows starts.
set "PS1=%~dp0crosshair.ps1"
powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "$lnk = Join-Path ([Environment]::GetFolderPath('Startup')) 'Gray Crosshair.lnk'; $s = (New-Object -ComObject WScript.Shell).CreateShortcut($lnk); $s.TargetPath = 'powershell.exe'; $s.Arguments = '-NoProfile -STA -ExecutionPolicy Bypass -WindowStyle Hidden -File \"' + $env:PS1 + '\"'; $s.WindowStyle = 7; $s.Save()"
echo The crosshair will now start with Windows.
echo Keep this folder where it is (the shortcut points to it).
pause
