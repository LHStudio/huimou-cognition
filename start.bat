@echo off
rem HuiMou Cognition - one-click launcher (ASCII only to avoid codepage issues)
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
chcp 65001 >nul
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [1/2] Creating venv and installing dependencies, first run may take a few minutes ...
    python -m venv .venv
    call ".venv\Scripts\python.exe" -m pip install --upgrade pip
    call ".venv\Scripts\python.exe" -m pip install -r requirements.txt
    if errorlevel 1 (
        echo [ERROR] Dependency installation failed. Check network and retry.
        pause
        exit /b 1
    )
)

echo [2/2] Starting HuiMou Cognition ...
".venv\Scripts\python.exe" run.py %*
pause
