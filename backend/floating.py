# -*- coding: utf-8 -*-
"""桌面悬浮窗：置顶小圆球实时显示注意力分数（零依赖，tkinter 标准库实现）。

形态与交互（用户口径）：
  · 圆形小窗悬浮在所有应用顶部（网课/写作业时一直可见当前分数）
  · 单击圆球 → 展开竖排详情小面板（分数/状态/时长/番茄钟/目标/表情/键鼠/风险）
  · 详情面板双击 → 重新打开完整仪表盘主窗口；面板右上「—」单击收起
  · 圆球可按住拖动换位置；右键菜单：回主界面 / 收起 / 退出悬浮窗

实现约束：
  · tkinter 不允许跨线程操作 UI：数据由后台线程每 1 秒轮询 /api/live
    （只取数值快照，无画面），经 queue 交给 tkinter 主循环 after() 渲染
  · 圆形外观用 transparentcolor 抠掉四角；圆球与面板所有 UI 操作都在
    自身的 tkinter 线程内完成，由 run_app.py 以独立线程启动
"""
import json
import queue
import threading
import time
import tkinter as tk
import urllib.request

# 与前端设计令牌一致（Linear/Geist 中性暗色）
BG_KEY = "#010101"        # 抠透明用的关键色（几乎全黑但非纯黑）
PANEL_BG = "#111114"
PANEL_BG2 = "#17171b"
LINE = "#202024"
TEXT = "#f4f4f5"
MUTED = "#a1a1aa"
DIM = "#71717a"
ACCENT = "#2dd4bf"

STATE_COLORS = {
    "focused": "#22c55e",
    "normal": "#38bdf8",
    "distracted": "#f59e0b",
    "fatigued": "#ef4444",
    "away": "#71717a",
    "unknown": "#52525b",
}
STATE_LABELS = {
    "focused": "专注", "normal": "一般", "distracted": "分心",
    "fatigued": "疲劳", "away": "离开", "unknown": "等待",
}

BALL = 96          # 圆球直径
PANEL_W, PANEL_H = 300, 600   # 展开面板（v1.7.3 整体放大：字体/间距同步加大）
_STOP_SENTINEL = "__stop__"    # 关闭悬浮窗的队列哨兵（request_stop → UI 线程销毁窗口）


