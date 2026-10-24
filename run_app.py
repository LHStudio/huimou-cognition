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
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
import webbrowser

ROOT = os.path.dirname(os.path.abspath(__file__))
LOG_PATH = os.path.join(ROOT, "logs", "app-server.log")
PROFILE_DIR = os.path.join(os.environ.get("LocalAppData", ROOT),
                           "huimou-cognition", "app-profile")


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
def _ensure_streams():
    """pythonw（无控制台）下 sys.stdout/stderr 为 None，print() 会直接抛
    AttributeError 把启动器杀掉（表现为双击后闪退）——重定向到日志文件。"""
    if sys.stdout is None or sys.stderr is None:
        try:
            os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
            f = open(LOG_PATH, "ab", buffering=0)
            sys.stdout = sys.stdout or f
            sys.stderr = sys.stderr or f
        except Exception:
            pass


def _log(msg):
    try:
        print(msg, flush=True)
    except Exception:
        pass


def _alert(title, message):
    """无控制台（pythonw）运行时的报错兜底：Windows 弹系统消息框。"""
    _log("[%s] %s" % (title, message))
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
    """停止后台服务（Windows 用 taskkill 连带子进程树）。"""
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


def _close_app_windows():
    """结束占用本应用独立配置目录的浏览器进程（僵尸窗口/后台残留）。

    上一轮异常退出可能留下挂着旧配置目录的 Edge 进程：新启动的 msedge
    会把窗口转交给它后立即退出，导致启动器误以为窗口已关闭而杀掉服务。
    """
    if sys.platform != "win32" or not os.path.isdir(PROFILE_DIR):
        return
    ps = (
        "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*%s*' } | "
        "ForEach-Object { taskkill /PID $_.ProcessId /T /F }" % PROFILE_DIR.replace("\\", "*")
    )
    try:
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                       capture_output=True, timeout=30)
    except Exception:
        pass


def _app_status(url):
    """读取应用在场状态：{ws_clients, ping_age_s}；不可达返回 None。"""
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/api/app-status", timeout=2) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception:
        return None


def _watch_until_closed(url, proc, win=None, no_life_timeout=8.0):
    """看护应用窗口直到真正无人使用：以静默 WS 连接 + 页面心跳为准。

    浏览器进程退出不可作为判据（可能只是转交给已存在的同配置进程）；
    每个打开的页面都持有一条静默 WS（关窗即断、最小化不断），辅以
    3 秒一次的 beacon 兜底——两者都消失超过宽限期才停止后台服务。
    """
    last_alive = time.time()
    while True:
        if win is not None and win.poll() is not None:
            win = None   # 进程退出≠窗口关闭，继续看心跳
        st = _app_status(url)
        if st is not None:
            ws = int(st.get("ws_clients") or 0)
            age = st.get("ping_age_s")
            if ws > 0 or (age is not None and float(age) < 5.0):
                last_alive = time.time()
        if time.time() - last_alive > no_life_timeout:
            break
        time.sleep(2.0)
    _stop_server(proc)


def _install_shortcut():
    """在桌面创建「慧眸认知」快捷方式（图标 = 应用 ICO，目标 = pythonw run_app.py）。

    通过临时 UTF-8 BOM 的 PowerShell 脚本创建 .lnk，避免命令行中文编码问题。
    返回 (成功?, lnk 路径或错误信息)。
    """
    if sys.platform != "win32":
        return False, "仅支持 Windows"
    pythonw = os.path.join(ROOT, ".venv", "Scripts", "pythonw.exe")
    if not os.path.isfile(pythonw):
        pythonw = sys.executable
    ico = os.path.join(ROOT, "static", "img", "favicon.ico")
    desktop = os.path.join(os.path.expanduser("~"), "Desktop")
    try:
        # 桌面可能被 OneDrive 重定向，以系统口径为准
        r = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             "[Environment]::GetFolderPath('Desktop')"],
            capture_output=True, timeout=15)
        d = r.stdout.decode("utf-8", "ignore").strip()
        if d and os.path.isdir(d):
            desktop = d
    except Exception:
        pass
    lnk_path = os.path.join(desktop, "慧眸认知.lnk")
    ps = (
        "$ws = New-Object -ComObject WScript.Shell\n"
        "$lnk = $ws.CreateShortcut('%s')\n"
        "$lnk.TargetPath = '%s'\n"
        "$lnk.Arguments = '\"%s\"'\n"
        "$lnk.WorkingDirectory = '%s'\n"
        "$lnk.IconLocation = '%s,0'\n"
        "$lnk.Description = '慧眸认知 · 智能学习状态感知系统'\n"
        "$lnk.WindowStyle = 1\n"
        "$lnk.Save()\n" % (lnk_path, pythonw, os.path.join(ROOT, "run_app.py"), ROOT, ico)
    )
    ps_file = os.path.join(ROOT, "logs", "make_shortcut.ps1")
    try:
        os.makedirs(os.path.dirname(ps_file), exist_ok=True)
        with open(ps_file, "w", encoding="utf-8-sig") as f:
            f.write(ps)
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive",
                        "-ExecutionPolicy", "Bypass", "-File", ps_file],
                       capture_output=True, timeout=30)
        os.remove(ps_file)
    except Exception as exc:
        return False, str(exc)
    if os.path.isfile(lnk_path):
        return True, lnk_path
    return False, "快捷方式未生成（PowerShell 可能被策略限制）"


