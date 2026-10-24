# -*- coding: utf-8 -*-
"""画面叠加层：人脸网格、视线箭头、HUD 状态面板（OpenCV 绘制，ASCII 标注）。"""
import math

import cv2

from backend.vision.behavior import FACE_OVAL

CYAN = (255, 255, 0)        # BGR
CYAN_DIM = (160, 160, 0)
WHITE = (245, 245, 245)
GRAY = (150, 150, 150)

STATE_BGR = {
    "focused": (94, 197, 34),      # 绿
    "normal": (248, 189, 56),      # 蓝
    "distracted": (11, 158, 245),  # 橙
    "fatigued": (68, 68, 239),     # 红
    "away": (120, 116, 100),       # 灰
}

EYE_CONTOURS = (
    (33, 7, 163, 144, 145, 153, 154, 155, 133, 173, 157, 158, 159, 160, 161, 246),
    (263, 249, 390, 373, 374, 380, 381, 382, 362, 398, 384, 385, 386, 387, 388, 466),
)
LIPS_OUTER = (61, 146, 91, 181, 84, 17, 314, 405, 321, 375, 291, 308, 324, 318, 402,
              317, 14, 87, 178, 88, 95, 185, 40, 39, 37, 0, 267, 269, 270, 409)
IRISES = ((468, 33, 133), (473, 362, 263))   # (虹膜中心, 内, 外)


def _poly(frame, pts, ids, color, thickness=1, closed=True):
    idx = list(ids)
    if closed:
        idx = idx + [idx[0]]
    for a, b in zip(idx[:-1], idx[1:]):
        p1 = (int(pts[a, 0]), int(pts[a, 1]))
        p2 = (int(pts[b, 0]), int(pts[b, 1]))
        cv2.line(frame, p1, p2, color, thickness, cv2.LINE_AA)


def draw_face(frame, pts, fa, cfg):
    """绘制面部网格 + 视线箭头 + 面部包围盒。"""
    _poly(frame, pts, FACE_OVAL, CYAN_DIM, 1)
    for eye in EYE_CONTOURS:
        _poly(frame, pts, eye, CYAN, 1)
    _poly(frame, pts, LIPS_OUTER, CYAN_DIM, 1)

    # 虹膜
    for iris, inner, outer in IRISES:
        x, y = float(pts[iris, 0]), float(pts[iris, 1])
        eye_w = abs(float(pts[outer, 0]) - float(pts[inner, 0]))
        r = max(3, int(eye_w * 0.22))
        cv2.circle(frame, (int(x), int(y)), r, CYAN, 2, cv2.LINE_AA)
        cv2.circle(frame, (int(x), int(y)), 1, WHITE, -1, cv2.LINE_AA)

    # 面部包围盒角标
    xs = [float(pts[i, 0]) for i in FACE_OVAL]
    ys = [float(pts[i, 1]) for i in FACE_OVAL]
    x1, y1, x2, y2 = int(min(xs)), int(min(ys)), int(max(xs)), int(max(ys))
    length = int((x2 - x1) * 0.16) + 8
    color = STATE_BGR.get(fa.state, CYAN)
    for (cx, cy, dx, dy) in ((x1, y1, 1, 1), (x2, y1, -1, 1), (x1, y2, 1, -1), (x2, y2, -1, -1)):
        cv2.line(frame, (cx, cy), (cx + dx * length, cy), color, 2, cv2.LINE_AA)
        cv2.line(frame, (cx, cy), (cx, cy + dy * length), color, 2, cv2.LINE_AA)

    # 视线箭头（从鼻尖出发，方向 = 头部+眼球融合方向）
    nose = (int(pts[1, 0]), int(pts[1, 1]))
    ang_h = math.radians(fa.combined_h)
    ang_v = math.radians(fa.combined_v)
    length_px = 90.0
    # combined_h>0 = 用户向自己的右侧看；镜像画面右=用户右，非镜像画面则相反
    mirror_dx = 1.0 if getattr(cfg, "mirror", True) else -1.0
    ex = int(nose[0] + mirror_dx * math.sin(ang_h) * length_px)
    ey = int(nose[1] - math.sin(ang_v) * length_px)
    cv2.arrowedLine(frame, nose, (ex, ey), STATE_BGR.get(fa.state, CYAN), 2, cv2.LINE_AA, tipLength=0.22)


def draw_extra_faces(frame, extras):
    """其他人脸（他人干扰）红色警示框。"""
    for pts in extras:
        xs, ys = pts[:, 0], pts[:, 1]
        x1, y1 = int(xs.min()) - 8, int(ys.min()) - 8
        x2, y2 = int(xs.max()) + 8, int(ys.max()) + 8
        cv2.rectangle(frame, (x1, y1), (x2, y2), (68, 68, 239), 2, cv2.LINE_AA)
        cv2.putText(frame, "OTHER PERSON", (x1, max(20, y1 - 12)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.55, (68, 68, 239), 2, cv2.LINE_AA)


def _face_bbox(pts):
    xs, ys = pts[:, 0], pts[:, 1]
    return int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())