def _fmt_clock(sec):
    sec = max(0, int(sec or 0))
    return "%02d:%02d" % (sec // 60, sec % 60)


def _fmt_dur(sec):
    sec = max(0, int(sec or 0))
    m = sec // 60
    return "%.1f 小时" % (m / 60.0) if m >= 60 else "%d 分钟" % m


class FloatingWidget:
    """悬浮窗实例：run_app.py 在服务就绪后以独立线程调用 run()。"""

    def __init__(self, base_url, opener=None):
        self.base_url = base_url.rstrip("/")
        self.opener = opener            # 双击详情时打开主界面的回调
        self._q = queue.Queue()
        self._data = {}
        self._expanded = False
        self._drag = None               # 拖动起点 {"x":..,"y":..,"wx":..,"wy":..,"moved":False}
        self._stop_flag = False         # 数据轮询线程退出标志
        self._root = None               # run() 内创建；request_stop 可能早于 run 调用
        self._last_ball = None          # 圆球上次渲染值（去抖：值不变不重绘）
        self._pre_expand = None         # 展开前的球位置（收起时还原，避免抽动）

    def request_stop(self):
        """请求关闭悬浮窗（可在任意线程调用）：数据线程停止轮询，
        UI 线程经队列收到哨兵后销毁窗口（tkinter 只能在自身线程操作 UI）。"""
        self._stop_flag = True
        self._q.put(_STOP_SENTINEL)

    # ---------------- 数据线程 ----------------
    def _poll_loop(self):
        while not self._stop_flag:
            snap = None
            try:
                with urllib.request.urlopen(self.base_url + "/api/live", timeout=2) as r:
                    snap = json.loads(r.read().decode("utf-8", "ignore")).get("session") or {}
            except Exception:
                snap = None
            self._q.put(snap)
            time.sleep(1.0)

    # ---------------- UI ----------------
    def run(self):
        self.root = tk.Tk()
        self.root.overrideredirect(True)          # 无标题栏/边框
        self.root.attributes("-topmost", True)    # 悬浮在所有应用之上
        self.root.configure(bg=BG_KEY)            # 根窗口底色=键色：未铺控件处透明（否则展开后露白块）
        self.root.attributes("-transparentcolor", BG_KEY)
        self.root.resizable(False, False)
        sw = self.root.winfo_screenwidth()
        # 默认靠右但预留展开余量：展开面板以球为中心需两侧各 PANEL_W/2
        self.root.geometry("+%d+%d" % (sw - BALL - 200, 130))

        # ---- 圆球层（place 锚定：展开/收起时球的屏幕位置保持不动）----
        self.ball = tk.Canvas(self.root, width=BALL, height=BALL,
                              bg=BG_KEY, highlightthickness=0)
        self.ball.place(x=0, y=0)
        self._ring = self.ball.create_oval(6, 6, BALL - 6, BALL - 6,
                                           fill=STATE_COLORS["unknown"], outline="")
        self._ball_score = self.ball.create_text(
            BALL // 2, BALL // 2 - 8, text="--", fill=TEXT,
            font=("Segoe UI", 21, "bold"))
        self._ball_state = self.ball.create_text(
            BALL // 2, BALL // 2 + 16, text="等待", fill="#04121a",
            font=("Microsoft YaHei", 10, "bold"))

        # 事件：拖动 / 单击展开 / 右键菜单（拖拽用屏幕坐标，见 _on_motion）
        self.ball.configure(cursor="hand2")
        self.ball.bind("<ButtonPress-1>", self._on_press)
        self.ball.bind("<B1-Motion>", self._on_motion)
        self.ball.bind("<ButtonRelease-1>", self._on_release)
        self.ball.bind("<Button-3>", self._on_menu)

        # ---- 详情面板（初始隐藏；展开时 place 到球下方）----
        self.panel = tk.Frame(self.root, bg=PANEL_BG, bd=0,
                              highlightbackground=LINE, highlightthickness=1)
        head = tk.Frame(self.panel, bg=PANEL_BG2)
        tk.Label(head, text="慧眸认知", bg=PANEL_BG2, fg=TEXT,
                 font=("Microsoft YaHei", 12, "bold")).pack(side="left", padx=(14, 0), pady=8)
        collapse = tk.Label(head, text="—", bg=PANEL_BG2, fg=MUTED,
                            font=("Segoe UI", 13, "bold"), cursor="hand2")
        collapse.pack(side="right", padx=10)
        collapse.bind("<Button-1>", lambda e: self._set_expand(False))
        head.pack(fill="x")

        big = tk.Frame(self.panel, bg=PANEL_BG)
        self._p_score = tk.Label(big, text="--", bg=PANEL_BG, fg=ACCENT,
                                 font=("Segoe UI", 40, "bold"))
        self._p_score.pack(pady=(12, 0))
        self._p_state = tk.Label(big, text="等待数据", bg=PANEL_BG, fg=MUTED,
                                 font=("Microsoft YaHei", 12))
        self._p_state.pack(pady=(0, 8))
        big.pack(fill="x")

        tk.Frame(self.panel, height=1, bg=LINE).pack(fill="x", padx=10)
        body = tk.Frame(self.panel, bg=PANEL_BG)
        self._rows = {}
        for key, label in (("study", "专注时长"), ("streak", "连续专注"),
                           ("pomo", "番茄钟"), ("goal", "目标进度"),
                           ("expr", "表情"), ("input", "键鼠"), ("risk", "分心风险")):
            row = tk.Frame(body, bg=PANEL_BG)
            tk.Label(row, text=label, bg=PANEL_BG, fg=MUTED,
                     font=("Microsoft YaHei", 11)).pack(side="left", padx=(14, 0), pady=7)
            val = tk.Label(row, text="--", bg=PANEL_BG, fg=TEXT,
                           font=("Microsoft YaHei", 11, "bold"))
            val.pack(side="right", padx=14)
            row.pack(fill="x")
            tk.Frame(body, height=1, bg=LINE).pack(fill="x", padx=10)
            self._rows[key] = (label, val)
        body.pack(fill="both", expand=True)
        tip = tk.Label(self.panel, text="双击空白处打开主界面", bg=PANEL_BG, fg=DIM,
                       font=("Microsoft YaHei", 9))
        tip.pack(pady=(0, 10))
        # 面板内任意位置双击 → 回主界面（递归绑定所有子控件）
        def _bind_dbl(widget):
            widget.bind("<Double-Button-1>", self._open_main)
            for child in widget.winfo_children():
                _bind_dbl(child)
        _bind_dbl(self.panel)

        # 右键菜单
        self.menu = tk.Menu(self.root, tearoff=0, bg=PANEL_BG2, fg=TEXT,
                            activebackground=PANEL_BG, activeforeground=ACCENT)
        self.menu.add_command(label="回主界面", command=self._open_main)
        self.menu.add_command(label="展开 / 收起", command=lambda: self._set_expand(not self._expanded))
        self.menu.add_separator()
        self.menu.add_command(label="退出悬浮窗", command=self.root.destroy)

        threading.Thread(target=self._poll_loop, daemon=True,
                         name="huimou-floating-poll").start()
        self.root.after(300, self._drain_queue)
        self.root.mainloop()

    # ---- 展开 / 收起 ----
    def _set_expand(self, expand):
        """展开/收起面板。展开时面板以球为中心（窗口居中于球，球保持在
        窗口顶部中央），若超出屏幕边缘则整体钳位（球随之微移，收起时还原）；
        收起时恢复展开前记录的球位置——双击打开主界面时球不会抽动。"""
        self._expanded = expand
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        bx = self.root.winfo_x() + self.ball.winfo_x()   # 球当前屏幕坐标
        by = self.root.winfo_y() + self.ball.winfo_y()
        if expand:
            if self._pre_expand is None:
                self._pre_expand = (bx, by)
            wx = max(0, min(bx + BALL // 2 - PANEL_W // 2, sw - PANEL_W - 2))
            wy = max(0, min(by, sh - PANEL_H - 2))
            self.ball.place(x=(PANEL_W - BALL) // 2, y=0)   # 球在窗口顶部居中
            self.panel.place(x=0, y=BALL, width=PANEL_W, height=PANEL_H - BALL)
            self.root.geometry("%dx%d+%d+%d" % (PANEL_W, PANEL_H, wx, wy))
        else:
            self.panel.place_forget()
            self.ball.place(x=0, y=0)
            bx, by = self._pre_expand or (bx, by)
            self._pre_expand = None
            wx = max(0, min(bx, sw - BALL - 2))
            wy = max(0, min(by, sh - BALL - 2))
            self.root.geometry("%dx%d+%d+%d" % (BALL, BALL, wx, wy))

    def _open_main(self, event=None):
        if self.opener:
            try:
                self.opener()
            except Exception:
                pass
        self._set_expand(False)

    # ---- 拖动与点击 ----
    def _on_press(self, ev):
        # 记录屏幕坐标（ev.x_root）：拖动窗口时组件相对坐标不变、屏幕坐标才真实反映移动量
        self._drag = {"sx": ev.x_root, "sy": ev.y_root,
                      "wx": self.root.winfo_x(), "wy": self.root.winfo_y(),
                      "moved": False}

    def _on_motion(self, ev):
        if not self._drag:
            return
        dx = ev.x_root - self._drag["sx"]
        dy = ev.y_root - self._drag["sy"]
        if abs(dx) > 5 or abs(dy) > 5:
            self._drag["moved"] = True
        if self._drag["moved"]:
            self.root.geometry("+%d+%d" % (self._drag["wx"] + dx, self._drag["wy"] + dy))

    def _on_release(self, ev):
        moved = bool(self._drag and self._drag["moved"])
        self._drag = None
        if not moved:
            self._set_expand(not self._expanded)   # 单击圆球 = 展开/收起

    def _on_menu(self, ev):
        try:
            self.menu.tk_popup(ev.x_root, ev.y_root)
        finally:
            self.menu.grab_release()

    # ---- 数据渲染（tkinter 线程内） ----
    def _drain_queue(self):
        try:
            while True:
                item = self._q.get_nowait()
                if item == _STOP_SENTINEL:
                    self.root.destroy()
                    return
                self._data = item or {}
                self._render()
        except queue.Empty:
            pass
        except Exception:
            self._data = {}
        if not self._stop_flag:
            self.root.after(400, self._drain_queue)

    def _set_ball(self, score, label, color):
        """仅当显示值变化时才重配画布：transparentcolor 窗口重绘会引起闪烁，
        空闲时分数几乎不动，跳过无效重绘可消除"鼠标一移就抽搐"的观感。"""
        key = (score, label, color)
        if key == self._last_ball:
            return
        self._last_ball = key
        self.ball.itemconfigure(self._ring, fill=color)
        self.ball.itemconfigure(self._ball_score, text=score)
        self.ball.itemconfigure(self._ball_state, text=label)

    def _render(self):
        d = self._data
        if not d:
            self._set_ball("--", "离线", STATE_COLORS["unknown"])
            return
        state = d.get("state") or "unknown"
        color = STATE_COLORS.get(state, STATE_COLORS["unknown"])
        # 始终显示实时分数（评分链路在未开会话时也在运行），会话中是主要场景
        score = "%.1f" % (d.get("score") or 0.0)
        label = STATE_LABELS.get(state, state)
        self._set_ball(score, label, color)

        self._p_score.configure(text=score, fg=color)
        self._p_state.configure(text=label + (" · 学习中" if d.get("session_active") else " · 未开始会话"),
                                fg=color if d.get("session_active") else MUTED)

        pomo = d.get("pomodoro") or {}
        if pomo.get("active"):
            pomo_txt = ("休息 " if pomo.get("phase") == "break" else "专注 ") + \
                _fmt_clock(pomo.get("remaining"))
        elif pomo.get("cycle"):
            pomo_txt = "完成 %d 个" % pomo.get("cycle")
        else:
            pomo_txt = "未启动"
        goal = d.get("goal") or {}
        expr = d.get("expression") or {}
        fc = d.get("forecast") or {}
        values = {
            "study": _fmt_dur(d.get("study_time")),
            "streak": _fmt_clock(d.get("focus_streak")),
            "pomo": pomo_txt,
            "goal": ("%.0f%%" % ((goal.get("progress") or 0) * 100)) if goal else "未设定",
            "expr": expr.get("label_cn") or "中性",
            "input": "%d 次/分" % round((d.get("input") or {}).get("rate") or 0),
            "risk": ("%.0f%%" % (fc.get("risk") * 100)) if isinstance(fc.get("risk"), (int, float)) else "--",
        }
        for key, (_label, widget) in self._rows.items():
            widget.configure(text=values.get(key, "--"))
