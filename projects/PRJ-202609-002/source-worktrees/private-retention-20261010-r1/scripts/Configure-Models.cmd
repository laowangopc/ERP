@echo off
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0Configure-Models.ps1" %*
if errorlevel 1 echo Model configuration stopped. Keep backups, logs and any pending marker. Do not reinstall over data.
pause
