@echo off
cd /d "%~dp0"
set "ET_DATA_DIR=%~dp0data"
if exist "%~dp0release\native-win\ETNative.exe" (
  start "" "%~dp0release\native-win\ETNative.exe"
) else if exist "%~dp0native-win\ETNative.exe" (
  start "" "%~dp0native-win\ETNative.exe"
) else if exist "%~dp0.venv\Scripts\pythonw.exe" (
  start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0run_native.pyw"
) else (
  for %%F in ("%~dp0*.exe") do start "" "%%~fF"
)
