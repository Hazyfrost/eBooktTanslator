@echo off
setlocal
cd /d "%~dp0"
set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"

echo Starting workbench directly from source.
echo This console keeps the server log visible; close it to stop the server.
echo URL: http://127.0.0.1:8765/
echo.
"%PY%" run.py
echo.
echo Server stopped.
pause
