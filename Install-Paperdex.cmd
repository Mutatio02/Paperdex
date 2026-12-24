@echo off
setlocal
cd /d "%~dp0"
where node.exe >nul 2>&1
if errorlevel 1 goto prerequisites
where npm.cmd >nul 2>&1
if errorlevel 1 goto prerequisites
if not exist ".venv\Scripts\python.exe" (
    where py.exe >nul 2>&1
    if errorlevel 1 (
        python -m venv .venv
    ) else (
        py -3 -m venv .venv
    )
    if errorlevel 1 goto failed
)
".venv\Scripts\python.exe" -c "import sys; raise SystemExit(sys.version_info < (3, 12))"
if errorlevel 1 goto prerequisites
".venv\Scripts\python.exe" -m pip install -e .
if errorlevel 1 goto failed
call npm.cmd --prefix apps/web ci --no-audit --no-fund
if errorlevel 1 goto failed
echo Paperdex setup is complete. Open Start-Paperdex.cmd.
pause
exit /b 0
:prerequisites
echo Install Python 3.12 or newer and Node.js 22 or newer, then run this file again.
:failed
pause
exit /b 1
