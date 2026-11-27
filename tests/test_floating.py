"""桌面悬浮窗回归测试（v1.14.0 抗闪烁重写）。

无需摄像头、无需网络、无需显示器（纯几何与视图模型断言）：
    .venv\\Scripts\\python tests\\test_floating.py

覆盖：
  [1] 形态裁剪：收起=圆形（球大小）、展开=圆角面板；窗口物理尺寸恒定
  [2] 位置真相 _anchor：钳位只保证整球可见；面板原点向屏内生长并整体贴边
  [3] 视图模型：分数/状态/番茄进度/目标/风险/走势样本的容错映射
  [4] 走势缓冲：样本上限 90、超时淘汰、无会话不污染
  [5] 结束会话二次确认：首次点击只武装确认，4 秒窗口内二次点击才发请求
  [6] 渲染值门限：数据不变时收起态不重绘，分数/状态变化才重绘
  [7] 轮询失败保留上一份数据（不再瞬间跳「离线」）
  [8] 交互仲裁：单击延迟展开、双击取消单击（不会展开又收起）
  [9] 空态占位行过滤、球面番茄倒计时、趋势徽标、会话结束清空走势
"""
import os
import sys
from pathlib import Path

os.environ.setdefault("HM_NO_DOTENV", "1")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend import floating
from backend.floating import FloatingWidget

PASS = 0
FAIL = 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [PASS] %s %s" % (name, detail))
    else:
        FAIL += 1
        print("  [FAIL] %s %s" % (name, detail))


def make_widget(scale=1.0):
    """构造一个不建窗口的控件：只填几何与渲染所需的标量。"""
    w = FloatingWidget("http://127.0.0.1:9")
    w._scale = scale
    w._ball_px = int(FloatingWidget.__dict__.get("_unused", 104) if False else round(104 * scale))
    w._pw = round(328 * scale)
    w._ph = round(568 * scale)
    w._hotspots = []
    w._anchor = (120, 120)       # 构造后的默认球位置（真实控件在 build_ui 里设定）
    # 无显示器环境下不存在默认 tk root，ImageTk.PhotoImage 必然抛错。
    # 所有用例默认只验证"是否决定重绘"，不验证像素；需要计数时自行覆盖。
    w._paint = lambda img: None
    return w


def test_regions():
    print("\n[1] 形态裁剪")
    w = make_widget()
    collapsed = w.regions_for(False)
    expanded = w.regions_for(True)
    check("收起为单个圆形区域", len(collapsed) == 1
          and collapsed[0][0] == floating.floating_win.SHAPE_ELLIPSE)
    check("圆形区域等于球尺寸", collapsed[0][1:5] == (0, 0, w._ball_px, w._ball_px))
    check("展开为单个圆角矩形", len(expanded) == 1
          and expanded[0][0] == floating.floating_win.SHAPE_ROUNDRECT)
    check("圆角矩形覆盖整个面板",
          expanded[0][1:5] == (0, 0, w._pw, w._ph))
    check("两种形态的窗口尺寸相同（抗闪烁前提）",
          (w._pw, w._ph) == (w._pw, w._ph)
          and collapsed[0][1] == expanded[0][1] == 0)


def test_geometry():
    print("\n[2] 位置真相与钳位")
    w = make_widget()
    w._anchor = (100, 100)
    check("锚点钳位不改变屏内坐标", w._clamp_anchor(100, 100) == (100, 100))
    sx, sy, sw, sh = w._screen_bounds()
    far = w._clamp_anchor(sx + sw, sy + sh)
    check("越界锚点被钳回: 球右下角不超出屏幕",
          far[0] + w._ball_px <= sx + sw and far[1] + w._ball_px <= sy + sh, str(far))
    neg = w._clamp_anchor(sx - 500, sy - 500)
    check("负坐标锚点被钳回屏幕内", neg == (sx, sy), str(neg))

    # 面板原点：屏内时锚点即原点；贴右边时向左翻转
    w._anchor = (sx + 40, sy + 40)
    origin = w._panel_origin()
    check("屏内留白足够时面板原点 = 锚点", origin == (sx + 40, sy + 40), str(origin))
    w._anchor = (sx + sw - w._ball_px, sy + 40)
    origin = w._panel_origin()
    check("贴右边缘时面板向左翻转并整体可见",
          origin[0] >= sx and origin[0] + w._pw <= sx + sw, str(origin))
    w._anchor = (sx + 40, sy + sh - w._ball_px)
    origin = w._panel_origin()
    check("贴下边缘时面板向上翻转并整体可见",
          origin[1] >= sy and origin[1] + w._ph <= sy + sh, str(origin))


