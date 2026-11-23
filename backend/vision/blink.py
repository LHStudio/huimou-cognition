"""眨眼检测与疲劳指标（EAR / PERCLOS / 眨眼频率）。

- EAR(Eye Aspect Ratio)：眼睛纵横比，睁眼 ~0.28-0.35，闭眼 <0.18。
- 眨眼：EAR 低于阈值并快速恢复（40ms~800ms）计一次眨眼。
- PERCLOS：滑动窗口内闭眼帧占比，公认的疲劳驾驶指标，同样适用于学习疲劳。
"""
from collections import deque

# 6 点 EAR 关键点: (外眼, 上1, 上2, 内眼, 下2, 下1)
RIGHT_EYE = (33, 160, 158, 133, 153, 144)
LEFT_EYE = (362, 385, 387, 263, 373, 380)


def _dist(pts, i, j):
    dx = float(pts[i, 0]) - float(pts[j, 0])
    dy = float(pts[i, 1]) - float(pts[j, 1])
    return (dx * dx + dy * dy) ** 0.5


def compute_ear(pts):
    """双眼 EAR 平均。"""
    vals = []
    for eye in (RIGHT_EYE, LEFT_EYE):
        p1, p2, p3, p4, p5, p6 = eye
        denom = _dist(pts, p1, p4)
        if denom < 1e-6:
            continue
        vals.append((_dist(pts, p2, p6) + _dist(pts, p3, p5)) / (2.0 * denom))
    if not vals:
        return None
    return sum(vals) / len(vals)


class BlinkDetector:
    """时序状态机：闭眼->睁眼判为一次眨眼，维护 PERCLOS 与频率。"""

    def __init__(self, cfg):
        self.cfg = cfg
        # (ts, closed)：closed 为 True/False 表示有效眼动帧，None 表示无人脸/无 EAR 的
        # 无效帧——只保留时间戳用于窗口裁剪，绝不进入 PERCLOS 分子或分母。
        self.window = deque()
        self.blink_times = deque()     # 眨眼时间戳
        self.closed_since = None
        self.prolonged_active = False  # 本轮闭眼是否已触发"长闭眼"
        self.last_closure_ms = 0.0
        self.total = 0
        self.yawn_like_closures = 0
        self.first_ts = None           # 观测起点（blink_rate 分母用）

    def _prune(self, ts):
        win = self.cfg.perclos_window_s
        while self.window and ts - self.window[0][0] > win:
            self.window.popleft()
        while self.blink_times and ts - self.blink_times[0] > 60.0:
            self.blink_times.popleft()

    def update(self, ts, ear, baseline_ear):
        """返回 dict(blink, closed, perclos, blink_rate, prolonged)。"""
        if self.first_ts is None:
            self.first_ts = ts
        thr = max(self.cfg.ear_min_baseline, baseline_ear * self.cfg.ear_close_ratio)
        ear_valid = ear is not None
        closed = ear_valid and ear < thr

        blink = 0
        prolonged = False
        # 无人脸/无 EAR 的帧不参与眨眼状态转换：既不开启闭眼计时，也不把之前
        # 未闭合的闭眼段误结算为一次眨眼（避免离座/遮挡造成假眨眼）。
        if ear_valid:
            if closed:
                if self.closed_since is None:
                    self.closed_since = ts
                    self.prolonged_active = False
                dur = ts - self.closed_since
                if (not self.prolonged_active) and dur * 1000.0 >= self.cfg.prolonged_close_ms:
                    self.prolonged_active = True
                    prolonged = True
            else:
                if self.closed_since is not None:
                    dur_ms = (ts - self.closed_since) * 1000.0
                    self.last_closure_ms = dur_ms
                    if self.cfg.blink_min_ms <= dur_ms <= self.cfg.blink_max_ms:
                        blink = 1
                        self.total += 1
                        self.blink_times.append(ts)
                    self.closed_since = None
                    self.prolonged_active = False

        # closed=None 标记无效帧：只占时间戳供 _prune 裁剪，不进 PERCLOS 分子/分母。
        self.window.append((ts, closed if ear_valid else None))
        self._prune(ts)

        valid = [c for _t, c in self.window if c is not None]
        if valid:
            perclos = sum(1 for c in valid if c) / float(len(valid))
        else:
            perclos = 0.0

        if self.blink_times:
            # 分母必须是观测时长（自首个样本起、封顶 60s 窗口），
            # 用"首次眨眼时刻"会把单次眨眼虚报成 60 次/分
            obs = max(1.0, min(60.0, ts - self.first_ts))
            blink_rate = len(self.blink_times) * 60.0 / obs
        else:
            blink_rate = 0.0

        return {
            "blink": blink,
            "closed": closed,
            "perclos": perclos,
            "blink_rate": blink_rate,
            "prolonged": prolonged,
        }


class YawnDetector:
    """哈欠检测：MAR 超阈值持续一定时长计一次哈欠。"""

    def __init__(self, cfg):
        self.cfg = cfg
        self.open_since = None
        self.times = deque()
        self.total = 0

    def update(self, ts, mar):
        yawn = False
        if mar is not None and mar > self.cfg.mar_yawn_threshold:
            if self.open_since is None:
                self.open_since = ts
        else:
            if self.open_since is not None:
                dur_ms = (ts - self.open_since) * 1000.0
                if dur_ms >= self.cfg.yawn_min_ms:
                    yawn = True
                    self.total += 1
                    self.times.append(ts)
                self.open_since = None
        while self.times and ts - self.times[0] > 300.0:
            self.times.popleft()
        # 频率 = 窗口内哈欠数 / 观测时长（20s 起步、封顶 5 分钟），
        # 不随会话绝对时刻跳变；窗口为空（尚未打过哈欠）时频率为 0
        if self.times:
            span = min(300.0, max(20.0, ts - self.times[0] + 1.0))
            rate = len(self.times) * 60.0 / span
        else:
            rate = 0.0
        return {"yawn": yawn, "yawn_rate": rate, "yawn_total": self.total}
