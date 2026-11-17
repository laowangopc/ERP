@echo off
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0deploy\Start-Office.ps1" %*
exit /b %errorlevel%
