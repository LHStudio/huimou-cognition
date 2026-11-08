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
import contextlib
import ctypes
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import webbrowser

ROOT = os.path.dirname(os.path.abspath(__file__))
LOG_PATH = os.path.join(ROOT, "logs", "app-server.log")
PROFILE_DIR = os.path.join(os.environ.get("LocalAppData", ROOT),
                           "huimou-cognition", "app-profile")
WINDOW_TITLE = "慧眸认知 · 智能学习状态感知系统"
ICO_PATH = os.path.join(ROOT, "static", "img", "favicon.ico")
# CREATE_NO_WINDOW：pythonw 下拉起的控制台子进程（powershell/taskkill/netstat）
# 会新建可见 CMD 窗口，必须逐个显式压制，否则启动/关闭时会闪黑框
_NOWIN = 0x08000000 if sys.platform == "win32" else 0
# 服务启用 LAN 鉴权时的令牌（main 启动时写入）。桌面启动器、服务进程、
# 浏览器窗口、悬浮窗是四条独立 HTTP 通路：token 模式下探活/首访/轮询
# 都必须携带它，否则 401 会让启动器误判「服务未就绪」而杀进程。
_STATE = {"token": ""}


def _token_suffix():
    """拼在完整 URL 末尾的 ?token= 后缀（无令牌时为空串）。"""
    tok = _STATE["token"]
    return "?token=" + urllib.parse.quote(tok) if tok else ""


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
    with contextlib.suppress(Exception):
        print(msg, flush=True)


def _alert(title, message):
    """无控制台（pythonw）运行时的报错兜底：Windows 弹系统消息框。"""
    _log("[%s] %s" % (title, message))
    if sys.platform == "win32":
        with contextlib.suppress(Exception):
            ctypes.windll.user32.MessageBoxW(None, message, title, 0x10)


def _server_ready(url, timeout_s=45.0):
    """轮询健康检查直到服务就绪（0.12s 间隔：服务就绪后尽快开窗）。"""
    deadline = time.time() + timeout_s
    health = url.rstrip("/") + "/api/health" + _token_suffix()
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(health, timeout=2) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            time.sleep(0.12)
    return False


def _stop_server(proc):
    """停止后台服务（Windows 用 taskkill 连带子进程树）。"""
    if proc is None or proc.poll() is not None:
        return
    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                           capture_output=True, timeout=30, creationflags=_NOWIN)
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
    with contextlib.suppress(Exception):
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                       capture_output=True, timeout=30, creationflags=_NOWIN)


def _app_status(url):
    """读取应用在场状态：{ws_clients, ping_age_s}；不可达返回 None。"""
    try:
        req_url = url.rstrip("/") + "/api/app-status" + _token_suffix()
        with urllib.request.urlopen(req_url, timeout=2) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception:
        return None


# ----------------------------------------------------------------------
# 原生窗口（pywebview / WebView2）：不是浏览器进程，任务栏独立图标，
# 观感与 DeepSeek 等桌面版一致（底层同样用系统 WebView 渲染 Web 页面）。
# ----------------------------------------------------------------------
def _run_native_window(url):
    """用 pywebview 打开原生应用窗口，阻塞至窗口关闭。

    返回 True=窗口正常打开并已关闭；False=pywebview 不可用/初始化失败
    （调用方回退 Edge/Chrome --app 方案）。
    """
    try:
        import webview
    except Exception as exc:
        _log("pywebview 不可用（%s），回退浏览器窗口" % exc)
        return False
    webview.create_window(WINDOW_TITLE, url, width=1480, height=960,
                          min_size=(1100, 700), background_color="#09090b")
    # WebView2 创建窗口是异步的：另起线程等窗口句柄出现后设置任务栏/标题栏图标
    threading.Thread(target=_set_window_icon, daemon=True).start()
    try:
        webview.start(gui="edgechromium")
        return True
    except Exception as exc:
        _log("原生窗口启动失败（%s），回退浏览器窗口" % exc)
        return False


