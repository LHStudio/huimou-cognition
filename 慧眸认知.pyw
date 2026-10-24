# -*- coding: utf-8 -*-
"""慧眸认知 · 双击启动入口（.pyw = Python 官方的"无控制台程序"文件类型）。

双击本文件即以桌面应用方式打开（无 CMD 窗口）；也可以右键本文件
「发送到 → 桌面快捷方式」，之后桌面图标双击等效——项目内自带启动程序，
不再依赖任何 BAT 脚本去创建快捷方式。

本文件只做一件事：用项目虚拟环境里的 pythonw 拉起 run_app.py
（只用标准库，因此在任何 Python 环境下都能完成引导）。
"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
os.chdir(ROOT)

pythonw = os.path.join(ROOT, ".venv", "Scripts", "pythonw.exe")
target = os.path.join(ROOT, "run_app.py")
if not os.path.isfile(target):          # 极端情况兜底：直接跑服务入口
    target = os.path.join(ROOT, "run.py")

interpreter = pythonw if os.path.isfile(pythonw) else sys.executable
CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
try:
    subprocess.Popen([interpreter, target] + sys.argv[1:], cwd=ROOT,
                     creationflags=CREATE_NO_WINDOW)
except Exception:
    # Popen 失败（如关联解释器异常）时退回 os.startfile 直接打开
    os.startfile(target)    # noqa: S606
