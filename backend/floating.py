"""桌面悬浮窗：置顶显示注意力分数（圆形球 + 可展开详情面板）。

形态与交互：
  · 圆形球置顶悬浮，实时显示分数与状态（颜色随状态变化），可拖动换位置
  · 单击圆球 → 展开面板：分数 / 状态 / 时长 / 番茄钟 / 目标 / 表情 / 键鼠 / 桌面 / 风险，
    并提供「开始学习 / 结束学习」「开始番茄 / 停止番茄」「打开主界面」等操作
  · 面板右上「—」收起；双击面板空白处回主界面；右键菜单（回主界面 / 展开收起 / 重置位置 / 退出）

抗闪烁设计（v1.14.0 重写）：
  · 弃用 tkinter 的 -transparentcolor 抠色方案——它每次重绘都要先刷满键色再画内容，
    中间帧必然露出键色，是可感知闪烁的根因。改用 Windows SetWindowRgn 在系统层裁剪
    成圆形 / 圆角形状（backend/floating_win.py），tk 正常绘制即无中间帧。
  · 全部视觉用 Pillow 预渲染成单张位图，一次 itemconfigure 上屏，替代 N 次
    itemconfigure（旧实现的每行数值各自重绘）。
  · 渲染做值门限：圆球分数取整、面板文本变化才重绘；番茄钟运行中每秒最多一次。
  · 窗口尺寸固定（球/面板同窗），展开收起只改区域与位置，不重建控件层级。

实现约束：
  · tkinter 不允许跨线程操作 UI：数据由后台线程每秒轮询 /api/live（只取数值快照），
    经 queue 交给 tkinter 主循环 after() 渲染
  · 轮询失败不清空已显示数据（旧实现会瞬间跳成「离线」），连续失败才标注连接中断
  · 所有 UI 操作都在自身 tkinter 线程内完成，由 run_app.py 以独立线程启动
"""
import bisect
import contextlib
import logging
import os
import queue
import threading
import time
import tkinter as tk

import httpx
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageTk

from backend import floating_win

# ---- 设计令牌（与前端暗色主题一致） ----
PANEL_BG = (17, 17, 20)
PANEL_BG2 = (24, 24, 29)
LINE = (38, 38, 44)
TEXT = (244, 244, 245)
MUTED = (161, 161, 170)
DIM = (113, 113, 122)
ACCENT = (45, 212, 191)
WARN = (245, 158, 11)
DANGER = (239, 68, 68)

STATE_COLORS = {
    "focused": (34, 197, 94),
    "normal": (56, 189, 248),
    "distracted": (245, 158, 11),
    "fatigued": (239, 68, 68),
    "away": (113, 113, 122),
    "unknown": (82, 82, 91),
}
STATE_LABELS = {
    "focused": "专注", "normal": "一般", "distracted": "分心",
    "fatigued": "疲劳", "away": "离开", "unknown": "等待",
}

# 逻辑像素（实际绘制按屏幕 DPI 缩放，高分屏不发虚、不缩水）
BALL = 104
PANEL_W, PANEL_H = 328, 568
PAD = 18

_STOP_SENTINEL = ("stop",)
_FONT_CACHE: dict = {}
_FONT_FILES = (
    ("msyhbd.ttc", True), ("msyh.ttc", False),
    ("segoeuib.ttf", True), ("segoeui.ttf", False),
)


def _fmt_clock(sec):
    sec = max(0, int(sec or 0))
    return "%02d:%02d" % (sec // 60, sec % 60)


def _fmt_dur(sec):
    sec = max(0, int(sec or 0))
    m = sec // 60
    return "%.1f 小时" % (m / 60.0) if m >= 60 else "%d 分钟" % m


def _mix(a, b, t):
    """线性混色：t=0 取 a，t=1 取 b（悬停高亮用，避免直接乘系数导致溢出）。"""
    return tuple(int(round(a[i] + (b[i] - a[i]) * t)) for i in range(3))


def _hex(rgb):
    return "#%02x%02x%02x" % rgb


def _font(size, bold=False):
    """按逻辑字号取字体（含 DPI 缩放后的像素字号），带缓存与回退。"""
    key = (int(size), bool(bold))
    cached = _FONT_CACHE.get(key)
    if cached is not None:
        return cached
    font = None
    root = os.environ.get("WINDIR") or "C:/Windows"
    order = [f for f, b in _FONT_FILES if b == bold] + [f for f, b in _FONT_FILES if b != bold]
    for name in order:
        path = os.path.join(root, "Fonts", name)
        if not os.path.isfile(path):
            continue
        try:
            font = ImageFont.truetype(path, int(size))
            break
        except Exception:
            continue
    if font is None:
        with contextlib.suppress(Exception):
            font = ImageFont.load_default(int(size))
    if font is None:
        font = ImageFont.load_default()
    _FONT_CACHE[key] = font
    return font


def _brightness_pct(value):
    """环境亮度归一化成百分比：上游契约恒为 0-255 灰度（session_manager/demo 产出）。

    旧实现按 <=1.5 猜「0-1 比值」，极暗环境灰度 1 会被放大成 100%——方向完全
    误导（越暗显示越亮）。0-1 比值从来不是本系统的亮度单位。
    """
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    val = float(value)
    if 0.0 <= val <= 255.0:            # 0-255 灰度
        pct = val / 255.0 * 100.0
    else:
        return None
    return max(0.0, min(100.0, pct))


_EMPTY_VALUES = {"", "—", "--", "未设定", "未启动", "00:00", "0 次/分"}


def _row_is_empty(row):
    """该行是否只是占位（未开始学习时的 0 分钟 / 未启动 / 未设定 / —）。

    把这些行全部摆在面板上，「还没开始」看起来就像「功能坏了」：八行里五行是
    破折号与零值。渲染时直接跳过，空态另有引导卡。
    """
    if row[0] == "text":
        return str(row[2]).strip() in _EMPTY_VALUES
    return str(row[3]).strip() in _EMPTY_VALUES and not row[2]


def _vertical_gradient(size, top, bottom):
    strip = Image.new("RGB", (1, max(1, size[1])))
    px = strip.load()
    for y in range(size[1]):
        t = y / max(1, size[1] - 1)
        px[0, y] = tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3))
    return strip.resize(size, Image.BILINEAR)


