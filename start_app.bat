@echo off
rem 慧眸认知 - 桌面应用一键启动（独立窗口，无浏览器地址栏；关闭窗口即退出）
rem 也可带参数：start_app.bat --demo   （演示模式，无需摄像头）
cd /d "%~dp0"
if not exist .venv\Scripts\pythonw.exe (
    echo [Error] 未找到虚拟环境 .venv，请先双击 start.bat 完成安装。
    pause
    exit /b 1
)
start "" ".venv\Scripts\pythonw.exe" "run_app.py" %*
