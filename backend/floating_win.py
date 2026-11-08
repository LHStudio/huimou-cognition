"""Windows 原生窗口辅助：DPI 感知与区域裁剪（非 Windows 平台一律静默降级）。

悬浮窗要"真圆形／真圆角"。tkinter 自带的 `-transparentcolor` 抠色方案每次重绘
都要先把键色刷满整窗再画内容，中间必然出现一两帧键色——这就是悬浮窗闪烁的根因，
参数怎么调都消不掉。

Windows 的 `SetWindowRgn` 在系统层把窗口裁成任意形状（圆、圆角矩形或两者合并），
tk 照常绘制即可，不产生键色中间帧。区域坐标与无边框窗口（overrideredirect）的
客户区原点重合，实测无需任何偏移补偿。

非 Windows 平台 `available()` 返回 False，调用方回退到抠色方案。
"""
import contextlib
import ctypes
import sys
import threading

_IS_WIN = sys.platform == "win32"

SHAPE_ELLIPSE = "ellipse"
SHAPE_ROUNDRECT = "roundrect"

_RGN_OR = 2
_SM_XVIRTUALSCREEN, _SM_YVIRTUALSCREEN = 76, 77
_SM_CXVIRTUALSCREEN, _SM_CYVIRTUALSCREEN = 78, 79
_DPI_PER_MONITOR_AWARE_V2 = -4

_API = None          # (user32, gdi32) 或 False 表示不可用
# DPI 感知是**线程级**的（SetThreadDpiAwarenessContext 只影响当前线程）。
# 用全局标记会把"主线程已设过"当成"整个进程都设过了"，于是悬浮窗线程被跳过，
# 高分屏下退回 96 DPI：窗口按未缩放尺寸创建、被系统位图拉伸发虚，重开悬浮窗
# （换线程）时更明显。所以按线程各记一份。
_DPI_DONE = threading.local()


def _dpi_done():
    return bool(getattr(_DPI_DONE, "value", False))


def _mark_dpi_done():
    _DPI_DONE.value = True


def _load():
    """惰性加载 user32/gdi32 并声明参数类型；失败时缓存 False 不再重试。"""
    global _API
    if _API is not None:
        return _API
    if not _IS_WIN:
        _API = False
        return _API
    try:
        windll = ctypes.windll
        user32 = windll.user32
        gdi32 = windll.gdi32
        user32.GetParent.restype = ctypes.c_void_p
        user32.GetParent.argtypes = [ctypes.c_void_p]
        user32.GetSystemMetrics.restype = ctypes.c_int
        user32.GetSystemMetrics.argtypes = [ctypes.c_int]
        user32.SetWindowRgn.restype = ctypes.c_int
        user32.SetWindowRgn.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_bool]
        user32.EnumChildWindows.restype = ctypes.c_int
        user32.EnumChildWindows.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
        user32.SendMessageW.restype = ctypes.c_void_p
        user32.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]
        user32.RedrawWindow.restype = ctypes.c_int
        user32.RedrawWindow.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint]
        gdi32.CreateRectRgn.restype = ctypes.c_void_p
        gdi32.CreateRectRgn.argtypes = [ctypes.c_int] * 4
        gdi32.CreateEllipticRgn.restype = ctypes.c_void_p
        gdi32.CreateEllipticRgn.argtypes = [ctypes.c_int] * 4
        gdi32.CreateRoundRectRgn.restype = ctypes.c_void_p
        gdi32.CreateRoundRectRgn.argtypes = [ctypes.c_int] * 6
        gdi32.CombineRgn.restype = ctypes.c_int
        gdi32.CombineRgn.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int]
        gdi32.DeleteObject.restype = ctypes.c_int
        gdi32.DeleteObject.argtypes = [ctypes.c_void_p]
        # WS_EX_COMPOSITED 需要读写窗口扩展样式（GWL_EXSTYLE）
        user32.GetWindowLongW.restype = ctypes.c_long
        user32.GetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int]
        user32.SetWindowLongW.restype = ctypes.c_long
        user32.SetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_long]
        _API = (user32, gdi32)
    except Exception:
        _API = False
    return _API


def available():
    """区域裁剪是否可用（Windows 且 gdi32/user32 正常）。"""
    return bool(_load())