def _set_window_icon(timeout_s=15.0):
    """按窗口标题找到原生窗口句柄，把 favicon.ico 设为其图标（任务栏观感）。"""
    if sys.platform != "win32" or not os.path.isfile(ICO_PATH):
        return
    try:
        import ctypes
        user32 = ctypes.windll.user32
        IMAGE_ICON, LR_LOADFROMFILE = 1, 0x10
        WM_SETICON = 0x80
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            hwnd = user32.FindWindowW(None, WINDOW_TITLE)
            if hwnd:
                big = user32.LoadImageW(None, ICO_PATH, IMAGE_ICON, 32, 32, LR_LOADFROMFILE)
                small = user32.LoadImageW(None, ICO_PATH, IMAGE_ICON, 16, 16, LR_LOADFROMFILE)
                if big:
                    user32.SendMessageW(hwnd, WM_SETICON, 1, big)    # ICON_BIG
                if small:
                    user32.SendMessageW(hwnd, WM_SETICON, 0, small)  # ICON_SMALL
                return
            time.sleep(0.1)
    except Exception:
        pass


def _floating_watcher(url, state):
    """按「文件真值」每 ~1 秒幂等对账悬浮窗的显示/隐藏。

    v1.15.1 成熟方案：整个进程只创建**一个常驻 Tk root**（唯一 Tk 线程跑
    mainloop），开关只做 withdraw()/deiconify()，命令经线程安全队列在 Tk 线程
    内执行，**绝不 destroy 后跨线程重建 tk.Tk()** —— 这正是历史「关闭→再打开
    直接闪退 / image pyimageN doesn't exist」的根因。

    对账模型：desired = settings.json 里的 floating；commanded = watcher 上一次
    已下发的显隐命令。二者不一致才 post_visible（幂等），_set_visible 另有第二层
    幂等保护。窗口右键退出/意外消失会自己把 floating:false 落盘（app_settings 已
    改文件权威），下一轮即被读到，主页面按钮与设置页开关 2s 内同步。

    state: {"widget": FloatingWidget|None, "ever_started": bool,
            "shown": bool, "restarts": int, "opener": callable}
    """
    try:
        sys.path.insert(0, ROOT)
        from backend import app_settings
        from backend.floating import FloatingWidget
    except Exception as exc:
        _log("悬浮窗模块不可用: %s" % exc)
        return

    MAX_RESTARTS = 2   # 崩溃兜底的重建上限；正常开关永远走不到重建分支

    def _write_off():
        with contextlib.suppress(Exception):
            app_settings.update_settings({"floating": False})

    def _spawn():
        w = FloatingWidget(url, opener=state.get("opener"), token=state.get("token", ""))

        def _run_widget(w=w):
            try:
                w.run()
            except Exception as exc:
                _log("悬浮窗线程异常: %s" % exc)
            finally:
                # Tk 线程彻底退出（进程结束/崩溃）：清理登记并写回关闭真值。
                # 正常的「关闭开关」只 withdraw，不会走到这里。
                with contextlib.suppress(Exception):
                    w.root.destroy()
                state["widget"] = None
                state["shown"] = False
                _write_off()

        state["widget"] = w
        state["shown"] = False
        state["ever_started"] = True
        threading.Thread(target=_run_widget, name="huimou-floating",
                         daemon=True).start()
        _log("悬浮窗常驻线程已启动")

    while True:
        try:
            desired = bool(app_settings.get_settings().get("floating"))
        except Exception:
            desired = False
        w = state.get("widget")

        # 卡死兜底：Tk 线程若停止泵 _drain_queue（mainloop 未退出但已僵住），
        # 心跳超过 15s 不更新就写回关闭真值，让前端按钮如实同步为「关」。
        # 隐藏时 mainloop 仍在处理 after()，心跳照常更新，不会误判。
        if desired and w is not None and time.time() - w.last_beat() > 15.0:
            _log("悬浮窗线程无响应：写回关闭状态")
            _write_off()

        # w 变 None 只可能是 Tk mainloop 真正退出（_run_widget 的 finally 已
        # 写回 floating:false）。正常开关只是 withdraw，线程恒活、永不重建 root。
        if desired and w is None:
            if state.get("restarts", 0) < MAX_RESTARTS:
                state["restarts"] = state.get("restarts", 0) + 1
                try:
                    _spawn()
                    w = state.get("widget")
                except Exception as exc:
                    _log("悬浮窗启动失败: %s" % exc)
                    _write_off()
            else:
                _write_off()

        # 幂等对账：desired 与「最近一次已下发的显隐命令」不一致才入队。
        # 用 watcher 自己的 commanded 态而非 widget.is_shown()（后者由 Tk 线程
        # 异步更新，会有一轮延迟导致重复下发）；_set_visible 另有一层幂等保护。
        commanded = bool(state.get("shown"))
        if w is not None and desired != commanded:
            w.post_visible(desired)
            state["shown"] = desired
            _log("悬浮窗%s" % ("已显示" if desired else "已隐藏"))

        time.sleep(1.0)


