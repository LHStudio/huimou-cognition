# -*- coding: utf-8 -*-
"""视线估计：虹膜相对眼眶几何 + 头部朝向融合。

原理：
  1. 分别取左右眼外/内眼角与上下眼睑，计算虹膜中心相对眼眶中心的
     归一化偏移 (h, v)（h 正=向用户右侧，与画面是否镜像无关；v 正=向下）。
  2. 用校准基线消除个体差异（瞳孔静止位、相机角度）。
  3. 归一化偏移映射为眼球偏转角度（启发式比例，可校准）。
  4. combined = 头部偏航 + 眼球偏转，得到"综合注视方向"，比单一
     信号更能反映"是否在看屏幕"。
"""
from backend.vision.types import FrameAnalysis

# 眼睛关键点定义: (外眼角, 内眼角, 上眼睑, 下眼睑, 虹膜中心, 外眼角横向朝向)
# 第 6 项：外眼角相对内眼角指向用户哪一侧——右眼外眼角在用户右侧(+1)，
# 左眼外眼角在用户左侧(-1)。用于把两眼虹膜偏移统一到“+ = 用户右侧”：
# 若直接按 (xo - xi) 归一化并取均值，两眼符号相反会互相抵消（h 恒为 0）。
EYES = (
    (33, 133, 159, 145, 468, +1),    # 右眼（标准坐标；镜像下位于图像右侧）
    (263, 362, 386, 374, 473, -1),   # 左眼
)

CENTER = "center"


def _clamp(x, lo, hi):
    return lo if x < lo else (hi if x > hi else x)


def compute_gaze(pts, cfg):
    """返回 (gaze_h, gaze_v)：虹膜相对眼眶中心的归一化偏移，+h=用户右侧，+v=下。

    注意：左右眼外眼角方向相反，必须按“外眼角朝向”统一符号后再平均，
    否则两眼的水平偏移会互相抵消（旧版 h 恒为 0 的根因）。
    """
    hs, vs = [], []
    for outer, inner, top, bottom, iris, to_right in EYES:
        xo, xi = float(pts[outer, 0]), float(pts[inner, 0])
        half_w = abs((xo - xi) / 2.0)
        if half_w < 1e-3:
            continue
        hc = (float(pts[iris, 0]) - (xo + xi) / 2.0) / half_w
        # (xo - xi) 随相机镜像/左右眼变换符号：乘 to_right 统一为“+ = 用户右侧”
        if (xo - xi) * to_right < 0:
            hc = -hc
        yt, yb = float(pts[top, 1]), float(pts[bottom, 1])
        half_h = (yb - yt) / 2.0
        if abs(half_h) < 1e-3:
            continue
        vc = (float(pts[iris, 1]) - (yt + yb) / 2.0) / half_h
        hs.append(hc)
        vs.append(vc)
    if not hs:
        return None
    return sum(hs) / len(hs), sum(vs) / len(vs)


def classify_zone(combined_h, combined_v, tol=15.0):
    """综合注视方向 -> 方位类别。"""
    h = "center"
    if combined_h > tol:
        h = "right"
    elif combined_h < -tol:
        h = "left"
    v = "center"
    if combined_v > tol:
        v = "up"
    elif combined_v < -tol:
        v = "down"
    if h == "center" and v == "center":
        return CENTER
    if h == "center":
        return v
    if v == "center":
        return h
    return f"{h}_{v}"


def apply_gaze(fa: FrameAnalysis, pts, cfg, baseline):
    """计算视线指标并写入 FrameAnalysis。

    返回 (gaze_h, gaze_v) 原始值供校准采样使用；无人脸数据时返回 None。
    """
    g = compute_gaze(pts, cfg)
    if g is None:
        return None
    h, v = g
    h0 = float(baseline.get("gaze_h0", 0.0))
    v0 = float(baseline.get("gaze_v0", 0.0))
    eye_h = _clamp((h - h0) * cfg.eye_deg_per_unit_h, -40.0, 40.0)
    eye_v_down = (v - v0) * cfg.eye_deg_per_unit_v
    eye_v = _clamp(-eye_v_down, -35.0, 35.0)  # 正=向上

    fa.gaze_h = h
    fa.gaze_v = v
    fa.eye_h_deg = eye_h
    fa.eye_v_deg = eye_v
    fa.combined_h = fa.yaw + eye_h
    fa.combined_v = fa.pitch + eye_v
    fa.gaze_zone = classify_zone(fa.combined_h, fa.combined_v, cfg.gaze_center_tol_deg)
    return h, v