def enable_dpi_awareness():
    """当前线程切到 Per-Monitor V2 DPI 感知，避免高分屏下悬浮窗被系统位图拉伸发虚。

    必须在创建 Tk 窗口之前调用。老系统回退到进程级 SetProcessDpiAwareness。
    """
    if _dpi_done() or not _IS_WIN:
        return False
    _mark_dpi_done()
    api = _load()
    if not api:
        return False
    user32, _gdi32 = api
    try:
        user32.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
        user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(_DPI_PER_MONITOR_AWARE_V2))
        return True
    except Exception:
        pass
    try:
        shcore = ctypes.windll.shcore
        shcore.SetProcessDpiAwareness(2)   # PROCESS_PER_MONITOR_DPI_AWARE
        return True
    except Exception:
        return False


def virtual_screen():
    """虚拟桌面矩形 (x, y, w, h)；多显示器时覆盖全部屏幕，不可用时返回 None。"""
    api = _load()
    if not api:
        return None
    user32 = api[0]
    try:
        user32.GetSystemMetrics.restype = ctypes.c_int
        user32.GetSystemMetrics.argtypes = [ctypes.c_int]
        x = user32.GetSystemMetrics(_SM_XVIRTUALSCREEN)
        y = user32.GetSystemMetrics(_SM_YVIRTUALSCREEN)
        w = user32.GetSystemMetrics(_SM_CXVIRTUALSCREEN)
        h = user32.GetSystemMetrics(_SM_CYVIRTUALSCREEN)
    except Exception:
        return None
    if w <= 0 or h <= 0:
        return None
    return (int(x), int(y), int(w), int(h))


def frame_handle(widget):
    """取窗口的顶层承载句柄。

    无边框窗口的 `winfo_id()` 是 tk 内部子窗口，区域必须设在包住它的
    wrapper（`wm_frame`／`GetParent`）上才生效——实测三者只有后两者有效。
    """
    if not _IS_WIN:
        return 0
    api = _load()
    if not api:
        return 0
    user32, _gdi32 = api
    try:
        raw = widget.wm_frame()
        if raw:
            return int(raw, 16)
    except Exception:
        pass
    try:
        parent = user32.GetParent(ctypes.c_void_p(widget.winfo_id()))
        if parent:
            return int(parent)
    except Exception:
        pass
    try:
        return int(widget.winfo_id())
    except Exception:
        return 0


def _collect_handles(widget, hwnd):
    """列出需要一起裁剪的句柄：顶层 frame + 它所有的子窗口。

    只给顶层窗口设区域是不够的——tk 的内容实际画在子窗口（TkChild）里，
    而 Windows 不会把父窗口的区域变更同步给已设过区域的子窗口（实测：展开后
    frame 已是 490×849 的圆角矩形，子窗口仍停在 155×155 的圆，于是面板只剩
    左上角那颗球）。所以区域必须逐个下发。
    """
    user32 = _load()[0]
    collected = []

    @ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)
    def _cb(child, _param):
        collected.append(int(child))
        return 1

    with contextlib.suppress(Exception):
        user32.EnumChildWindows(ctypes.c_void_p(hwnd), _cb, None)
    # 子窗口在前、顶层在后：区域按顺序提交时，先让内容层变大再放大外层，
    # 中间不会出现"外层已露出但内容还没铺满"的空白帧；反之则会闪一下底色。
    return [h for h in collected if h != hwnd] + [hwnd]


def _build_region(gdi32, shapes):
    """按 shapes 造一个 GDI 区域；失败返回 0。所有权交给调用方。"""
    region = gdi32.CreateRectRgn(0, 0, 0, 0)
    if not region:
        return 0
    for shape in shapes:
        try:
            if shape[0] == SHAPE_ELLIPSE:
                _kind, x0, y0, x1, y1 = shape
                part = gdi32.CreateEllipticRgn(int(x0), int(y0), int(x1), int(y1))
            else:
                _kind, x0, y0, x1, y1, radius = shape
                part = gdi32.CreateRoundRectRgn(int(x0), int(y0), int(x1), int(y1),
                                                int(radius), int(radius))
        except Exception:
            continue
        if part:
            gdi32.CombineRgn(region, region, part, _RGN_OR)
            gdi32.DeleteObject(part)
    return region


_WM_SETREDRAW = 0x000B
_RDW_INVALIDATE = 0x0001
_RDW_ERASE = 0x0004          # 保留仅为兼容；新代码一律不用（会刷底色）
_RDW_NOERASE = 0x0020        # 不产生 WM_ERASEBKGND → 不再「点一下闪一下」
_RDW_FRAME = 0x0400
_RDW_ALLCHILDREN = 0x0080
_RDW_UPDATENOW = 0x0100
_GWL_EXSTYLE = -20
_WS_EX_COMPOSITED = 0x02000000   # DWM 对整棵窗口树离屏合成（官方反闪烁方案）