def _focus_native_window():
    """把 pywebview 主窗口调回前台（最小化则先还原）——悬浮窗"双击回桌面端"。"""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        user32 = ctypes.windll.user32
        SW_RESTORE = 9
        hwnd = user32.FindWindowW(None, WINDOW_TITLE)
        if not hwnd:
            return False
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, SW_RESTORE)
        user32.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False


def _open_main_window(url):
    """悬浮窗「回主界面」：Edge/Chrome --app 窗口（同配置目录会聚焦已开窗口）。"""
    browser = find_app_browser()
    if browser is None:
        webbrowser.open(url)
        return
    try:
        os.makedirs(PROFILE_DIR, exist_ok=True)
        subprocess.Popen([browser, "--app=%s" % url,
                          "--user-data-dir=%s" % PROFILE_DIR,
                          "--window-size=1480,960",
                          "--no-first-run", "--no-default-browser-check"])
    except Exception:
        webbrowser.open(url)


def _watch_until_closed(url, proc, win=None):
    """看护应用窗口直到真正无人使用：以静默 WS 连接 + 页面心跳为准。

    浏览器进程退出不可作为判据（可能只是转交给已存在的同配置进程）；
    每个打开的页面都持有一条静默 WS（关窗即断、最小化不断），辅以
    3 秒一次的 beacon 兜底。

    关闭速度：轮询 1s；页面加载完成（出现过首次心跳）后宽限期 4s，且
    窗口进程已退出 + 心跳已停 2.5 秒即立刻收尾——常规「关窗即退」约
    3 秒完成（旧版最长 8s 宽限 + 2s 轮询 ≈ 10 秒）。首次心跳出现前
    （窗口尚未加载完成/转交托管冷启动）用 12s 宽限期，避免误杀。
    返回是否检测到「窗口被同配置残留进程转交托管」（决定收尾清理方式）。
    """
    last_alive = time.time()
    ever_alive = False
    win_dead_since = None
    delegated = False
    while True:
        if win is not None and win.poll() is not None:
            if win_dead_since is None:
                win_dead_since = time.time()
        else:
            win_dead_since = None
        st = _app_status(url)
        if st is not None:
            ws = int(st.get("ws_clients") or 0)
            age = st.get("ping_age_s")
            if ws > 0 or (age is not None and float(age) < 5.0):
                last_alive = time.time()
                ever_alive = True
        idle = time.time() - last_alive
        if idle > (4.0 if ever_alive else 12.0):
            break
        if ever_alive and win_dead_since is not None and idle >= 2.5:
            break   # 窗口进程已退出且心跳已停：不必等满宽限期
        # 转交托管判定：win 进程已退出 ≥3 秒但页面心跳仍在流（窗口实际
        # 由同配置残留进程托管）。要求 ≥3 秒以避免「正常关闭窗口」时
        # 心跳尚未过期的窗口期被误判。
        if (win_dead_since is not None and time.time() - win_dead_since >= 3.0
                and idle < 2.0):
            delegated = True
        time.sleep(1.0)
    _stop_server(proc)
    return delegated


