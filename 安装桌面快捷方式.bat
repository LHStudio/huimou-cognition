@echo off
rem 慧眸认知 - 在桌面创建应用快捷方式（双击即用，带应用图标，无命令行窗口）
chcp 65001 >nul
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
    echo [错误] 未找到虚拟环境 .venv，请先双击 start.bat 完成安装。
    pause
    exit /b 1
)
".venv\Scripts\python.exe" "run_app.py" --install-shortcut
pause
