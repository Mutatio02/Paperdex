@echo off
setlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\start-paperdex.ps1" -RestartApi
if errorlevel 1 pause
