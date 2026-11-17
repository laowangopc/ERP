@echo off
setlocal
echo Read-only center check. No installation, restart or credential changes.
set "CENTER_CHECK_SCRIPT=%~dp0Check-Center.ps1"
if not exist "%CENTER_CHECK_SCRIPT%" set "CENTER_CHECK_SCRIPT=\\192.168.1.10\g\deploy\Check-Center.ps1"
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%CENTER_CHECK_SCRIPT%"
set "CENTER_CHECK_RESULT=%ERRORLEVEL%"
echo.
echo Keep this window open and send its result or a screenshot. Do not send passwords or API keys.
pause
exit /b %CENTER_CHECK_RESULT%
