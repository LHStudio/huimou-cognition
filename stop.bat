@echo off
rem HuiMou Cognition - stop leftover instances (ASCII only to avoid codepage issues)
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
chcp 65001 >nul
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [ERROR] .venv not found. Run start.bat once first.
    pause
    exit /b 1
)

".venv\Scripts\python.exe" stop.py %*
pause
