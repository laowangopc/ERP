@echo off
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0Install-Center.ps1"
if errorlevel 1 echo Installation did not complete. Keep this output for diagnosis.
pause
