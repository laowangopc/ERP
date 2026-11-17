@echo off
setlocal
echo Read-only password check. No reset, restart or login attempts.
set "LOGIN_CHECK_SCRIPT=%~dp0Check-Login.ps1"
if not exist "%LOGIN_CHECK_SCRIPT%" set "LOGIN_CHECK_SCRIPT=\\192.168.1.10\g\deploy\Check-Login.ps1"
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%LOGIN_CHECK_SCRIPT%"
set "LOGIN_CHECK_RESULT=%ERRORLEVEL%"
echo.
echo Send only the RESULT and YES/NO lines. Never send your password.
pause
exit /b %LOGIN_CHECK_RESULT%
