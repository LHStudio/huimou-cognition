"""桌面活动监控：通过前台窗口判断"在学习还是在干别的"。

原理：轮询前台窗口标题 + 进程名 + 系统空闲时间，按 config 中的
关键词/应用名单分类为 study（学习）/ fun（娱乐）/ neutral（中性）/ idle（挂机）。

隐私说明：只读取窗口标题与进程名，不截屏、不记录内容、不上传网络；
非 Windows 平台自动降级为不可用（返回 None）。
"""
import ctypes
import ctypes.wintypes as wt
import threading
import time
from collections import deque
from pathlib import Path

CATEGORY_LABELS = {
    "study": "学习应用",
    "fun": "娱乐应用",
    "neutral": "其他应用",
    "idle": "挂机/离开",
    "unknown": "未知",
}

_user32 = None
_kernel32 = None
_API_READY = False


class _LASTINPUTINFO(ctypes.Structure):
    """GetLastInputInfo 入参结构；dwTime 与 GetTickCount 同为 32 位毫秒 tick。"""
    _fields_ = [("cbSize", wt.UINT), ("dwTime", wt.DWORD)]


def platform_supported():
    return hasattr(ctypes, "windll")


def _init_win():
    """惰性加载 Win32 库并声明全部 argtypes/restype。

    不声明时 ctypes 默认把返回值当 c_int、把句柄当 int：64 位进程的 HWND/HANDLE
    会被截断到低 32 位，OpenProcess/GetForegroundWindow 偶发失效。参照
    floating_win._load() 的样板，用基础 c_void_p 承载句柄。
    """
    global _user32, _kernel32, _API_READY
    if _API_READY or not platform_supported():
        return
    try:
        u = ctypes.windll.user32
        k = ctypes.windll.kernel32
        u.GetLastInputInfo.restype = wt.BOOL
        u.GetLastInputInfo.argtypes = [ctypes.POINTER(_LASTINPUTINFO)]
        k.GetTickCount.restype = wt.DWORD          # 32 位 tick，约 49.7 天回绕
        k.GetTickCount.argtypes = []
        u.GetForegroundWindow.restype = ctypes.c_void_p
        u.GetForegroundWindow.argtypes = []
        u.GetWindowTextLengthW.restype = ctypes.c_int
        u.GetWindowTextLengthW.argtypes = [ctypes.c_void_p]
        u.GetWindowTextW.restype = ctypes.c_int
        u.GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
        u.GetWindowThreadProcessId.restype = wt.DWORD
        u.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(wt.DWORD)]
        k.OpenProcess.restype = ctypes.c_void_p
        k.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
        k.QueryFullProcessImageNameW.restype = wt.BOOL
        k.QueryFullProcessImageNameW.argtypes = [ctypes.c_void_p, wt.DWORD,
                                                  ctypes.c_wchar_p, ctypes.POINTER(wt.DWORD)]
        k.CloseHandle.restype = wt.BOOL
        k.CloseHandle.argtypes = [ctypes.c_void_p]
        _user32, _kernel32, _API_READY = u, k, True
    except Exception:
        _user32, _kernel32 = None, None


def classify(title, app, cfg):
    """窗口标题 + 进程名 -> study / fun / neutral。规则可配置、可解释。"""
    t = (title or "").lower()
    a = (app or "").lower()

    def app_hit(k):
        # 空串防护：app 查询失败时 a 为 ""，""=="" 会把空进程名误判成 fun/study
        if not k:
            return False
        # 短名（如 et / wps / code）要求完全相等，长名用包含匹配，避免误伤
        return a == k if len(k) <= 4 else k in a

    for k in cfg.activity_fun_apps:
        if app_hit(k):
            return "fun"
    for k in cfg.activity_fun_keywords:
        if k and k in t:
            return "fun"
    for k in cfg.activity_study_apps:
        if app_hit(k):
            return "study"
    for k in cfg.activity_study_keywords:
        if k and k in t:
            return "study"
    return "neutral"