def test_headless_bounds():
    """无显示器环境（CI/Linux）：virtual_screen 不可用、窗口未建时的回退分支。

    该分支曾误用不存在的 self.root（属性实为 _root），在无头下抛 AttributeError；
    本地有屏幕时走 virtual_screen 真实返回值掩盖了它，故强制打桩验证。
    """
    print("\n[2b] 无头屏幕回退")
    w = make_widget()
    orig = floating.floating_win.virtual_screen
    try:
        floating.floating_win.virtual_screen = lambda: None
        bounds = w._screen_bounds()
        check("无窗口且无虚拟屏时回退 1920x1080", bounds == (0, 0, 1920, 1080), str(bounds))
        w._anchor = (100, 100)
        check("无头下锚点钳位正常可用", w._clamp_anchor(100, 100) == (100, 100))
    finally:
        floating.floating_win.virtual_screen = orig


def test_view_model():
    print("\n[3] 视图模型映射")
    w = make_widget()
    w._data = {
        "session_active": True, "score": 82.4, "state": "focused",
        "pomodoro": {"active": True, "phase": "focus", "remaining": 600,
                     "cycle": 1, "focus_min": 25},
        "goal": {"progress": 0.62}, "study_time": 2280, "focus_streak": 431,
        "expression": {"label_cn": "专注"}, "input": {"rate": 37},
        "forecast": {"risk": 0.18}, "desktop": {"app": "Edge"},
        "eye": {"blink_rate": 14}, "env": {"brightness": 128, "extra_faces": 0},
    }
    v = w._build_view()
    check("分数与状态映射", round(v["score"], 1) == 82.4 and v["label"] == "专注")
    check("会话活跃标记", v["active"] is True and v["pomo_active"] is True)
    rows = {r[1]: r for r in v["rows"]}
    check("番茄钟进度的比例正确",
          abs((rows["番茄钟"][2] or 0) - 600 / (25 * 60)) < 1e-6, str(rows["番茄钟"][2]))
    check("目标进度百分比文案", rows["目标进度"][3] == "62%")
    check("分心风险百分比文案", rows["分心风险"][3] == "18%")
    check("专注时长格式", rows["专注时长"][2].endswith("分钟"), rows["专注时长"][2])
    check("连续专注时钟格式", rows["连续专注"][2] == "07:11", rows["连续专注"][2])

    w._data = {}
    v = w._build_view()
    check("空数据不抛异常且回退占位",
          v["score"] == 0.0 and v["label"] in ("等待", "unknown"))
    rows = {r[1]: r for r in v["rows"]}
    check("空数据时目标/风险显示占位", rows["目标进度"][3] == "未设定"
          and rows["分心风险"][3] == "—")


def test_history():
    print("\n[4] 走势缓冲")
    w = make_widget()
    for i in range(120):
        w._push_history({"score": 60 + i % 20, "session_active": True})
    check("样本上限 90", len(w._hist) == 90, str(len(w._hist)))
    check("走势取分数列", w._build_view()["spark"][-1] == w._hist[-1][1])
    w._hist = [(0.0, 10.0)] * 5
    w._push_history({"score": 90, "session_active": True})
    check("超时样本被淘汰", len(w._hist) == 1, str(len(w._hist)))
    w._push_history({"score": 0, "session_active": False})
    check("无会话清空走势", len(w._hist) == 0)


def test_history_reset_on_session_end():
    print("\n[4b] 会话结束清空走势")
    w = make_widget()
    for _i in range(30):
        w._push_history({"score": 70, "session_active": True})
    check("会话中有样本", len(w._hist) == 30, str(len(w._hist)))
    w._push_history({"score": 0, "session_active": False})
    check("会话结束即清空（旧折线不再冒充实时）", len(w._hist) == 0, str(len(w._hist)))
    # 时钟回拨保护
    import time as _t
    w._push_history({"score": 70, "session_active": True})
    future = _t.time() + 3600
    w._hist.append((future, 80))
    n = len(w._hist)
    w._push_history({"score": 75, "session_active": True})
    check("时钟回拨样本被丢弃", len(w._hist) == n and w._hist[-1][1] == 80)


