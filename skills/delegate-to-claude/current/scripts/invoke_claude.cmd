@echo off
setlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0invoke_claude.ps1" %*
exit /b %ERRORLEVEL%
