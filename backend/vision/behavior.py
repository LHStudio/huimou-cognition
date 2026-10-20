# -*- coding: utf-8 -*-
"""行为分析：嘴部纵横比、小动作（坐姿波动）、人脸位置/尺度。

多模态行为维度：
  - MAR(Mouth Aspect Ratio)：嘴部开合度，用于哈欠/说话状态。
  - Fidget：近 10s 头部姿态波动（标准差），反映坐姿稳定性。
  - Closeness：人脸像素高度 / 校准基线，用于坐姿距离提醒。
"""
from collections import deque
import math

# 嘴部关键点
MOUTH_TOP_INNER = 13
MOUTH_BOTTOM_INNER = 14
MOUTH_LEFT = 78
MOUTH_RIGHT = 308

# 面部轮廓（用于绘制与包围盒）
FACE_OVAL = (
    10, 338, 297, 332, 284, 251, 389, 356, 454, 323, 361, 288, 397, 365,
    379, 378, 400, 377, 152, 148, 176, 149, 150, 136, 172, 58, 132, 93,
    234, 127, 162, 21, 54, 103, 67, 109,
)


def compute_mar(pts):
    """嘴部纵横比：|上唇-下唇| / |左嘴角-右嘴角|。"""
    v = abs(float(pts[MOUTH_TOP_INNER, 1]) - float(pts[MOUTH_BOTTOM_INNER, 1]))
    h = abs(float(pts[MOUTH_LEFT, 0]) - float(pts[MOUTH_RIGHT, 0]))
    if h < 1e-6:
        return None
    return v / h


def face_metrics(pts):
    """返回 (face_h, cx, cy)：面部轮廓包围盒高度与中心。"""
    ys = [float(pts[i, 1]) for i in FACE_OVAL]
    xs = [float(pts[i, 0]) for i in FACE_OVAL]
    face_h = max(ys) - min(ys)
    return face_h, (max(xs) + min(xs)) / 2.0, (max(ys) + min(ys)) / 2.0


class FidgetTracker:
    """头部姿态波动 -> 0~1 小动作分数。"""

    def __init__(self, cfg):
        self.cfg = cfg
        self.hist = deque()  # (ts, yaw, pitch)

    def update(self, ts, yaw, pitch):
        self.hist.append((ts, yaw, pitch))
        win = self.cfg.fidget_window_s
        while self.hist and ts - self.hist[0][0] > win:
            self.hist.popleft()
        n = len(self.hist)
        if n < 5:
            return 0.0
        my = sum(h[1] for h in self.hist) / n
        mp = sum(h[2] for h in self.hist) / n
        vy = sum((h[1] - my) ** 2 for h in self.hist) / n
        vp = sum((h[2] - mp) ** 2 for h in self.hist) / n
        std = math.sqrt(vy + vp)  # 度数
        return max(0.0, min(1.0, std / 12.0))