def apply_privacy(frame, faces, style="blur"):
    """隐私打码演示模式：人脸区域高斯模糊 / 骨架化，指标仍在后台照常计算。"""
    h, w = frame.shape[:2]
    for pts in faces:
        x1, y1, x2, y2 = _face_bbox(pts)
        pad_x = int((x2 - x1) * 0.22) + 10
        pad_y = int((y2 - y1) * 0.22) + 10
        x1, y1 = max(0, x1 - pad_x), max(0, y1 - pad_y)
        x2, y2 = min(w, x2 + pad_x), min(h, y2 + pad_y)
        if x2 - x1 < 8 or y2 - y1 < 8:
            continue
        roi = frame[y1:y2, x1:x2]
        if style == "skeleton":
            # 压暗人脸区域 + 叠加绿色网格骨架（保留形状轮廓，隐藏身份）
            frame[y1:y2, x1:x2] = cv2.convertScaleAbs(roi, alpha=0.10, beta=0)
            for poly in (FACE_OVAL, EYE_CONTOURS[0], EYE_CONTOURS[1], LIPS_OUTER):
                idx = list(poly) + [poly[0]]
                for a, b in zip(idx[:-1], idx[1:]):
                    p1 = (int(pts[a, 0]), int(pts[a, 1]))
                    p2 = (int(pts[b, 0]), int(pts[b, 1]))
                    cv2.line(frame, p1, p2, (80, 255, 140), 1, cv2.LINE_AA)
            cv2.rectangle(frame, (x1, y1), (x2, y2), (80, 255, 140), 1, cv2.LINE_AA)
        else:
            # 自适应高斯核（奇数），整脸强模糊，指标不受影响
            k = max(15, min(99, (min(roi.shape[0], roi.shape[1]) // 3) | 1))
            frame[y1:y2, x1:x2] = cv2.GaussianBlur(roi, (k, k), 0)


def draw_privacy_badge(frame, style="blur"):
    """右上角隐私模式徽标，现场演示"隐私优先"一眼可见。"""
    w = frame.shape[1]
    text = "PRIVACY: BLUR" if style != "skeleton" else "PRIVACY: SKELETON"
    (tw, th), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, 0.52, 1)
    x1, y1 = w - tw - 34, 46
    cv2.rectangle(frame, (x1 - 10, y1 - 4), (x1 + tw + 10, y1 + th + 8), (18, 18, 24), -1)
    cv2.rectangle(frame, (x1 - 10, y1 - 4), (x1 + tw + 10, y1 + th + 8), (94, 197, 34), 1, cv2.LINE_AA)
    cv2.putText(frame, text, (x1, y1 + th), cv2.FONT_HERSHEY_SIMPLEX, 0.52,
                (94, 197, 34), 1, cv2.LINE_AA)


def draw_hud(frame, fa):
    """左上角状态面板 + 右上角 FPS + 左下角技术指标。"""
    h, w = frame.shape[:2]
    color = STATE_BGR.get(fa.state, WHITE)
    panel_w, panel_h = 300, 96
    overlay = frame.copy()
    cv2.rectangle(overlay, (14, 14), (14 + panel_w, 14 + panel_h), (18, 18, 24), -1)
    cv2.addWeighted(overlay, 0.55, frame, 0.45, 0, frame)
    cv2.rectangle(frame, (14, 14), (14 + panel_w, 14 + panel_h), color, 1, cv2.LINE_AA)

    label = fa.state.upper()
    cv2.putText(frame, label, (30, 52), cv2.FONT_HERSHEY_SIMPLEX, 0.9, color, 2, cv2.LINE_AA)
    if fa.present:
        cv2.putText(frame, f"{fa.score:5.1f}", (30, 92), cv2.FONT_HERSHEY_SIMPLEX, 0.85, WHITE, 2, cv2.LINE_AA)
        cv2.putText(frame, "/100", (150, 92), cv2.FONT_HERSHEY_SIMPLEX, 0.5, GRAY, 1, cv2.LINE_AA)
        # 分数条
        bx, by, bw, bh = 200, 78, 96, 12
        cv2.rectangle(frame, (bx, by), (bx + bw, by + bh), (60, 60, 70), -1)
        fill = int(bw * max(0.0, min(100.0, fa.score)) / 100.0)
        cv2.rectangle(frame, (bx, by), (bx + fill, by + bh), color, -1)

    fps_txt = f"FPS {fa.fps:4.1f}"
    (tw, _), _ = cv2.getTextSize(fps_txt, cv2.FONT_HERSHEY_SIMPLEX, 0.5, 1)
    cv2.putText(frame, fps_txt, (w - tw - 24, 36), cv2.FONT_HERSHEY_SIMPLEX, 0.5, GRAY, 1, cv2.LINE_AA)

    if fa.present:
        info = ("Yaw %+5.1f  Pitch %+5.1f  Roll %+5.1f | Blink %4.1f/min  PERCLOS %3.0f%%"
                "  | Emo %-8s Conf %3.0f%%  Input %3.0f/min") % (
            fa.yaw, fa.pitch, fa.roll, fa.blink_rate, fa.perclos * 100.0,
            getattr(fa, "expression", "neutral"), getattr(fa, "confusion", 0.0) * 100.0,
            getattr(fa, "input_rate", 0.0))
    else:
        info = "No face detected"
    cv2.rectangle(frame, (14, h - 44), (14 + 860, h - 14), (18, 18, 24), -1)
    cv2.putText(frame, info, (26, h - 24), cv2.FONT_HERSHEY_SIMPLEX, 0.52, WHITE, 1, cv2.LINE_AA)


def draw_notice(frame, text):
    """居中提示（如依赖缺失）。"""
    h, w = frame.shape[:2]
    (tw, th), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, 0.8, 2)
    cv2.rectangle(frame, ((w - tw) // 2 - 20, (h - th) // 2 - 24),
                  ((w + tw) // 2 + 20, (h + th) // 2 + 24), (18, 18, 24), -1)
    cv2.putText(frame, text, ((w - tw) // 2, (h + th) // 2),
                cv2.FONT_HERSHEY_SIMPLEX, 0.8, WHITE, 2, cv2.LINE_AA)
