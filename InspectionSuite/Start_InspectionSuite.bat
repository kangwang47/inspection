@echo off
setlocal
cd /d "%~dp0"
"%~dp0runtime\python.exe" "%~dp0deploy.py" --root "%~dp0." start
if errorlevel 1 pause