def main():
    parser = argparse.ArgumentParser(description="慧眸认知 · 桌面应用启动器")
    parser.add_argument("--demo", action="store_true", help="演示模式（无需摄像头）")
    parser.add_argument("--demo-speed", type=float, default=1.0)
    parser.add_argument("--camera", type=int, default=0)
    parser.add_argument("--host", type=str, default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8012)
    parser.add_argument("--restart", action="store_true",
                        help="端口被旧实例占用时自动停止后重启（应用模式默认已启用）")
    parser.add_argument("--no-window", action="store_true",
                        help="只启动服务不打开应用窗口（调试用）")
    parser.add_argument("--install-shortcut", action="store_true",
                        help="在桌面创建「慧眸认知」快捷方式后退出")
    args = parser.parse_args()

    _ensure_streams()
    os.makedirs(os.path.join(ROOT, "logs"), exist_ok=True)

    if args.install_shortcut:
        ok, info = _install_shortcut()
        if ok:
            _log("已创建桌面快捷方式: %s" % info)
            _alert("慧眸认知", "已创建桌面快捷方式「慧眸认知」。\n双击即可像应用一样打开，"
                             "关闭窗口自动退出。")
        else:
            _log("快捷方式创建失败: %s" % info)
            _alert("慧眸认知 · 失败", "快捷方式创建失败：%s" % info)
        return 0 if ok else 1

    url = "http://%s:%d" % (args.host, args.port)

    # 清理上一轮异常退出留下的僵尸应用窗口（避免 msedge 转交后立即退出）
    _close_app_windows()

    # ---- 1) 后台静默启动本地服务 ----
    # --restart 默认开启：上次闪退/强杀遗留的旧实例占着端口时自动清理
    cmd = [sys.executable, os.path.join(ROOT, "run.py"),
           "--no-browser", "--restart",
           "--host", str(args.host), "--port", str(args.port)]
    if args.demo:
        cmd += ["--demo", "--demo-speed", str(args.demo_speed)]
    cmd += ["--camera", str(args.camera)]

    flags = 0x08000000 if sys.platform == "win32" else 0   # CREATE_NO_WINDOW
    log = open(LOG_PATH, "ab")
    try:
        proc = subprocess.Popen(cmd, cwd=ROOT, stdout=log, stderr=log,
                                creationflags=flags)
    except Exception as exc:
        _alert("慧眸认知 · 启动失败", "无法启动后台服务：%s" % exc)
        return 1

    if not _server_ready(url) or proc.poll() is not None:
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
    _log("慧眸认知服务已就绪: %s" % url)

    # ---- 2) 打开应用窗口（--app 模式：无地址栏/标签页） ----
    if args.no_window:
        _log("--no-window：服务保持运行，Ctrl+C / 结束进程可停止。")
        try:
            proc.wait()
        except KeyboardInterrupt:
            _stop_server(proc)
        return 0

    browser = find_app_browser()
    if browser is not None:
        os.makedirs(PROFILE_DIR, exist_ok=True)
        app_cmd = [browser,
                   "--app=%s" % url,
                   "--user-data-dir=%s" % PROFILE_DIR,
                   "--window-size=1480,960",
                   "--no-first-run", "--no-default-browser-check"]
        try:
            win = subprocess.Popen(app_cmd)
        except Exception as exc:
            _log("打开应用窗口失败，回退浏览器页面: %s" % exc)
            win = None
            webbrowser.open(url)
    else:
        _alert("慧眸认知",
               "未检测到 Edge / Chrome，将以普通浏览器页面打开（功能不受影响）。")
        win = None
        webbrowser.open(url)

    # ---- 3) 看护到应用窗口真正关闭（页面心跳/WS 在场判断）----
    try:
        _watch_until_closed(url, proc, win)
    except KeyboardInterrupt:
        pass
    finally:
        _stop_server(proc)
        _close_app_windows()
    return 0


if __name__ == "__main__":
    sys.exit(main())