def _install_shortcut():
    """在桌面创建「慧眸认知」快捷方式（目标 = 项目内的 慧眸认知.pyw 启动程序）。

    项目里自带可双击的 慧眸认知.pyw（无控制台），用户也可以直接右键它
    「发送到 → 桌面快捷方式」；本函数等价于替用户生成同样的快捷方式（带图标）。
    通过临时 UTF-8 BOM 的 PowerShell 脚本创建 .lnk，避免命令行中文编码问题。
    返回 (成功?, lnk 路径或错误信息)。
    """
    if sys.platform != "win32":
        return False, "仅支持 Windows"
    pyw = os.path.join(ROOT, "慧眸认知.pyw")
    if os.path.isfile(pyw):
        target, arguments = pyw, ""            # .pyw 关联 pythonw，双击无 CMD
    else:
        pythonw = os.path.join(ROOT, ".venv", "Scripts", "pythonw.exe")
        if not os.path.isfile(pythonw):
            pythonw = sys.executable
        target = pythonw
        arguments = '"%s"' % os.path.join(ROOT, "run_app.py")
    ico = os.path.join(ROOT, "static", "img", "favicon.ico")
    desktop = os.path.join(os.path.expanduser("~"), "Desktop")
    try:
        # 桌面可能被 OneDrive 重定向，以系统口径为准
        r = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             "[Environment]::GetFolderPath('Desktop')"],
            capture_output=True, timeout=15, creationflags=_NOWIN)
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
        "$lnk.Arguments = '%s'\n"
        "$lnk.WorkingDirectory = '%s'\n"
        "$lnk.IconLocation = '%s,0'\n"
        "$lnk.Description = '慧眸认知 · 智能学习状态感知系统'\n"
        "$lnk.WindowStyle = 1\n"
        "$lnk.Save()\n" % (lnk_path, target, arguments.replace("'", "''"), ROOT, ico)
    )
    ps_file = os.path.join(ROOT, "logs", "make_shortcut.ps1")
    try:
        os.makedirs(os.path.dirname(ps_file), exist_ok=True)
        with open(ps_file, "w", encoding="utf-8-sig") as f:
            f.write(ps)
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive",
                        "-ExecutionPolicy", "Bypass", "-File", ps_file],
                       capture_output=True, timeout=30, creationflags=_NOWIN)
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
    parser.add_argument("--browser", action="store_true",
                        help="强制使用 Edge/Chrome App 窗口（默认优先 pywebview 原生窗口）")
    parser.add_argument("--floating", action="store_true",
                        help="同时打开桌面悬浮窗（置顶小球，实时显示分数；设置页可持久开启）")
    parser.add_argument("--no-window", action="store_true",
                        help="只启动服务不打开应用窗口（调试用）")
    parser.add_argument("--token", type=str, default="",
                        help="LAN 访问令牌（等价于 HM_LAN_TOKEN）：设置后探活/窗口/悬浮窗自动携带")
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
    # 服务可由 --token 或 HM_LAN_TOKEN 环境变量启用鉴权；启动器必须拿到同一个令牌，
    # 否则所有内部探活与页面首访都会 401（token 模式下的历史启动回归）。
    _STATE["token"] = (args.token or os.environ.get("HM_LAN_TOKEN", "")).strip()
    # 浏览器首访用 ?token= 让服务端种下同源 cookie（页面内 /ws 握手靠 cookie）；
    # 内部探活则在 _server_ready/_app_status 各自拼路径时补后缀，二者分开。
    page_url = url + _token_suffix()

    # 清理上一轮异常退出留下的僵尸应用窗口（避免 msedge 转交后立即退出）。
    # CIM 查询本身要 1-3 秒：放到后台线程与服务启动并行，不挡开窗关键路径；
    # 即使扫描未完成时发生窗口转交，在场心跳看护也能正确处理该情况。
    threading.Thread(target=_close_app_windows, daemon=True).start()

    # ---- 1) 后台静默启动本地服务 ----
    # --restart 默认开启：上次闪退/强杀遗留的旧实例占着端口时自动清理
    cmd = [sys.executable, os.path.join(ROOT, "run.py"),
           "--no-browser", "--restart",
           "--host", str(args.host), "--port", str(args.port)]
    if args.demo:
        cmd += ["--demo", "--demo-speed", str(args.demo_speed)]
    cmd += ["--camera", str(args.camera)]
    if _STATE["token"]:
        # 显式透传：pythonw 双击场景下环境变量可能缺失，--token 保证服务与
        # 启动器用同一个令牌，避免服务启用鉴权而启动器探活不带令牌。
        cmd += ["--token", _STATE["token"]]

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

    # 悬浮窗监视线程：读设置页开关（顶栏「悬浮窗」按钮 / 设置页修改后秒级生效，
    # --floating 等效于把开关持久打开）。原生窗口、浏览器回退与 --no-window 下都可用。
    if args.floating:
        try:
            sys.path.insert(0, ROOT)
            from backend import app_settings
            app_settings.update_settings({"floating": True})
        except Exception:
            pass
    floating_state = {"native": False,
                      "token": _STATE["token"]}   # token：悬浮窗 httpx 请求携带

    def _opener():
        # 悬浮窗"回主界面"：原生窗口模式聚焦已有桌面端窗口（不开浏览器）；
        # 找不到窗口（尚未创建/异常）或浏览器回退模式才用 Edge/Chrome app 窗口
        if floating_state.get("native") and _focus_native_window():
            return
        _open_main_window(page_url)

    floating_state["opener"] = _opener
    threading.Thread(target=_floating_watcher, args=(url, floating_state),
                     name="huimou-floating-watch", daemon=True).start()

    # ---- 2) 打开应用窗口 ----
    if args.no_window:
        _log("--no-window：服务保持运行，Ctrl+C / 结束进程可停止。")
        try:
            proc.wait()
        except KeyboardInterrupt:
            _stop_server(proc)
        return 0

    # 优先原生窗口（pywebview / WebView2：独立进程与任务栏图标，非浏览器）
    if not args.browser:
        floating_state["native"] = True
        opened = _run_native_window(page_url)
        if not opened:
            floating_state["native"] = False
        if opened:
            _stop_server(proc)
            if floating_state.get("ever_started"):
                # 悬浮窗可能代开过 Edge 主窗口：收尾时清理（仅此路径需要扫描）
                _close_app_windows()
            return 0
        # pywebview 不可用 → 继续走下方 Edge/Chrome --app 回退

    # ---- 回退：Edge / Chrome 的 App 模式（--app 独立窗口 + 心跳看护）----
    browser = find_app_browser()
    if browser is not None:
        os.makedirs(PROFILE_DIR, exist_ok=True)
        app_cmd = [browser,
                   "--app=%s" % page_url,
                   "--user-data-dir=%s" % PROFILE_DIR,
                   "--window-size=1480,960",
                   "--no-first-run", "--no-default-browser-check"]
        try:
            win = subprocess.Popen(app_cmd)
        except Exception as exc:
            _log("打开应用窗口失败，回退浏览器页面: %s" % exc)
            win = None
            webbrowser.open(page_url)
    else:
        _alert("慧眸认知",
               "未检测到 Edge / Chrome，将以普通浏览器页面打开（功能不受影响）。")
        win = None
        webbrowser.open(page_url)

    # ---- 3) 看护到应用窗口真正关闭（页面心跳/WS 在场判断）----
    delegated = False
    try:
        delegated = _watch_until_closed(url, proc, win)
    except KeyboardInterrupt:
        delegated = True   # Ctrl+C 中断：保守起见按需做完整清理
    finally:
        _stop_server(proc)
        if delegated:
            # 窗口由同配置残留进程托管：只有全量 CIM 扫描能找到并结束它（慢，~1-3s）
            _close_app_windows()
        elif win is not None and win.poll() is None:
            # 常规路径：直接结束自己拉起的窗口进程，不再做全量扫描拖慢退出
            try:
                if sys.platform == "win32":
                    subprocess.run(["taskkill", "/PID", str(win.pid), "/T", "/F"],
                                   capture_output=True, timeout=10, creationflags=_NOWIN)
                else:
                    win.terminate()
            except Exception:
                pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
