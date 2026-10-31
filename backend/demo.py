"""演示模式：无摄像头时生成逼真的多模态学习行为信号。

模拟一段约 5.2 分钟的学习过程（专注 -> 一般 -> 阅读书写 -> 分心[他人干扰] ->
专注 -> 疲劳[光线变暗] -> 离开 -> 专注 -> 一般），仅生成"原始信号"
（头部姿态、视线、眨眼、PERCLOS、环境亮度、干扰人脸等），
注意力评分与状态判定仍由真实的 AttentionScorer 完成，保证演示与真实链路一致。
"""
import math
import random

from backend.vision.types import FrameAnalysis

# 桌面活动剧本：模拟"在学习软件 / 娱乐应用 / 挂机"的切换（桌面活动监控演示）
DESKTOP_STUDY = {"title": "高等数学课件.pdf - WPS Office", "app": "wps", "category": "study"}
DESKTOP_NOTES = {"title": "学习笔记 - OneNote", "app": "onenote", "category": "study"}
DESKTOP_PDF = {"title": "线性代数 教材.pdf - SumatraPDF", "app": "sumatrapdf", "category": "study"}
DESKTOP_FUN = {"title": "哔哩哔哩 - 视频", "app": "bilibili", "category": "fun"}
DESKTOP_IDLE = {"title": "桌面", "app": "explorer", "category": "idle"}

# (持续秒数, 阶段名, 参数)
# conf/bore/smil：表情维度（困惑/无聊/愉悦，blendshapes 模拟）
# input：键鼠活跃度（次/分，键盘鼠标行为融合演示）
PHASES = [
    (55, "focused", {"h": 0.0, "hs": 3.5, "v": -1.0, "vs": 3.0, "perclos": 0.05,
                         "blink": 16.0, "fidget": 0.10, "yawn": 0.0, "closeness": 1.00,
                         "present": True, "bright": 115.0, "desk": DESKTOP_STUDY,
                         "conf": 0.16, "bore": 0.05, "smil": 0.10, "input": 96.0,
                         "hand": 0.05, "tilt": 2.0}),
    (25, "normal", {"h": 14.0, "hs": 6.0, "v": -3.0, "vs": 5.0, "perclos": 0.08,
                        "blink": 14.0, "fidget": 0.30, "yawn": 0.0, "closeness": 1.02,
                        "present": True, "bright": 112.0, "desk": DESKTOP_STUDY,
                        "conf": 0.20, "bore": 0.16, "smil": 0.05, "input": 34.0,
                        "hand": 0.15, "tilt": 3.0}),
    # 低头阅读/记笔记：视线向下但姿态稳定 -> 阅读姿态识别，不算分心
    (35, "reading", {"h": 4.0, "hs": 3.0, "v": -50.0, "vs": 4.0, "perclos": 0.06,
                         "blink": 14.0, "fidget": 0.14, "yawn": 0.0, "closeness": 1.02,
                         "present": True, "bright": 110.0, "desk": DESKTOP_PDF,
                         "conf": 0.30, "bore": 0.08, "smil": 0.02, "input": 62.0,
                         "hand": 0.10, "tilt": 2.0}),
    # 分心阶段中段模拟"他人进入画面"（他人干扰检测）；桌面切到娱乐应用
    (30, "distracted", {"h": 36.0, "hs": 8.0, "v": -4.0, "vs": 7.0, "perclos": 0.06,
                            "blink": 19.0, "fidget": 0.38, "yawn": 0.0, "closeness": 1.05,
                            "present": True, "bright": 108.0, "desk": DESKTOP_FUN,
                            "conf": 0.12, "bore": 0.52, "smil": 0.08, "input": 8.0,
                            "hand": 0.72, "tilt": 10.0}),
    (40, "focused", {"h": -1.0, "hs": 4.0, "v": -1.0, "vs": 3.0, "perclos": 0.05,
                         "blink": 15.0, "fidget": 0.12, "yawn": 0.0, "closeness": 1.00,
                         "present": True, "bright": 115.0, "desk": DESKTOP_STUDY,
                         "conf": 0.15, "bore": 0.06, "smil": 0.12, "input": 88.0,
                         "hand": 0.05, "tilt": 2.0}),
    # 疲劳阶段：低头犯困（深度低头）+ 含"光线变暗"窗口（环境光线检测）
    (45, "fatigued", {"h": 5.0, "hs": 6.0, "v": -46.0, "vs": 5.0, "perclos": 0.38,
                          "blink": 7.5, "fidget": 0.20, "yawn": 1.0, "closeness": 1.08,
                          "present": True, "bright": 92.0, "desk": DESKTOP_NOTES,
                          "conf": 0.22, "bore": 0.62, "smil": 0.0, "input": 12.0,
                          "hand": 0.58, "tilt": 14.0}),
    (12, "away", {"h": 0.0, "hs": 2.0, "v": 0.0, "vs": 2.0, "perclos": 0.05,
                      "blink": 16.0, "fidget": 0.0, "yawn": 0.0, "closeness": 1.0,
                      "present": False, "bright": 100.0, "desk": DESKTOP_IDLE,
                      "conf": 0.0, "bore": 0.0, "smil": 0.0, "input": 0.0}),
    (45, "focused", {"h": -2.0, "hs": 4.0, "v": -2.0, "vs": 3.5, "perclos": 0.06,
                         "blink": 16.0, "fidget": 0.12, "yawn": 0.0, "closeness": 0.98,
                         "present": True, "bright": 115.0, "desk": DESKTOP_STUDY,
                         "conf": 0.18, "bore": 0.05, "smil": 0.10, "input": 92.0,
                         "hand": 0.05, "tilt": 2.0}),
    (25, "normal", {"h": 14.0, "hs": 7.0, "v": -3.0, "vs": 5.0, "perclos": 0.09,
                        "blink": 15.0, "fidget": 0.32, "yawn": 0.0, "closeness": 1.00,
                        "present": True, "bright": 112.0, "desk": DESKTOP_NOTES,
                        "conf": 0.24, "bore": 0.20, "smil": 0.04, "input": 28.0,
                        "hand": 0.18, "tilt": 4.0}),
]
CYCLE = sum(p[0] for p in PHASES)   # 312 秒

