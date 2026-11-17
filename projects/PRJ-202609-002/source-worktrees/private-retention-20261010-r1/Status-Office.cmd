@echo off
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0deploy\Status-Office.ps1" %*
exit /b %errorlevel%
