# -*- coding: utf-8 -*-
"""慧眸认知 - 桌面应用启动器

以「应用程序」的方式打开仪表盘：独立窗口、无浏览器地址栏/标签页，
关闭窗口即自动退出并停止后台服务（类似 DeepSeek 桌面版的体验）。

实现方式：后台静默启动本地服务（run.py），再用 Edge / Chrome 的
App 模式（--app=URL + 独立用户数据目录）打开独立应用窗口。

用法：
    python run_app.py                # 摄像头模式桌面应用
    python run_app.py --demo         # 演示模式桌面应用（无摄像头）
    python run_app.py --no-window    # 只起服务不开窗口（调试用）
    start_app.bat                    # 双击启动（零控制台窗口）
"""
import argparse
import ctypes
import os
import shutil
import subprocess
import sys
import time
import urllib.request
import webbrowser

ROOT = os.path.dirname(os.path.abspath(__file__))
LOG_PATH = os.path.join(ROOT, "logs", "app-server.log")


# ----------------------------------------------------------------------
# 浏览器定位：Edge 优先（Win10/11 必装），其次 Chrome
# ----------------------------------------------------------------------
def _browser_candidates():
    if sys.platform == "win32":
        # {浏览器目录名: 可执行名}：Edge 为 Win10/11 标配，优先
        by_name = {"Microsoft\\Edge": "msedge.exe", "Google\\Chrome": "chrome.exe"}
        prefixes = [
            os.environ.get("ProgramFiles(x86)", ""),
            os.environ.get("ProgramFiles", ""),
            os.environ.get("LocalAppData", ""),
        ]
        out = []
        for sub, exe in by_name.items():
            for pre in prefixes:
                if pre:
                    out.append(os.path.join(pre, sub, "Application", exe))
            which = shutil.which(exe)
            if which:
                out.append(which)
        return out
    return [shutil.which(n) for n in
            ("microsoft-edge", "msedge", "google-chrome", "chromium", "chromium-browser")
            if shutil.which(n)]


def find_app_browser():
    """返回可用于 --app 模式的浏览器可执行文件路径（找不到返回 None）。"""
    for p in _browser_candidates():
        if p and os.path.isfile(p):
            return p
    return None


# ----------------------------------------------------------------------
def _alert(title, message):
    """无控制台（pythonw）运行时的报错兜底：Windows 弹系统消息框。"""
    print("[%s] %s" % (title, message))
    if sys.platform == "win32":
        try:
            ctypes.windll.user32.MessageBoxW(None, message, title, 0x10)
        except Exception:
            pass


def _server_ready(url, timeout_s=45.0):
    """轮询健康检查直到服务就绪。"""
    deadline = time.time() + timeout_s
    health = url.rstrip("/") + "/api/health"
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(health, timeout=2) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            time.sleep(0.3)
    return False


def _stop_server(proc):
    """关闭窗口后停掉后台服务（Windows 用 taskkill 连带子进程树）。"""
    if proc is None or proc.poll() is not None:
        return
    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                           capture_output=True, timeout=30)
        else:
            proc.terminate()
            proc.wait(timeout=10)
    except Exception:
        pass


def main():
    parser = argparse.ArgumentParser(description="慧眸认知 · 桌面应用启动器")
    parser.add_argument("--demo", action="store_true", help="演示模式（无需摄像头）")
    parser.add_argument("--demo-speed", type=float, default=1.0)
    parser.add_argument("--camera", type=int, default=0)
    parser.add_argument("--host", type=str, default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8012)
    parser.add_argument("--restart", action="store_true",
                        help="端口被旧实例占用时自动停止后重启")
    parser.add_argument("--no-window", action="store_true",
                        help="只启动服务不打开应用窗口（调试用）")
    args = parser.parse_args()

    os.makedirs(os.path.join(ROOT, "logs"), exist_ok=True)
    url = "http://%s:%d" % (args.host, args.port)

    # ---- 1) 后台静默启动本地服务 ----
    cmd = [sys.executable, os.path.join(ROOT, "run.py"),
           "--no-browser", "--host", str(args.host), "--port", str(args.port)]
    if args.demo:
        cmd += ["--demo", "--demo-speed", str(args.demo_speed)]
    cmd += ["--camera", str(args.camera)]
    if args.restart:
        cmd.append("--restart")

    flags = 0x08000000 if sys.platform == "win32" else 0   # CREATE_NO_WINDOW
    log = open(LOG_PATH, "ab")
    try:
        proc = subprocess.Popen(cmd, cwd=ROOT, stdout=log, stderr=log,
                                creationflags=flags)
    except Exception as exc:
        _alert("慧眸认知 · 启动失败", "无法启动后台服务：%s" % exc)
        return 1

    if not _server_ready(url):
        tail = ""
        try:
            with open(LOG_PATH, "rb") as f:
                tail = f.read()[-1200:].decode("utf-8", "ignore")
        except Exception:
            pass
        _stop_server(proc)
        _alert("慧眸认知 · 启动失败",
               "后台服务未能就绪（%s）。\n详见日志 logs/app-server.log\n\n%s"
               % (url, tail))
        return 1
    print("慧眸认知服务已就绪: %s" % url)

    # ---- 2) 打开应用窗口（--app 模式：无地址栏/标签页） ----
    if args.no_window:
        print("--no-window：服务保持运行，按 Ctrl+C 停止。")
        try:
            proc.wait()
        except KeyboardInterrupt:
            _stop_server(proc)
        return 0

    browser = find_app_browser()
    if browser is None:
        # 找不到 Edge/Chrome：回退普通浏览器页（保留可用性）
        _alert("慧眸认知",
               "未检测到 Edge / Chrome，将以普通浏览器页面打开（功能不受影响）。")
        webbrowser.open(url)
        try:
            proc.wait()
        except KeyboardInterrupt:
            _stop_server(proc)
        return 0

    # 独立用户数据目录：保证窗口进程独立于用户正在用的浏览器会话，
    # 且「关闭窗口 == 退出应用」的生命周期可以被子进程 wait() 感知
    profile = os.path.join(os.environ.get("LocalAppData", ROOT),
                           "huimou-cognition", "app-profile")
    os.makedirs(profile, exist_ok=True)
    app_cmd = [browser,
               "--app=%s" % url,
               "--user-data-dir=%s" % profile,
               "--window-size=1480,960",
               "--no-first-run", "--no-default-browser-check"]
    try:
        win = subprocess.Popen(app_cmd)
    except Exception as exc:
        _alert("慧眸认知", "打开应用窗口失败：%s\n将以浏览器页面打开。" % exc)
        webbrowser.open(url)
        try:
            proc.wait()
        except KeyboardInterrupt:
            _stop_server(proc)
        return 0

    # ---- 3) 应用窗口关闭 => 停止后台服务并退出 ----
    try:
        win.wait()
    except KeyboardInterrupt:
        pass
    finally:
        _stop_server(proc)
    return 0


if __name__ == "__main__":
    sys.exit(main())