def freeze(widget):
    """冻结整棵窗口树的绘制，返回随后要解冻的句柄列表。

    形态切换要同时改"内容"和"系统裁剪区域"，这两步之间如果被系统插入一次重绘，
    用户就会看到半成品：旧内容被新区域切开、或者新区域里还是旧画面。把绘制
    锁住、两步都提交完再一次性放出，屏幕上只会出现最终那一帧。
    """
    api = _load()
    if not api:
        return []
    user32, gdi32 = api
    hwnd = frame_handle(widget)
    if not hwnd:
        return []
    handles = _collect_handles(widget, hwnd)
    frozen = []
    for target in handles:
        try:
            user32.SendMessageW(ctypes.c_void_p(target), _WM_SETREDRAW, 0, 0)
            frozen.append(target)
        except Exception:
            continue
    return frozen


def thaw(handles):
    """解冻并整树一次上屏：调用方已经改完内容与区域。

    不带 RDW_ERASE —— WM_ERASEBKGND 先刷一层底色再画内容是「点一下闪一下」
    的主因；改用 RDW_NOERASE。且只对顶层 frame 发**一次**带 ALLCHILDREN 的
    RedrawWindow（递归刷新所有子窗），替代过去逐句柄各刷一次的多帧中间态。
    """
    api = _load()
    if not api or not handles:
        return False
    user32, _gdi32 = api
    for target in handles:
        try:
            user32.SendMessageW(ctypes.c_void_p(target), _WM_SETREDRAW, 1, 0)
        except Exception:
            continue
    frame = handles[-1]        # _collect_handles 保证顶层 frame 排在最后
    flags = (_RDW_INVALIDATE | _RDW_NOERASE | _RDW_ALLCHILDREN
             | _RDW_UPDATENOW | _RDW_FRAME)
    try:
        user32.RedrawWindow(ctypes.c_void_p(frame), None, None, flags)
    except Exception:
        return False
    return True


def apply_region(widget, shapes):
    """把窗口裁剪成 shapes 的并集；shapes 为空或不可用时返回 False。

    shapes 元素：("ellipse", x0, y0, x1, y1) 或 ("roundrect", x0, y0, x1, y1, radius)，
    坐标单位为物理像素、原点为窗口左上角。

    区域会同时下发给顶层 frame 与它所有子窗口，否则子窗口保留旧裁剪区域，
    展开后新露出的位置只会显示一片空白。
    """
    api = _load()
    if not api or not shapes:
        return False
    user32, gdi32 = api
    hwnd = frame_handle(widget)
    if not hwnd:
        return False
    handles = _collect_handles(widget, hwnd)
    ok = False
    for target in handles:
        region = _build_region(gdi32, shapes)
        if not region:
            continue
        try:
            # bRedraw=False：逐句柄静默提交裁剪，绝不触发「改一个句柄画一帧」
            applied = bool(user32.SetWindowRgn(ctypes.c_void_p(target),
                                               ctypes.c_void_p(region), False))
        except Exception:
            applied = False
        if applied:
            if target == hwnd:
                ok = True
        else:
            gdi32.DeleteObject(region)   # 失败时所有权仍在自己手上
    # 所有句柄静默提交完毕，只对顶层 frame 标记一次整树无效。
    # 不带 UPDATENOW：在 freeze() 期间只排队、不强制绘制中间帧；真正的
    # 一次上屏交给 thaw()。NOERASE 保证不刷底色。
    flags = _RDW_INVALIDATE | _RDW_NOERASE | _RDW_ALLCHILDREN
    with contextlib.suppress(Exception):
        user32.RedrawWindow(ctypes.c_void_p(hwnd), None, None, flags)
    return ok


def enable_composited(widget):
    """顶层 frame 开 WS_EX_COMPOSITED：DWM 把整棵窗口树离屏合成后一次上屏。

    微软官方的反闪烁方案（等价于为所有子窗口做双缓冲）。必须在原生窗口
    存在后调用（<Map> 里最稳）；幂等，重复 deiconify 不会叠加副作用。
    """
    if not _IS_WIN:
        return False
    api = _load()
    if not api:
        return False
    user32 = api[0]
    hwnd = frame_handle(widget)
    if not hwnd:
        return False
    try:
        cur = int(user32.GetWindowLongW(ctypes.c_void_p(hwnd), _GWL_EXSTYLE))
        if not (cur & _WS_EX_COMPOSITED):
            user32.SetWindowLongW(ctypes.c_void_p(hwnd), _GWL_EXSTYLE,
                                  ctypes.c_long(cur | _WS_EX_COMPOSITED))
        return True
    except Exception:
        return False