# 特殊窗口（相对 CYCLE 的绝对秒）：他人干扰 / 光线不足
EXTRA_FACE_WINDOW = (120.0, 130.0)   # 位于分心阶段内
LOW_LIGHT_WINDOW = (200.0, 212.0)    # 位于疲劳阶段内


class DemoSource:
    def __init__(self, cfg, seed=20261018):
        self.cfg = cfg
        self.t = 0.0
        self._closed_until = None    # 闭眼结束的模拟时刻（时间驱动，不依赖 tick 频率）
        self._blink_pending = False  # 当前闭眼是否应计为一次眨眼（长闭眼不计）
        self._yawn_times = []        # 5 分钟窗内的哈欠时刻（yawn_rate 口径与真实检测器一致）
        self._next_blink = 2.0
        self._next_yawn = 6.0
        self.blink_total = 0
        self.yawn_total = 0
        self._rng = random.Random(seed)

    def _phase_at(self, t):
        m = t % CYCLE
        acc = 0.0
        for dur, name, params in PHASES:
            if m < acc + dur:
                return name, params, (m - acc)
            acc += dur
        return PHASES[-1][1], PHASES[-1][2], 0.0

    def jump_to(self, kind):
        """演示快捷键：跳到"分心 / 疲劳 / 他人干扰 / 离开"剧本片段。

        返回是否成功跳转（自动选择当前圈之后最近的一段，保证向前推进）。
        """
        kind = (kind or "").lower()
        if kind in ("extra", "extra_face", "other_face"):
            target = EXTRA_FACE_WINDOW[0] + 1.0
        elif kind in ("distracted", "fatigued", "away", "focused", "normal", "reading"):
            target = None
            acc = 0.0
            for dur, name, _params in PHASES:
                if name == kind:
                    target = acc + 1.0
                    break
                acc += dur
            if target is None:
                return False
        else:
            return False
        base = self.t - (self.t % CYCLE)
        cand = base + target
        if cand <= self.t + 0.5:
            cand += CYCLE
        self.t = cand
        return True

    def tick(self, dt):
        """推进 dt 秒（模拟时钟），返回 FrameAnalysis。"""
        self.t += dt
        t = self.t
        m = t % CYCLE
        _name, P, _local = self._phase_at(t)
        rng = self._rng
        fa = FrameAnalysis(ts=t)
        fa.fps = 10.0

        # ---- 环境光线（含"光线不足"窗口）----
        bright = P.get("bright", 110.0)
        if LOW_LIGHT_WINDOW[0] <= m <= LOW_LIGHT_WINDOW[1]:
            bright = 46.0
        fa.brightness = max(0.0, round(bright + rng.gauss(0, 3.0), 1))

        # ---- 桌面活动（学习/娱乐应用切换演示）----
        desk = P.get("desk")
        if desk is not None:
            fa.desktop = {
                "title": desk["title"], "app": desk["app"],
                "idle_s": 0.0 if desk["category"] != "idle" else 240.0,
                "category": desk["category"], "ts": t,
            }

        fa.present = P["present"]
        if not fa.present:
            fa.perclos = P["perclos"]
            fa.blink_rate = P["blink"]
            fa.blink_total = self.blink_total
            fa.yawn_total = self.yawn_total
            fa.input_rate = max(0.0, P.get("input", 0.0) + rng.gauss(0, 2.0))
            return fa

        # ---- 他人干扰（第二张人脸）----
        if EXTRA_FACE_WINDOW[0] <= m <= EXTRA_FACE_WINDOW[1]:
            fa.extra_faces = 1

        # ---- 头部 + 眼球 -> 综合注视方向 ----
        wave = 2.5 * math.sin(t * 0.35) + 1.5 * math.sin(t * 0.11 + 1.3)
        combined_h = P["h"] + wave * (P["hs"] / 5.0) + rng.gauss(0, P["hs"] * 0.35)
        combined_v = P["v"] + rng.gauss(0, P["vs"] * 0.4)
        yaw = combined_h * 0.58 + rng.gauss(0, 1.2)
        eye_h = combined_h - yaw
        pitch = combined_v * 0.5 + rng.gauss(0, 1.0)
        eye_v = combined_v - pitch
        fa.yaw, fa.pitch = yaw, pitch
        fa.roll = rng.gauss(0, 1.5)
        fa.combined_h, fa.combined_v = yaw + eye_h, pitch + eye_v
        fa.eye_h_deg, fa.eye_v_deg = eye_h, eye_v
        fa.gaze_h = combined_h / self.cfg.eye_deg_per_unit_h
        fa.gaze_v = -combined_v / self.cfg.eye_deg_per_unit_v

        tol = self.cfg.gaze_center_tol_deg
        h_zone = "center" if abs(fa.combined_h) <= tol else ("right" if fa.combined_h > 0 else "left")
        v_zone = "center" if abs(fa.combined_v) <= tol else ("up" if fa.combined_v > 0 else "down")
        if h_zone == "center":
            fa.gaze_zone = v_zone
        elif v_zone == "center":
            fa.gaze_zone = h_zone
        else:
            fa.gaze_zone = f"{h_zone}_{v_zone}"

        # ---- 眨眼模拟（泊松近似；闭眼时长按模拟时钟驱动）----
        p_blink = P["blink"] / 60.0 * dt
        fa.blink = 0
        if self._closed_until is not None and t >= self._closed_until:
            # 闭眼结束帧计一次眨眼（与真实 BlinkDetector 的结束帧语义一致）
            if self._blink_pending:
                self.blink_total += 1
                fa.blink = 1
                self._blink_pending = False
            self._closed_until = None
        if self._closed_until is not None:
            fa.eye_closed = True
        elif rng.random() < p_blink:
            self._closed_until = t + rng.uniform(0.08, 0.25)   # 真实眨眼 40~800ms
            self._blink_pending = True
            fa.eye_closed = True
        # 疲劳期偶发长闭眼（~2.5s，触发真实管线的长闭眼检测；长闭眼不计为眨眼）
        if P["perclos"] > 0.3 and rng.random() < 0.004:
            self._closed_until = t + 2.5
            self._blink_pending = False
            fa.eye_closed = True
        fa.ear = 0.12 if fa.eye_closed else 0.30 + rng.gauss(0, 0.012)
        fa.ear_baseline = 0.30
        fa.perclos = max(0.0, P["perclos"] + rng.gauss(0, 0.015))
        fa.blink_rate = max(0.0, P["blink"] + rng.gauss(0, 2.0))
        fa.blink_total = self.blink_total

        # ---- 哈欠 ----
        if P["yawn"] > 0 and t >= self._next_yawn:
            self._next_yawn = t + rng.uniform(14.0, 24.0)
            fa.yawning = True
            fa.mar = 0.72
            self.yawn_total += 1
            self._yawn_times.append(t)
        else:
            fa.mar = 0.12 + abs(rng.gauss(0, 0.04))
        self._yawn_times = [x for x in self._yawn_times if t - x <= 300.0]
        span = min(300.0, max(20.0, t - self._yawn_times[0] + 1.0)) if self._yawn_times else 0.0
        fa.yawn_rate = len(self._yawn_times) * 60.0 / span if span else 0.0
        fa.yawn_total = self.yawn_total

        # ---- 小动作 / 距离 ----
        fa.fidget = max(0.0, min(1.0, P["fidget"] + 0.05 * math.sin(t * 0.6) + rng.gauss(0, 0.05)))
        closeness = P["closeness"] + rng.gauss(0, 0.02)
        if 240.0 <= m <= 300.0:
            closeness += 0.42 * math.sin(math.pi * (m - 240.0) / 60.0)
        fa.closeness = closeness
        fa.face_h = 320.0 * closeness

        # ---- 表情 / 情绪（blendshapes 模拟）----
        fa.confusion = max(0.0, min(1.0, P.get("conf", 0.15) + rng.gauss(0, 0.04)))
        fa.boredom = max(0.0, min(1.0, P.get("bore", 0.1) + rng.gauss(0, 0.04)))
        fa.smile = max(0.0, min(1.0, P.get("smil", 0.05) + rng.gauss(0, 0.03)))
        if fa.confusion >= 0.45 and fa.confusion >= fa.boredom:
            fa.expression = "confused"
        elif fa.boredom >= 0.45:
            fa.expression = "bored"
        elif fa.smile >= 0.40:
            fa.expression = "happy"
        elif fa.confusion >= 0.22:
            fa.expression = "thinking"
        else:
            fa.expression = "neutral"

        # ---- 键鼠活跃度（键盘鼠标行为融合）----
        fa.input_rate = max(0.0, P.get("input", 40.0) + rng.gauss(0, 4.0))

        # ---- 身体姿态（v1.7.0 第 7 维剧本信号）----
        fa.pose_ok = True
        fa.hand_face = max(0.0, min(1.0, P.get("hand", 0.05) + rng.gauss(0, 0.03)))
        fa.torso_tilt = max(0.0, P.get("tilt", 2.0) + rng.gauss(0, 1.0))
        return fa
