@echo off
rem HuiMou Cognition - demo mode (no camera needed, 5x speed)
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
chcp 65001 >nul
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Please run start.bat first to install dependencies.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" run.py --demo --demo-speed 5
pause
