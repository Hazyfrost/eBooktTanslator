@echo off
cd /d "%~dp0"
for %%F in ("%~dp0*.exe") do start "" "%%~fF"