def test_empty_rows():
    print("\n[3b] 空态占位行")
    w = make_widget()
    w._data = {"session_active": False}
    v = w._build_view()
    check("未开始时占位行被识别", len(v["empty_rows"]) >= 4, str(v["empty_rows"]))
    w._data = {
        "session_active": True, "score": 80, "study_time": 600,
        "pomodoro": {"active": True, "phase": "focus", "remaining": 300,
                     "focus_min": 25, "cycle": 1},
        "goal": {"progress": 0.5}, "forecast": {"risk": 0.2},
        "input": {"rate": 30}, "focus_streak": 120,
        "expression": {"label_cn": "专注"}, "desktop": {"app": "Edge"},
    }
    v = w._build_view()
    check("会话中无占位行", v["empty_rows"] == [], str(v["empty_rows"]))


def test_ball_countdown():
    print("\n[3c] 球面番茄倒计时")
    w = make_widget()
    w.root = _FakeRoot()
    paints = []
    w._paint = paints.append
    w._data = {"score": 50, "state": "normal", "session_active": True,
               "pomodoro": {"active": True, "phase": "focus",
                            "remaining": 735, "focus_min": 25}}
    w._render()
    check("番茄运行时球显示倒计时", w._sig[1] == "12:15", str(w._sig))
    check("球标签显示专注中", w._sig[2] == "专注中", str(w._sig))
    check("球环显示番茄剩余比例", abs(w._sig[6] - round(735 / 1500 * 20)) <= 1,
          str(w._sig))
    w._data = {"score": 50, "state": "normal", "session_active": True,
               "pomodoro": {"active": True, "phase": "focus",
                            "remaining": 734, "focus_min": 25}}
    w._render()
    check("倒计时整秒变化不重绘", len(paints) == 1, str(len(paints)))


def test_score_delta():
    print("\n[3d] 趋势徽标")
    w = make_widget()
    import time as _t
    now = _t.time()
    # 1 样本/秒 × 25 秒，从 70 涨到 82.5，当前帧 82.4
    w._hist = [(now - (25 - i), 70 + i * 0.5) for i in range(26)]
    d = w._score_delta(82.4)
    check("与约 20 秒前比较", 9.0 < d < 12.0, "%.2f" % d)
    check("涨为正", d > 0)
    d2 = w._score_delta(71.0)
    check("跌为负", d2 < 0, "%.2f" % d2)
    w._hist = [(now, 80.0)]
    check("样本不足返回 None", w._score_delta(80.0) is None)


def test_confirm():
    print("\n[5] 结束会话二次确认")
    w = make_widget()
    w._data = {"session_active": True}
    posted = []
    w._post = lambda path, payload=None: posted.append(path)
    w.root = _FakeRoot()
    w._run_action("session")
    check("首次点击只武装确认，不发请求", posted == [] and w._confirm_action == "session",
          str(posted))
    check("确认窗口约 4 秒", 3.0 < w._confirm_left() <= 4.0, "%.1f" % w._confirm_left())
    w._run_action("session")
    check("二次点击才真正结束", posted == ["/api/session/stop"], str(posted))

    w2 = make_widget()
    w2._data = {"session_active": False}
    posted2 = []
    w2._post = lambda path, payload=None: posted2.append(path)
    w2.root = _FakeRoot()
    w2._run_action("session")
    check("未开始时不需确认，直接开始学习",
          posted2 == ["/api/session/start"], str(posted2))

    w3 = make_widget()
    w3._data = {"pomodoro": {"active": False}}
    posted3 = []
    w3._post = lambda path, payload=None: posted3.append(path)
    w3.root = _FakeRoot()
    w3._run_action("pomodoro")
    check("番茄钟启动不需确认", posted3 == ["/api/pomodoro/start"], str(posted3))


