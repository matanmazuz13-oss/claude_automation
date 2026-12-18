@echo off
rem Stops the crosshair and brings back the normal Windows cursor.
powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "Get-CimInstance Win32_Process -Filter \"Name='powershell.exe'\" | Where-Object { $_.CommandLine -like '*crosshair.ps1*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }; Add-Type -Name C -Namespace W -MemberDefinition '[DllImport(\"user32.dll\")] public static extern bool SystemParametersInfo(uint a, uint b, System.IntPtr c, uint d);'; [W.C]::SystemParametersInfo(0x57, 0, [System.IntPtr]::Zero, 0) | Out-Null"
echo Crosshair stopped.
timeout /t 2 >nul
