@echo off
setlocal
set SDK=C:\Users\Chirnelle\AndroidPort\sdk
"%SDK%\platform-tools\adb.exe" devices | findstr /C:"emulator-" >nul
if not errorlevel 1 "%SDK%\platform-tools\adb.exe" emu kill >nul 2>&1
timeout /t 3 /nobreak >nul
start "" "%SDK%\emulator\emulator.exe" -avd et_test -gpu auto -no-snapshot
endlocal