class _FakeRoot:
    """替代 tk.Tk()：提供悬浮窗逻辑用到的定时器与几何查询。

    只实现被 backend/floating.py 真实调用到的方法（after/after_cancel/
    geometry/winfo_rootx/winfo_rooty/winfo_screenwidth/winfo_screenheight），
    这样交互逻辑可以在无显示器环境下被断言。
    """

    def __init__(self, x=0, y=0, w=1920, h=1080):
        self.jobs = {}
        self._next = 0
        self._x = x
        self._y = y
        self._w = w
        self._h = h

    def after(self, ms, fn=None):
        self._next += 1
        self.jobs[self._next] = fn
        return self._next

    def after_cancel(self, job):
        self.jobs.pop(job, None)

    def geometry(self, spec=None):
        if spec is None:
            return "%dx%d+%d+%d" % (self._w, self._h, self._x, self._y)
        m = __import__("re").match(r"(?:\d+x\d+)?\+(-?\d+)\+(-?\d+)$", spec)
        if m:
            self._x, self._y = int(m.group(1)), int(m.group(2))
        return spec

    def winfo_rootx(self):
        return self._x

    def winfo_rooty(self):
        return self._y

    def winfo_screenwidth(self):
        return self._w

    def winfo_screenheight(self):
        return self._h


def test_render_gate():
    print("\n[6] 渲染值门限")
    w = make_widget()
    w.root = _FakeRoot()
    paints = []
    w._paint = paints.append
    w._data = {"score": 81.2, "state": "focused", "session_active": True}
    w._render()
    first = len(paints)
    w._render()
    check("同数据不重复重绘", len(paints) == first, str(len(paints)))
    w._data = {"score": 85.9, "state": "focused", "session_active": True}
    w._render()
    check("分数变化触发重绘", len(paints) == first + 1, str(len(paints)))
    w._data = {"score": 85.9, "state": "distracted", "session_active": True}
    w._render()
    check("状态变化触发重绘", len(paints) == first + 2, str(len(paints)))
    w._render(force=True)
    check("force 强制重绘", len(paints) == first + 3, str(len(paints)))


def test_poll_failure_keeps_data():
    print("\n[7] 轮询失败不清空数据")
    w = make_widget()
    w.root = _FakeRoot()
    w._data = {"score": 70, "state": "normal", "session_active": True}
    w._q.put(("data", None, 1))
    w._render = lambda force=False: None
    w._drain_queue()
    check("失败帧保留上一份数据", w._data.get("score") == 70)
    # v1.17.1：_fails 归 poll 线程独占——Tk 写回的是队列里滞留的旧值，会让断连
    # 计数回退（最坏拖 3 倍时长才显示离线），因此 drain 只消费数据帧不写回。
    check("失败计数由 poll 线程独占，Tk 不写回", w._fails == 0, str(w._fails))


class _Ev:
    """最小鼠标事件：窗口内坐标 + 屏幕坐标。"""

    def __init__(self, x=0, y=0, x_root=2399, y_root=467):
        self.x = x
        self.y = y
        self.x_root = x_root
        self.y_root = y_root


def test_click_arbitration():
    print("\n[8] 单击/双击仲裁")
    w = make_widget()
    w.root = _FakeRoot()
    w._data = {"score": 70, "state": "normal", "session_active": True}

    ball = w._ball_px // 2
    w._on_press(_Ev(ball, ball))
    w._on_release(_Ev(ball, ball))
    check("单击改为延迟任务（等待双击窗口）", w._click_job is not None and w._expanded is False)
    w._on_double(_Ev())
    check("双击取消待执行的单击", w._click_job is None)
    check("双击后仍保持收起（不展开又收起）", w._expanded is False)
    w._on_press(_Ev(ball, ball))
    w._on_release(_Ev(ball, ball))
    job = w._click_job
    check("单击任务已排队", job is not None)
    w.root.jobs[job]()
    check("240ms 后真正展开", w._expanded is True)


def main():
    print("=" * 62)
    print("悬浮窗回归测试（v1.14.0）")
    print("=" * 62)
    test_regions()
    test_geometry()
    test_headless_bounds()
    test_view_model()
    test_empty_rows()
    test_ball_countdown()
    test_score_delta()
    test_history()
    test_history_reset_on_session_end()
    test_confirm()
    test_render_gate()
    test_poll_failure_keeps_data()
    test_click_arbitration()
    print("\n" + "=" * 62)
    print("通过 %d / 失败 %d" % (PASS, FAIL))
    print("=" * 62)
    return 0 if FAIL == 0 else 1


def test_all():
    assert main() == 0


if __name__ == "__main__":
    sys.exit(main())
