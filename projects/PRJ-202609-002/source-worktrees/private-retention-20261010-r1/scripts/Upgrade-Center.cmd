@echo off
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0Upgrade-Center.ps1" %*
if errorlevel 1 echo Upgrade did not complete. Keep the candidate directory and this output for diagnosis.
pause
