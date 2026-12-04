@echo off
setlocal
cd /d "%~dp0"
set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"

"%PY%" -m PyInstaller --version >nul 2>&1
if errorlevel 1 (
  echo Installing PyInstaller (build-time only) ...
  "%PY%" -m pip install "pyinstaller>=6,<7"
  if errorlevel 1 goto :fail
)

"%PY%" build_exe.py
if errorlevel 1 goto :fail

echo.
echo Done. Double-click the exe in this folder to open the workbench.
echo Edit app\*.py any time - no rebuild needed, just restart.
pause
exit /b 0

:fail
echo.
echo Build failed. See messages above.
pause
exit /b 1