def idle_seconds():
    """系统无键盘/鼠标输入的时长（秒）；失败/平台不支持返回 None（区别于"刚有输入"的 0）。"""
    _init_win()
    if _user32 is None:
        return None
    try:
        lii = _LASTINPUTINFO()
        lii.cbSize = ctypes.sizeof(lii)
        if not _user32.GetLastInputInfo(ctypes.byref(lii)):
            return None
        # GetTickCount 与 LASTINPUTINFO.dwTime 都是 32 位毫秒 tick（约 49.7 天回绕）；
        # 用无符号掩码做回绕相减，否则回绕点算出巨大负值被 max 夹成 0、或异常大值。
        tick = int(_kernel32.GetTickCount()) & 0xFFFFFFFF
        elapsed_ms = (tick - int(lii.dwTime)) & 0xFFFFFFFF
        return elapsed_ms / 1000.0
    except Exception:
        return None


def foreground_info():
    """当前前台窗口信息：{title, app, idle_s}；非 Windows 返回 None。"""
    _init_win()
    if _user32 is None:
        return None
    try:
        hwnd = _user32.GetForegroundWindow()
        if not hwnd:
            return None
        length = _user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(length + 1)
        _user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value

        pid = wt.DWORD()
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        app = ""
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        h = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if h:
            try:
                path_buf = ctypes.create_unicode_buffer(1024)
                size = wt.DWORD(1024)
                if _kernel32.QueryFullProcessImageNameW(h, 0, path_buf, ctypes.byref(size)):
                    app = Path(path_buf.value).stem.lower()
            finally:
                _kernel32.CloseHandle(h)
        idle_s = idle_seconds()
        return {"title": title, "app": app,
                "idle_s": round(idle_s, 1) if idle_s is not None else None}
    except Exception:
        return None


def snapshot(cfg):
    """前台信息 + 分类，返回桌面活动字典；不可用返回 None。"""
    info = foreground_info()
    if info is None:
        return None
    idle = info.get("idle_s")
    if idle is not None and idle >= cfg.desktop_idle_s:
        category = "idle"
    else:
        category = classify(info.get("title"), info.get("app"), cfg)
    return {
        "title": info.get("title", ""),
        "app": info.get("app", ""),
        "idle_s": idle,  # None=API 失败（区别于刚有输入的 0），消费方各自容错
        "category": category,
        "category_label": CATEGORY_LABELS.get(category, category),
        "ts": time.time(),
    }


class InputActivityTracker:
    """键盘鼠标活跃度：高频轮询系统空闲时间，统计"输入事件次数/分"。

    隐私说明：只统计输入"有没有发生"的频率，不挂钩子、不记录按键内容与鼠标位置。
    原理：GetLastInputInfo 的空闲秒数在每次输入后归零；轮询发现空闲秒数回落
    （或保持在采样间隔内）即计一次输入活动。
    """

    def __init__(self, cfg):
        self.cfg = cfg
        self._times = deque()
        self._last_idle = None

    def tick(self):
        idle = idle_seconds()
        if idle is None:
            # API 失败不能当成"持续活跃"（否则 rate 永久虚高），跳过本次采样
            return
        now = time.monotonic()
        if self._last_idle is not None and idle < self._last_idle - 0.01 or idle < self.cfg.input_poll_s * 0.75:
            self._times.append(now)
        self._last_idle = idle
        cutoff = now - 60.0
        while self._times and self._times[0] < cutoff:
            self._times.popleft()

    def rate(self):
        """近 60 秒输入事件数（≈ 次/分）。"""
        return round(float(len(self._times)), 1)


class DesktopMonitor(threading.Thread):
    """后台轮询线程：周期回调最新桌面活动（含键鼠活跃度）。"""

    def __init__(self, cfg, on_update):
        super().__init__(name="huimou-desktop", daemon=True)
        self.cfg = cfg
        self.on_update = on_update
        self._stop = threading.Event()
        self.input = InputActivityTracker(cfg)

    def stop(self):
        self._stop.set()

    def run(self):
        interval = max(0.5, float(self.cfg.desktop_poll_s))
        tick_s = max(0.1, float(getattr(self.cfg, "input_poll_s", 0.25)))
        next_snap = 0.0
        while not self._stop.is_set():
            try:
                self.input.tick()
                now = time.monotonic()
                if now >= next_snap:
                    next_snap = now + interval
                    d = snapshot(self.cfg)
                    if d is not None:
                        d["input_rate"] = self.input.rate()
                        self.on_update(d)
            except Exception:
                pass
            time.sleep(tick_s)