class FloatingWidget:
    """悬浮窗实例：run_app.py 在服务就绪后以独立线程调用 run()。"""

    def __init__(self, base_url, opener=None, token=""):
        self.base_url = base_url.rstrip("/")
        self.opener = opener
        self._token = token or ""   # LAN 鉴权令牌：httpx 请求显式携带（WS 走 cookie）
        self._q = queue.Queue()
        self._data = {}
        self._fails = 0
        self._sig = None
        self._expanded = False
        self._drag = None
        self._stop_flag = False
        self.root = None             # build_ui 时创建；防护检查依赖它真实为 None
        self._notice = None          # 操作反馈（临时提示）
        self._notice_until = 0.0
        self._hover = None           # 当前悬停的热区动作
        self._hotspots = []          # [(x0, y0, x1, y1, action)] 物理像素
        self._photo = None
        self._retired = []           # 刚退役的 PhotoImage（延迟释放，避免换图闪白）
        self._base_cache = None
        self._anchor = None          # 球左上角屏幕坐标（收起态窗口原点，持久化）
        self._panel_pos = None       # 展开态窗口原点（由球位置推导，拖动面板时直接平移）
        self._hist = []              # 近期分数样本 [(ts, score)]，给面板画走势
        self._confirm_until = 0.0    # 「结束学习」二次确认窗口（防误触直接结束会话）
        self._confirm_action = None
        self._click_job = None        # 单击延迟任务（用来和双击区分）
        self._skip_click = False      # 双击后待消费标志：吞掉第二次 ButtonRelease 的单击
        self._opacity = 1.0           # 窗口不透明度（右键菜单可调，0.7~1.0）
        # ---- v1.15.1 常驻 root：开关只做 withdraw()/deiconify()，绝不重建 Tk ----
        self._visible = False         # 当前是否 deiconify（watcher 对账的「实际态」）
        self._torn_down = False       # 进程级彻底退出（destroy）标记
        self._alive_ts = time.time()  # Tk 线程心跳；watcher 据此发现窗口意外消失

    # ---------------- 对外 ----------------
    def request_stop(self):
        """进程级彻底退出：停止轮询并销毁常驻 root（仅应用整体退出时调用）。

        开关的「关闭」不走这里——那是 _quit()/post_visible(False)，只隐藏不销毁，
        否则又回到「销毁后跨线程重建 tk.Tk() 必闪退」的老路。
        """
        self._stop_flag = True
        self._torn_down = True
        self._q.put(_STOP_SENTINEL)

    # ---------------- 显隐（线程安全：命令入队，由 Tk 线程执行） ----------------
    def post_visible(self, on):
        """在任意线程请求显示/隐藏；真正的 root 操作在 _drain_queue 里执行。"""
        self._q.put(("vis", bool(on)))

    def _set_visible(self, on):
        """Tk 线程内执行：开关 = withdraw()/deiconify()，幂等且从不 destroy。"""
        on = bool(on)
        if on == self._visible:
            return
        self._visible = on
        root = self.root
        if root is None:
            return
        try:
            if on:
                root.attributes("-topmost", True)
                root.deiconify()
            else:
                root.withdraw()
        except Exception:
            pass

    def is_shown(self):
        """watcher 对账用的「实际可见态」。"""
        return bool(self._visible)

    def last_beat(self):
        """最近一次 _drain_queue 存活时间；Tk 线程崩了会停止更新。"""
        return float(self._alive_ts)

    def is_dead(self):
        return bool(self._torn_down)

    # ---------------- 数据线程 ----------------
    def _http_headers(self):
        """LAN 鉴权启用时，悬浮窗轮询/动作请求统一携带令牌。

        页面内 /ws 握手靠浏览器 cookie，但 httpx 客户端没有 cookie jar：
        token 模式下不显式带 X-HM-Token 头，/api/live 与所有动作都会 401。
        """
        return {"X-HM-Token": self._token} if self._token else {}

    def _poll_loop(self):
        client = httpx.Client(timeout=2.0, headers=self._http_headers())
        try:
            while not self._stop_flag:
                snap = None
                try:
                    resp = client.get(self.base_url + "/api/live")
                    if resp.status_code == 200:
                        snap = (resp.json() or {}).get("session") or {}
                except Exception:
                    snap = None
                if snap is None:
                    self._fails += 1
                else:
                    self._fails = 0
                self._q.put(("data", snap, self._fails))
                time.sleep(1.0)
        finally:
            client.close()

    def _post(self, path, payload=None):
        """动作请求放工作线程：UI 线程绝不因 HTTP 卡住。"""
        headers = self._http_headers()
        def _work(p=path, body=payload or {}):
            ok, msg = False, ""
            try:
                with httpx.Client(timeout=4.0, headers=headers) as client:
                    resp = client.post(self.base_url + p, json=body)
                    ok = resp.status_code < 400
                    if not ok:
                        msg = "HTTP %d" % resp.status_code
            except Exception as exc:
                msg = str(exc)[:60]
            self._q.put(("act", p, ok, msg))

        threading.Thread(target=_work, daemon=True, name="huimou-floating-act").start()

    # ---------------- UI 主循环 ----------------
    def run(self):
        self.build_ui()
        threading.Thread(target=self._poll_loop, daemon=True, name="huimou-floating-poll").start()
        self.root.after(250, self._drain_queue)
        self.root.mainloop()

    def build_ui(self):
        """建立窗口与画布（mainloop 之前的一切）；预览/测试可单独调用。"""
        floating_win.enable_dpi_awareness()
        self.root = tk.Tk()
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.resizable(False, False)
        self.root.configure(bg=_hex(PANEL_BG))

        scale = self.root.winfo_fpixels("1i") / 96.0
        self._scale = max(0.8, min(3.0, scale))
        self._ball_px = self._s(BALL)
        self._pw = self._s(PANEL_W)
        self._ph = self._s(PANEL_H)

        self.canvas = tk.Canvas(self.root, width=self._pw, height=self._ph,
                                highlightthickness=0, bd=0, bg=_hex(PANEL_BG))
        self.canvas.place(x=0, y=0)
        self._img_id = self.canvas.create_image(0, 0, anchor="nw")

        self._anchor = self._initial_anchor()
        self._apply_window(expanded=False)

        self.canvas.bind("<ButtonPress-1>", self._on_press)
        self.canvas.bind("<B1-Motion>", self._on_motion)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)
        self.canvas.bind("<Double-Button-1>", self._on_double)
        self.canvas.bind("<Motion>", self._on_hover)
        self.canvas.bind("<Button-3>", self._on_menu)
        self.root.bind("<Button-3>", self._on_menu)
        self.root.bind("<Map>", self._on_map)

        self.menu = tk.Menu(self.root, tearoff=0, bg=_hex(PANEL_BG2), fg=_hex(TEXT),
                            activebackground=_hex(PANEL_BG), activeforeground=_hex(ACCENT),
                            bd=0, relief="flat")
        self.menu.add_command(label="打开主界面", command=self._open_main)
        self.menu.add_command(label="展开 / 收起", command=self._toggle_expand)
        self.menu.add_separator()
        opacity = tk.Menu(self.menu, tearoff=0, bg=_hex(PANEL_BG2), fg=_hex(TEXT),
                          activebackground=_hex(PANEL_BG), activeforeground=_hex(ACCENT),
                          bd=0, relief="flat")
        for pct in (100, 85, 70):
            opacity.add_command(label="%d%%" % pct,
                                command=lambda p=pct: self._set_opacity(p / 100.0))
        self.menu.add_cascade(label="不透明度", menu=opacity)
        self.menu.add_command(label="重置位置", command=self._reset_pos)
        self.menu.add_command(label="退出悬浮窗", command=self._quit)

        self._restore_opacity()
        self._render(force=True)
        # 常驻 root 初始隐藏：由 watcher 按文件真值决定首帧是否 deiconify()。
        # 应用启动 / 开关切换都不再需要销毁重建 Tk 解释器。
        self._visible = False
        with contextlib.suppress(Exception):
            self.root.withdraw()

    def _s(self, value):
        """逻辑像素 → 物理像素。"""
        return max(1, int(round(value * self._scale)))

    # ---------------- 位置与区域 ----------------
    def _screen_bounds(self):
        """可视区域 (x, y, w, h)：多屏取虚拟桌面并集。

        窗口未建立（离屏单测/纯逻辑测试）时回退到常见 1920×1080，
        保证 _clamp_anchor / _panel_origin 这类纯几何计算可无头验证。
        """
        box = floating_win.virtual_screen()
        if box:
            return box
        root = getattr(self, "root", None)
        if root is None:
            return (0, 0, 1920, 1080)
        return (0, 0, root.winfo_screenwidth(), root.winfo_screenheight())

    def _initial_anchor(self):
        """球位置：读上次保存值，否则默认停在屏幕右上角内侧。"""
        sx, sy, sw, sh = self._screen_bounds()
        default = (sx + sw - self._ball_px - self._s(36), sy + self._s(120))
        saved = None
        with contextlib.suppress(Exception):
            from backend import app_settings
            saved = app_settings.get_settings().get("floating_pos") or ""
        if isinstance(saved, str) and "," in saved:
            with contextlib.suppress(Exception):
                px, py = saved.split(",", 1)
                x, y = int(float(px)), int(float(py))
                tol = self._ball_px
                if sx - tol <= x <= sx + sw - tol // 2 and sy - tol <= y <= sy + sh - tol // 2:
                    return (x, y)
        return default

    def _clamp_anchor(self, x, y):
        """球位置钳进屏幕：保证整颗球可见（面板其余部分在收起态已被裁掉）。"""
        sx, sy, sw, sh = self._screen_bounds()
        ball = self._ball_px
        return (int(max(sx, min(x, sx + sw - ball))),
                int(max(sy, min(y, sy + sh - ball))))

    def _panel_origin(self, anchor=None):
        """展开态窗口左上角：优先向右/向下生长，边上放不下就翻转，保证面板整体可见。"""
        sx, sy, sw, sh = self._screen_bounds()
        ax, ay = anchor or self._anchor
        ball, pw, ph = self._ball_px, self._pw, self._ph
        x = ax if ax + pw <= sx + sw else ax + ball - pw
        y = ay if ay + ph <= sy + sh else ay + ball - ph
        return (int(max(sx, min(x, sx + sw - pw))), int(max(sy, min(y, sy + sh - ph))))

    def _save_pos(self):
        if not self._anchor:
            return
        with contextlib.suppress(Exception):
            from backend import app_settings
            app_settings.update_settings(
                {"floating_pos": "%d,%d" % (int(self._anchor[0]), int(self._anchor[1]))})

    def _apply_window(self, expanded):
        """切换显示形态：窗口尺寸恒定（= 面板大小），只换形状裁剪。

        旧实现每次展开都先改窗口尺寸再挪位置，两次几何变更之间必然露出中间帧
        （闪烁 + 跳动），geometry() 移动还会带出矩形底色。现在窗口始终是面板大小：
        收起用圆形区域裁出左上角那颗球，展开裁成圆角矩形——一次 SetWindowRgn 完成，
        既不改尺寸也不刷底色，球的位置（_anchor）始终是同一处。
        """
        pw, ph = self._pw, self._ph
        self._expanded = bool(expanded)
        if expanded:
            if self._panel_pos is None:
                self._panel_pos = self._panel_origin()
            wx, wy = self._panel_pos
            self._panel_pos = (wx, wy)
        else:
            wx, wy = self._clamp_anchor(*self._anchor)
            self._anchor = (wx, wy)
            self._panel_pos = None      # 下次展开重新从球位置推导
            self._hotspots = []
        # 顺序要紧：SetWindowRgn 会让窗口回到"上次 geometry 记录的位置"，
        # 所以必须先提交裁剪、再提交几何——反过来，区域一提交窗口就弹回原处，
        # 表现为"展开/拖动后位置自己跳走"。两次调用之间不插入 update_idletasks，
        # 中间态不会被绘制。
        self._reapply_region()
        # geometry() 每次都会触发一次 SetWindowPos（可能带出一帧重绘）。
        # 形态切换大多不改变原点（球恒在面板左上角），只在该值真的变化时才提交。
        geom = (pw, ph, wx, wy)
        if geom != getattr(self, "_last_geometry", None):
            self.root.geometry("%dx%d+%d+%d" % geom)
            self._last_geometry = geom

    def _reapply_region(self):
        """按当前形态提交窗口裁剪区域。

        窗口首次映射前 SetWindowRgn 不生效（窗口还没创建原生句柄），因此除了
        展开/收起时调用，还要在 <Map> 事件里补一次——否则首次显示会露出整个
        矩形窗口而不是一颗球。
        """
        return floating_win.apply_region(self.root, self.regions_for(self._expanded))

    def regions_for(self, expanded):
        """窗口裁剪形状（纯函数，便于无 UI 单测断言形态切换）。

        展开 = 整块圆角矩形；收起 = 左上角圆形——窗口物理尺寸始终是面板大小，
        所以形态切换不产生任何几何变化，这正是不闪烁的关键。
        """
        if expanded:
            return [(floating_win.SHAPE_ROUNDRECT, 0, 0, self._pw, self._ph, self._s(16))]
        return [(floating_win.SHAPE_ELLIPSE, 0, 0, self._ball_px, self._ball_px)]

    def _on_map(self, _ev):
        # deiconify() 每次都会触发：开 WS_EX_COMPOSITED 让 DWM 整树离屏合成，
        # 再补一次裁剪区域（窗口重新映射后原生句柄可能重建）。
        floating_win.enable_composited(self.root)
        self._reapply_region()

    def _toggle_expand(self):
        """展开/收起：内容与裁剪同帧提交。

        这两步之间只要被系统插进一次重绘，屏幕上就会出现半成品帧——旧内容被新
        区域切开，或者新区域里还是旧画面（实测放大区域后新露出的部分保持空白）。
        所以先把整棵窗口树的绘制锁住（WM_SETREDRAW），改完内容与区域再一次性放出。
        """
        self._switch_form(not self._expanded)

    def _switch_form(self, expanded):
        """切换形态的唯一步骤：锁绘制 → 换内容 → 换区域/几何 → 解锁并整窗重画。"""
        frozen = floating_win.freeze(self.root)
        try:
            self._expanded = bool(expanded)
            if not expanded:
                self._hotspots = []
            self._render(force=True)
            self._apply_window(expanded=expanded)
        finally:
            floating_win.thaw(frozen)

    def _reset_pos(self):
        sx, sy, sw, sh = self._screen_bounds()
        frozen = floating_win.freeze(self.root)
        try:
            self._anchor = self._clamp_anchor(sx + sw - self._ball_px - self._s(36),
                                              sy + self._s(120))
            self._apply_window(expanded=self._expanded)
            self._render(force=True)
        finally:
            floating_win.thaw(frozen)
        self._save_pos()

    def _restore_opacity(self):
        saved = None
        with contextlib.suppress(Exception):
            from backend import app_settings
            saved = app_settings.get_settings().get("floating_alpha")
        if isinstance(saved, (int, float)) and 55 <= int(saved) <= 100:
            self._set_opacity(int(saved) / 100.0)

    def _set_opacity(self, value):
        """窗口不透明度：压到 0.7 也不影响可读性，但不再硬挡下面的内容。"""
        self._opacity = max(0.55, min(1.0, float(value)))
        with contextlib.suppress(Exception):
            self.root.attributes("-alpha", self._opacity)
        with contextlib.suppress(Exception):
            from backend import app_settings
            app_settings.update_settings({"floating_alpha": int(round(self._opacity * 100))})

    def _quit(self):
        """右键「退出悬浮窗」：把开关真值写回关闭，并隐藏常驻窗口。

        旧实现只 destroy() 不落盘 → 主页面按钮仍显示「开」、watcher 也不再重建，
        于是「关了再开直接闪退」。现在落盘 floating:false 让 UI 立刻同步，
        窗口本身只是 withdraw()，进程内唯一的 Tk root 继续常驻等待下次 deiconify()。
        """
        self._save_pos()
        with contextlib.suppress(Exception):
            from backend import app_settings
            app_settings.update_settings({"floating": False})
        self.post_visible(False)

    # ---------------- 事件 ----------------
    def _hit(self, x, y):
        for x0, y0, x1, y1, action in self._hotspots:
            if x0 <= x <= x1 and y0 <= y <= y1:
                return action
        return None

    def _on_press(self, ev):
        # 记录按下瞬间的真实窗口原点：拖动按屏幕增量平移，不重新推导布局
        self._drag = {"sx": ev.x_root, "sy": ev.y_root,
                      "wx": self.root.winfo_rootx(), "wy": self.root.winfo_rooty(),
                      "moved": False}
        # 新按压开始：吞单击标志只在双击自己的 Release（Double 之后）有效；
        # 真实 Tk 序 Press#2 先于 <Double>，这里重置不影响双击吞 Release#2。
        self._skip_click = False

    def _on_motion(self, ev):
        if not self._drag:
            return
        dx = ev.x_root - self._drag["sx"]
        dy = ev.y_root - self._drag["sy"]
        if not self._drag["moved"] and (abs(dx) > 5 or abs(dy) > 5):
            self._drag["moved"] = True
        if not self._drag["moved"]:
            return
        sx, sy, sw, sh = self._screen_bounds()
        ball, pw, ph = self._ball_px, self._pw, self._ph
        nx = self._drag["wx"] + dx
        ny = self._drag["wy"] + dy
        if self._expanded:
            nx = int(max(sx, min(nx, sx + sw - pw)))
            ny = int(max(sy, min(ny, sy + sh - ph)))
            self._panel_pos = (nx, ny)
            # 球跟着面板平移：收起时回到相对位置，而不是飞回旧坐标
            ax = max(sx, min(nx - (self._drag["wx"] - self._anchor[0]), sx + sw - ball))
            ay = max(sy, min(ny - (self._drag["wy"] - self._anchor[1]), sy + sh - ball))
            self._anchor = (int(ax), int(ay))
        else:
            # 收起态窗口虽为面板大小，但只有左上角的球可见 → 按球钳位
            nx = max(sx, min(nx, sx + sw - ball))
            ny = max(sy, min(ny, sy + sh - ball))
            self._anchor = (int(nx), int(ny))
        self.root.geometry("+%d+%d" % (int(nx), int(ny)))

    def _on_release(self, ev):
        drag, self._drag = self._drag, None
        if drag is None:
            return
        if drag["moved"]:
            self._save_pos()
            return
        if self._skip_click:
            # 双击的第二次 ButtonRelease：_on_double 已打开主界面，
            # 这里再排单击 job 会在 240ms 后把面板意外展开（双击竞态）。
            self._skip_click = False
            return
        action = self._hit(ev.x, ev.y)
        if action:
            self._run_action(action)
            return
        if not (self._expanded or self._in_ball(ev.x, ev.y)):
            return
        # 单击延后 240ms 执行：双击到来时取消单击，避免"展开→又收起"的鬼畜动作
        self._cancel_click_job()
        self._click_job = self.root.after(240, self._toggle_expand)

    def _in_ball(self, x, y):
        """收起态：点击是否落在圆内（圆外像素已被系统裁掉，理论上不会到达）。"""
        if self._expanded:
            return False
        ball = self._ball_px
        cx = cy = ball / 2.0
        return (x - cx) ** 2 + (y - cy) ** 2 <= (ball / 2.0) ** 2

    def _on_hover(self, ev):
        if self._drag is not None:
            return
        action = self._hit(ev.x, ev.y)
        if action != self._hover:
            self._hover = action
            with contextlib.suppress(Exception):
                self.canvas.configure(cursor="hand2" if action else "")
            self._render(force=True)

    def _on_double(self, ev):
        if self._hit(ev.x, ev.y):
            return
        self._cancel_click_job()
        # Tk 双击事件序 Press#1→Release#1→Press#2→<Double>→Release#2：
        # Release#2 仍会进单击分支，必须置标志吞掉，否则面板意外展开。
        self._skip_click = True
        self._open_main()

    def _cancel_click_job(self):
        if self._click_job is not None:
            with contextlib.suppress(Exception):
                self.root.after_cancel(self._click_job)
            self._click_job = None

    def _on_menu(self, ev):
        try:
            self.menu.tk_popup(ev.x_root, ev.y_root)
        finally:
            with contextlib.suppress(Exception):
                self.menu.grab_release()

    def _open_main(self):
        if self.opener:
            with contextlib.suppress(Exception):
                self.opener()
        if self._expanded:
            self._toggle_expand()

    def _run_action(self, action):
        if action == "collapse":
            self._toggle_expand()
        elif action == "main":
            self._open_main()
        elif action == "session":
            active = bool(self._data.get("session_active"))
            if active:
                # 结束会话会落盘评价且不可撤销：先要一次确认，避免误触
                now = time.time()
                if self._confirm_action != "session" or now > self._confirm_until:
                    self._confirm_action = "session"
                    self._confirm_until = now + 4.0
                    self._render(force=True)
                    self.root.after(400, self._render)
                    return
                self._confirm_action = None
                self._confirm_until = 0.0
            self._post("/api/session/stop" if active else "/api/session/start")
        elif action == "pomodoro":
            pomo = self._data.get("pomodoro") or {}
            self._post("/api/pomodoro/stop" if pomo.get("active") else "/api/pomodoro/start")

    def _confirm_left(self):
        """返回确认态剩余时间（秒）；无确认态返回 0。"""
        if self._confirm_action and time.time() < self._confirm_until:
            return max(0.0, self._confirm_until - time.time())
        return 0.0

    # ---------------- 队列 ----------------
    def _drain_queue(self):
        self._alive_ts = time.time()   # 心跳：watcher 据此判断 Tk 线程是否还活着
        repaint = False
        try:
            while True:
                item = self._q.get_nowait()
                if item == _STOP_SENTINEL:
                    self._save_pos()
                    with contextlib.suppress(Exception):
                        self.root.destroy()
                    return
                if item[0] == "vis":
                    # 显隐命令一律在 Tk 线程执行，绝不跨线程碰 root
                    self._set_visible(item[1])
                elif item[0] == "data":
                    _, snap, _fails = item
                    # _fails 归 poll 线程独占：这里写回的是队列里滞留的旧值，
                    # 会覆盖 poll 线程的最新计数，让断连判定回退（最坏拖 3 倍时长）。
                    # 轮询失败保留上一份数据（旧实现清空 → 界面瞬间跳「离线」）
                    if snap is not None:
                        self._data = snap
                        self._push_history(snap)
                        repaint = True
                elif item[0] == "act":
                    _, _path, ok, msg = item
                    self._notice = "已执行" if ok else ("失败：" + (msg or "未知错误"))
                    self._notice_until = time.time() + 2.5
                    repaint = True
        except queue.Empty:
            pass
        except Exception:
            repaint = False
        if self._notice and time.time() > getattr(self, "_notice_until", 0):
            self._notice = None
            repaint = True
        try:
            if repaint or self._confirm_left() > 0:
                self._render()
        except Exception:
            # 单次渲染失败绝不能中断 after() 链：否则 _alive_ts 停更、队列不再
            # 排空，而 watcher 因 w is not None 永不重建，悬浮窗就此僵死。
            logging.exception("悬浮窗渲染失败（保留刷新链）")
        finally:
            if not self._stop_flag:
                self.root.after(400, self._drain_queue)

    def _push_history(self, snap):
        """记录近期分数（最多 90 个样本 ≈ 90 秒）：面板走势图的数据源。"""
        try:
            score = float(snap.get("score") or 0.0)
        except Exception:
            return
        if not snap.get("session_active"):
            # 会话结束就清空：否则上一轮的折线会留在面板上，看着像"实时"却不再更新
            if self._hist:
                self._hist.clear()
            return
        now = time.time()
        if self._hist and now < self._hist[-1][0]:
            # 系统校时导致时钟回拨：按时间排序的走势/趋势会算出负间隔，
            # 丢弃这个乱序样本，等时钟稳定
            return
        self._hist.append((now, score))
        cutoff = time.time() - 90.0
        while self._hist and self._hist[0][0] < cutoff:
            self._hist.pop(0)
        del self._hist[:-90]

    def _score_delta(self, score):
        """近 20 秒的分数变化，给面板一个方向徽标；样本不足返回 None。

        与约 20 秒前的样本比较，而不是窗口内第一个样本——那经常就是当前帧，
        差值恒为 0，徽标永远不出现。
        """
        if len(self._hist) < 2:
            return None
        now = time.time()
        # 二分找「约 20 秒前的最近样本」作基准；实时节奏 1 样本/秒 → hist[-21]
        ts = [t for t, _v in self._hist]
        i = bisect.bisect_left(ts, now - 20.0)
        if i == 0:
            # 最早的样本也在 20 秒内：用最早那个，总比没有方向强
            base = self._hist[0][1]
        else:
            base = self._hist[i - 1][1]
        return score - base

    # ---------------- 视图模型 ----------------
    def _build_view(self):
        d = self._data or {}
        state = d.get("state") or "unknown"
        color = STATE_COLORS.get(state, STATE_COLORS["unknown"])
        score = float(d.get("score") or 0.0)
        pomo = d.get("pomodoro") or {}
        goal = d.get("goal") or {}
        expr = d.get("expression") or {}
        fc = d.get("forecast") or {}
        desktop = d.get("desktop") or {}
        eye = d.get("eye") or {}
        env = d.get("env") or {}
        pomo_ratio = None
        pomo_left = None
        if pomo.get("active"):
            pomo_left = max(0.0, float(pomo.get("remaining") or 0.0))
            brk = pomo.get("phase") == "break"
            total = float(pomo.get("break_min" if brk else "focus_min") or 0) * 60.0
            left = float(pomo.get("remaining") or 0)
            pomo_ratio = max(0.0, min(1.0, left / total)) if total > 0 else None
            pomo_txt = ("休息 " if brk else "专注 ") + _fmt_clock(left)
            if pomo.get("cycle"):
                pomo_txt += " ·第 %d 个" % (int(pomo.get("cycle")) + 1)
        elif pomo.get("cycle"):
            pomo_txt = "已完成 %d 个" % pomo.get("cycle")
        else:
            pomo_txt = "未启动"
        risk = fc.get("risk") if isinstance(fc.get("risk"), (int, float)) else None
        goal_prog = float(goal.get("progress") or 0.0) if goal else None
        active = bool(d.get("session_active"))
        rows = [
            ("text", "专注时长", _fmt_dur(d.get("study_time")) if active else "—"),
            ("text", "连续专注", _fmt_clock(d.get("focus_streak"))),
            ("bar", "番茄钟", pomo_ratio, pomo_txt),
            ("bar", "目标进度", goal_prog,
             ("%.0f%%" % (goal_prog * 100)) if goal_prog is not None else "未设定"),
            ("bar", "分心风险", risk, ("%.0f%%" % (risk * 100)) if risk is not None else "—"),
            ("text", "表情", expr.get("label_cn") or "中性"),
            ("text", "键鼠", "%d 次/分" % round((d.get("input") or {}).get("rate") or 0)),
            ("text", "桌面", (desktop.get("app") or desktop.get("category") or "—")[:12]),
        ]
        return {
            "state": state,
            "color": color,
            "score": score,
            "label": STATE_LABELS.get(state, state),
            "active": active,
            "pomo_active": bool(pomo.get("active")),
            "pomo_left": pomo_left,
            "pomo_ratio": pomo_ratio,
            "pomo_phase": pomo.get("phase") or "focus",
            "rows": rows,
            # 未开始学习时这些行只会显示「— / 未设定 / 未启动 / 0 分钟」，
            # 摆在那里既没有信息量又像是坏了，渲染时直接跳过（空态另有引导卡）
            "empty_rows": [r[1] for r in rows if _row_is_empty(r)],
            "delta": self._score_delta(score) if active else None,
            "spark": [v for _t, v in self._hist],
            "confirm": round(self._confirm_left(), 0) if self._confirm_action else 0.0,
            "online": bool(d) and self._fails < 3,
            "offline": (not d) and self._fails > 0,
            "blink": eye.get("blink_rate"),
            "brightness": _brightness_pct(env.get("brightness")),
            "extra_faces": env.get("extra_faces") or 0,
        }

    # ---------------- 绘制 ----------------
    def _panel_base_image(self):
        key = (self._pw, self._ph)
        if self._base_cache and self._base_cache[0] == key:
            return self._base_cache[1].copy()
        w, h = self._pw, self._ph
        radius = self._s(16)
        bg = _vertical_gradient((w, h), (30, 31, 40), (13, 13, 17)).convert("RGBA")
        mask = Image.new("L", (w, h), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), radius=radius, fill=255)
        base = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        base.paste(bg, (0, 0), mask)
        draw = ImageDraw.Draw(base)
        draw.rounded_rectangle((0, 0, w - 1, h - 1), radius=radius,
                               outline=(52, 52, 62, 255), width=max(1, self._s(1)))
        head = self._s(52)
        draw.rounded_rectangle((0, 0, w - 1, head + radius), radius=radius, fill=(27, 28, 35, 255))
        draw.rectangle((0, head - 6, w - 1, head), fill=(27, 28, 35, 255))
        draw.line((0, head, w - 1, head), fill=LINE + (255,), width=max(1, self._s(1)))
        self._base_cache = (key, base.copy())
        return base

    def _ball_image(self, text, label, color, ratio, active):
        size = self._ball_px
        img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        glow = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        gd = ImageDraw.Draw(glow)
        gd.ellipse((self._s(2), self._s(2), size - self._s(2), size - self._s(2)),
                   fill=color + (70,))
        img = Image.alpha_composite(img, glow.filter(ImageFilter.GaussianBlur(self._s(5))))
        draw = ImageDraw.Draw(img)
        pad = self._s(6)
        draw.ellipse((pad, pad, size - pad - 1, size - pad - 1), fill=(16, 16, 21, 255))
        ring = self._s(3)
        draw.arc((pad, pad, size - pad - 1, size - pad - 1), 0, 360,
                 fill=(58, 58, 68, 255), width=ring)
        if ratio is not None and ratio > 0:
            draw.arc((pad, pad, size - pad - 1, size - pad - 1), -90,
                     -90 + max(6, 360 * min(1.0, ratio)), fill=color + (255,), width=ring)
        if active:
            dot = self._s(4)
            cx, cy = size - pad - self._s(8), pad + self._s(8)
            draw.ellipse((cx - dot, cy - dot, cx + dot, cy + dot), fill=ACCENT + (255,))
        big = self._s(30) if len(text) <= 4 else self._s(21)
        draw.text((size // 2, size // 2 - self._s(7)), text, font=_font(big, True),
                  fill=TEXT + (255,), anchor="mm")
        draw.text((size // 2, size // 2 + self._s(19)), label, font=_font(self._s(12), True),
                  fill=color + (255,), anchor="mm")
        return img

    def _render(self, force=False):
        if self.root is None:
            return
        view = self._build_view()
        ball_text = "%d" % round(view["score"]) if (self._data or self._fails) else "--"
        ball_label = view["label"]
        ball_color = view["color"]
        # 番茄钟运行时球面上最重要的事是"还剩多久"：倒计时 + 阶段 + 剩余进度环
        ball_ratio = max(0.0, min(1.0, view["score"] / 100.0)) if self._data else 0.0
        if view["pomo_active"] and view["pomo_left"] is not None:
            ball_text = _fmt_clock(view["pomo_left"])
            ball_label = "休息中" if view["pomo_phase"] == "break" else "专注中"
            ball_color = (56, 189, 248) if view["pomo_phase"] == "break" else ACCENT
            ball_ratio = view["pomo_ratio"] or 0.0
            # 倒计时每秒都在变：不设门限就是每秒一次整图重绘。按 5 秒分档，
            # 分钟交界必然命中（60 是 5 的倍数），最多延迟 4 秒显示。
            ball_text = _fmt_clock(round(view["pomo_left"] / 5.0) * 5.0)
        if view["offline"]:
            ball_text = "--"
            ball_label = "离线"
        if self._expanded:
            sig = ("panel", ball_text, view["label"], view["color"], view["active"],
                   self._hover, tuple(view["rows"]), view["offline"], view["online"],
                   self._notice, view["confirm"], len(view["spark"]), view["spark"][-1:],
                   view["delta"])
        else:
            # 收起态只依赖球上真正可见的内容：每秒轮询不再触发无意义重绘。
            # 进度环按 5% 分档入签名——分数微动不会重绘，但环不会长期停在旧刻度。
            ring = round(ball_ratio * 20)
            sig = ("ball", ball_text, ball_label, ball_color, view["active"],
                   view["offline"], ring)
        if not force and sig == getattr(self, "_sig", None):
            return
        self._sig = sig
        ball = self._ball_image(ball_text, ball_label, ball_color, ball_ratio,
                                view["active"])
        img = self._compose_panel(view) if self._expanded else ball
        self._paint(img)

    def _paint(self, img):
        """把合成结果一次上屏（单独方法便于离屏预览/测试替换）。

        新旧两张 PhotoImage 同时持有：itemconfigure 换成新图后，如果旧图立刻被
        垃圾回收，tk 会先清掉那块像素再贴新图——1 秒一次的轮询下就是肉眼可见的
        闪一下。延迟释放旧图，换图就变成原子的。
        """
        # master 必须显式给：默认 root 是进程内第一个 Tk 实例；v1.15.1 起整进程
        # 只有一个常驻 root（开关只 withdraw/deiconify，不再销毁重建），
        # PhotoImage 始终属于同一解释器，不会再出现 image pyimageN doesn't exist。
        photo = ImageTk.PhotoImage(img, master=self.root)
        prev, self._photo = getattr(self, "_photo", None), photo
        self.canvas.itemconfigure(self._img_id, image=photo)
        if prev is not None:
            self._retired.append(prev)
            # 只留最近 3 张：足够覆盖一次合成上屏，又不会一直吃内存
            del self._retired[:-3]

    def _compose_panel(self, view):
        w, h = self._pw, self._ph
        img = self._panel_base_image()
        draw = ImageDraw.Draw(img)
        self._hotspots = []
        s = self._s

        draw.text((s(PAD), s(26)), "慧眸认知", font=_font(s(13), True), fill=TEXT + (255,), anchor="lm")
        dot_c = view["color"]
        draw.ellipse((s(PAD) + s(66), s(22), s(PAD) + s(74), s(30)), fill=dot_c + (255,))
        tip = "学习中" if view["active"] else "未开始"
        chip_w = int(draw.textlength(tip, font=_font(s(11), True))) + s(16)
        chip_x1 = w - s(48)
        chip_x0 = chip_x1 - chip_w
        if view["active"]:
            # 半透明底色在预渲染位图里要预先与底色混合（alpha 通道不会被 tk 合成）；
            # 文字用底色调暗，环色直接当字色会与底融为一体（绿底绿字看不清）
            chip_bg = _mix((27, 28, 35), view["color"], 0.26) + (255,)
            chip_fg = _mix(view["color"], (255, 255, 255), 0.55) + (255,)
        else:
            chip_bg = (48, 48, 56, 200)
            chip_fg = MUTED + (255,)
        draw.rounded_rectangle((chip_x0, s(16), chip_x1, s(36)), radius=s(10), fill=chip_bg)
        draw.text(((chip_x0 + chip_x1) // 2, s(26)), tip, font=_font(s(11), True),
                  fill=chip_fg, anchor="mm")
        close = (w - s(42), s(8), w - s(10), s(44))
        if self._hover == "collapse":
            draw.rounded_rectangle(close, radius=s(8), fill=(48, 48, 58, 255))
        draw.text(((close[0] + close[2]) // 2, (close[1] + close[3]) // 2), "—",
                  font=_font(s(15), True), fill=MUTED + (255,), anchor="mm")
        self._hotspots.append(close + ("collapse",))

        # 分数块
        score_txt = "%.1f" % view["score"] if self._data else "--"
        draw.text((s(PAD), s(92)), score_txt, font=_font(s(46), True),
                  fill=view["color"] + (255,), anchor="lm")
        score_w = draw.textlength(score_txt, font=_font(s(46), True))
        draw.text((s(PAD) + score_w + s(8), s(104)), "分", font=_font(s(12)),
                  fill=DIM + (255,), anchor="lm")
        sub = "连接中断" if not view["online"] and self._data else ("状态 · " + view["label"])
        draw.text((w - s(PAD), s(92)), sub, font=_font(s(12), True),
                  fill=(WARN + (255,)) if sub == "连接中断" else view["color"] + (255,), anchor="rm")
        meta_bits = []
        if view["blink"] is not None:
            meta_bits.append("眨眼 %.0f/分" % float(view["blink"]))
        if view["brightness"] is not None:
            meta_bits.append("光线 %.0f%%" % float(view["brightness"]))
        if view["extra_faces"]:
            meta_bits.append("同框 %d 人" % int(view["extra_faces"]))
        if meta_bits:
            draw.text((w - s(PAD), s(112)), " · ".join(meta_bits), font=_font(s(11)),
                      fill=DIM + (255,), anchor="rm")
        # 近 90 秒走势：比一条 0-100 的分数条信息量大得多（能看出在往上还是往下）
        self._draw_spark(draw, (s(PAD), s(128), w - s(PAD), s(182)), view)
        # 分数旁的趋势徽标：近 20 秒在涨还是在掉，一眼可比
        delta = view.get("delta")
        if delta is not None and abs(delta) >= 0.5:
            if delta > 0:
                mark, mcol = ("↑ %+.1f" % delta), view["color"]
            else:
                mark, mcol = ("↓ %+.1f" % delta), WARN
            draw.text((s(PAD) + score_w + s(46), s(92)), mark, font=_font(s(11), True),
                      fill=mcol + (255,), anchor="lm")

        # 操作按钮
        btn_y0, btn_y1 = s(196), s(240)
        half = (w - s(PAD) * 2 - s(10)) // 2
        b1 = (s(PAD), btn_y0, s(PAD) + half, btn_y1)
        b2 = (s(PAD) + half + s(10), btn_y0, w - s(PAD), btn_y1)
        if view["confirm"]:
            btn_txt = "确认结束 %.0fs" % view["confirm"]
        else:
            btn_txt = "结束学习" if view["active"] else "开始学习"
        self._button(draw, b1, btn_txt, primary=True, hot=self._hover == "session",
                     danger=view["active"])
        self._button(draw, b2, "停止番茄" if view["pomo_active"] else "开始番茄",
                     primary=False, hot=self._hover == "pomodoro")
        self._hotspots.append(b1 + ("session",))
        self._hotspots.append(b2 + ("pomodoro",))

        # 数据行：只显示有信息量的行——未开始学习时「0 分钟 / 未启动 / 未设定 / —」
        # 占掉八行里的五行，看起来像功能坏了；全部为空时改给一张引导卡。
        empty = set(view["empty_rows"])
        live_rows = [r for r in view["rows"] if r[1] not in empty]
        if not live_rows:
            tip_y = s(300)
            draw.rounded_rectangle((s(PAD), tip_y, w - s(PAD), tip_y + s(96)), radius=s(12),
                                   fill=(27, 28, 35, 255))
            draw.text((w // 2, tip_y + s(30)), "还没有开始学习", font=_font(s(13), True),
                      fill=TEXT + (255,), anchor="mm")
            draw.text((w // 2, tip_y + s(58)), "点上方「开始学习」，或开始一个番茄钟",
                      font=_font(s(11)), fill=MUTED + (255,), anchor="mm")
        rows_top = s(258)
        rows_bottom = h - s(88)
        row_h = min(s(30), (rows_bottom - rows_top) / max(1, len(live_rows)))
        y = rows_top
        for row in live_rows:
            if row[0] == "text":
                _, label, value = row
                draw.text((s(PAD), y), label, font=_font(s(11)), fill=MUTED + (255,), anchor="lm")
                draw.text((w - s(PAD), y), value, font=_font(s(12), True),
                          fill=TEXT + (255,), anchor="rm")
            else:
                _, label, ratio, value = row
                draw.text((s(PAD), y), label, font=_font(s(11)), fill=MUTED + (255,), anchor="lm")
                value_font = _font(s(12), True)
                value_w = int(draw.textlength(value, font=value_font))
                draw.text((w - s(PAD), y), value, font=value_font, fill=TEXT + (255,), anchor="rm")
                # 进度条夹在标签与数值之间，数值再长也不会压条
                bar_x0 = s(PAD) + s(74)
                bar_x1 = max(bar_x0 + s(36), w - s(PAD) - value_w - s(10))
                by0, by1 = y - s(2), y + s(2)
                draw.rounded_rectangle((bar_x0, by0, bar_x1, by1), radius=s(2), fill=(46, 46, 54, 255))
                if ratio:
                    bar_color = WARN if label == "分心风险" else ACCENT
                    draw.rounded_rectangle((bar_x0, by0, bar_x0 + (bar_x1 - bar_x0) * min(1.0, ratio), by1),
                                           radius=s(2), fill=bar_color + (255,))
            y += row_h
            draw.line((s(PAD), y - row_h / 2, w - s(PAD), y - row_h / 2), fill=(30, 30, 36, 160),
                      width=max(1, s(1)))

        # 底部
        foot_y0, foot_y1 = h - s(78), h - s(34)
        footer = (s(PAD), foot_y0, w - s(PAD), foot_y1)
        self._button(draw, footer, "打开主界面", primary=False, hot=self._hover == "main")
        self._hotspots.append(footer + ("main",))
        note = self._notice or "双击面板空白处打开主界面 · 右键更多"
        draw.text((w // 2, h - s(20)), note, font=_font(s(10)),
                  fill=(ACCENT + (255,)) if self._notice else DIM + (255,), anchor="mm")

        return img

    def _draw_spark(self, draw, box, view):
        """面板走势图：折线 + 面积填充 + 末端亮点；样本不足时给一句引导语。

        底色不透明，面积填充用预混色（不用 alpha 合成），省一次整图 composite。
        """
        s = self._s
        x0, y0, x1, y1 = box
        bg = (24, 25, 31)
        draw.rounded_rectangle((x0, y0, x1, y1), radius=s(8), fill=bg + (255,))
        spark = view.get("spark") or []
        if len(spark) < 2:
            hint = "开始学习后显示近 90 秒走势" if not view["active"] else "正在采样，请稍候…"
            draw.text(((x0 + x1) // 2, (y0 + y1) // 2), hint,
                      font=_font(s(10)), fill=DIM + (255,), anchor="mm")
            return
        color = view["color"]
        pad_x, pad_y = s(8), s(10)
        # 右侧给"近 90 秒"字样留位：折线末端不许画到标注底下，否则末端点会被字压住
        tag_w = int(draw.textlength("近 90 秒", font=_font(s(9))))
        left, right = x0 + pad_x, x1 - pad_x - tag_w - s(4)
        top, bottom = y0 + pad_y, y1 - pad_y
        lo, hi = float(min(spark)), float(max(spark))
        span = max(4.0, hi - lo)          # 至少 4 分跨度，避免噪声被放大成剧烈波动
        n = len(spark)
        pts = []
        for i, v in enumerate(spark):
            px = left + (right - left) * i / (n - 1)
            py = bottom - (bottom - top) * (float(v) - lo) / span
            pts.append((px, min(bottom, max(top, py))))
        draw.polygon(pts + [(right, bottom), (left, bottom)],
                     fill=_mix(bg, color, 0.20) + (255,))
        draw.line(pts, fill=color + (255,), width=max(1, s(2)), joint="curve")
        ex, ey = pts[-1]
        dot = max(2, s(3))
        draw.ellipse((ex - dot, ey - dot, ex + dot, ey + dot), fill=color + (255,))
        draw.text((x1 - s(8), y0 + s(10)), "近 90 秒", font=_font(s(9)),
                  fill=DIM + (255,), anchor="rm")
        if len(spark) < 12:
            # 样本太少时补一句，避免一条孤零零的折线看起来像出错
            draw.text((x0 + pad_x, y1 - s(9)), "刚起步", font=_font(s(9)),
                      fill=DIM + (255,), anchor="lm")

    def _button(self, draw, rect, text, primary, hot, danger=False):
        s = self._s
        if primary:
            base_rgb = DANGER if danger else ACCENT
            bg = _mix(base_rgb, (255, 255, 255), 0.14) if hot else base_rgb
            bg = bg + (255,)
            fg = (16, 16, 20, 255)
        else:
            bg = (58, 58, 70, 255) if hot else (40, 40, 48, 255)
            fg = TEXT + (255,)
        draw.rounded_rectangle(rect, radius=s(10), fill=bg)
        if hot:
            outline = (255, 255, 255, 60) if primary else (ACCENT + (110,))
            draw.rounded_rectangle(rect, radius=s(10), outline=outline, width=max(1, s(1)))
        draw.text(((rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2), text,
                  font=_font(s(12), True), fill=fg, anchor="mm")


def run_widget(base_url, opener=None):
    """便捷入口：构造并运行（run_app.py 亦可用直接方式调用）。"""
    FloatingWidget(base_url, opener=opener).run()
