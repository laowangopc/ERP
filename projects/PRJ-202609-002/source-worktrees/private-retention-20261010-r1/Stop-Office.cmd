@echo off
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0deploy\Stop-Office.ps1" %*
exit /b %errorlevel%
