"""身体姿态估计（MediaPipe Pose，单人/主脸）：手腕-脸部距离与躯干倾斜特征。

只服务主学习者（一人），不计多人——多人场景由"学习小组"（一人一摄像头一实例）覆盖。

输出三个信号（喂给评分器的第 7 维"身体姿态"与提醒事件）：
  * hand_face   手腕靠近面部的程度 0~1（托腮 / 撑头 / 躺玩手机；手放在桌面不算）
  * torso_tilt  躯干（双肩连线）相对水平的倾斜角（度，转身/侧趴时增大）
  * shoulders   双肩可见性 0~1（身体部分出画时降低）

实现与 face_mesh.py 同一套约定：
  * 新版 Tasks API（mediapipe ≥1.0）——PoseLandmarker + .task 模型，
    模型缺失时自动从官方地址下载（lite 约 5MB）到 models/ 或英文缓存目录；
  *VIDEO 运行模式需要单调递增毫秒时间戳，内部维护计数器；
  * 特征在内部做轻量 EMA 平滑，输出已是稳定值。
"""
import math
import os
import shutil
import tempfile
from pathlib import Path

import httpx

POSE_MODEL_URL = ("https://storage.googleapis.com/mediapipe-models/pose_landmarker/"
                  "pose_landmarker_lite/float16/latest/pose_landmarker_lite.task")
MODEL_DIR = Path(__file__).resolve().parent.parent.parent / "models"
MODEL_PATH = MODEL_DIR / "pose_landmarker_lite.task"

# BlazePose 上半身关键点索引
L_NOSE, L_EAR_L, L_EAR_R = 0, 7, 8
L_SH_L, L_SH_R = 11, 12
L_WR_L, L_WR_R = 15, 16


def _ascii_safe(path) -> bool:
    try:
        str(path).encode("ascii")
        return True
    except UnicodeEncodeError:
        return False


def _cache_path() -> Path:
    """mediapipe C++ 层打不开含中文路径：非 ASCII 工程目录时用纯英文缓存目录。"""
    for base in (os.environ.get("LOCALAPPDATA"), tempfile.gettempdir()):
        if not base:
            continue
        p = Path(base) / "huimou-cognition" / "pose_landmarker_lite.task"
        if _ascii_safe(p):
            return p
    return Path(tempfile.gettempdir()) / "pose_landmarker_lite.task"


def _download(dst: Path):
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".part")
    with httpx.stream("GET", POSE_MODEL_URL, timeout=60, follow_redirects=True) as resp:
        resp.raise_for_status()
        with tmp.open("wb") as fh:
            for chunk in resp.iter_bytes():
                fh.write(chunk)
    tmp.replace(dst)


def _valid(p: Path) -> bool:
    try:
        return p.exists() and p.stat().st_size > 1000000
    except OSError:
        return False


def _ensure_model() -> Path:
    if _ascii_safe(MODEL_PATH):
        if not _valid(MODEL_PATH):
            _download(MODEL_PATH)
        return MODEL_PATH
    cached = _cache_path()
    if _valid(cached):
        return cached
    if _valid(MODEL_PATH):
        try:
            cached.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(MODEL_PATH, cached)
            return cached
        except OSError:
            pass
    _download(cached)
    return cached


def _clamp(x, lo=0.0, hi=1.0):
    return lo if x < lo else (hi if x > hi else x)


class PoseProcessor:
    """对 BGR 帧做单人姿态推理并计算身体姿态特征。"""

    def __init__(self, smooth_alpha=0.25):
        self._alpha = float(smooth_alpha)
        self._landmarker = None
        self._last_ts_ms = 0
        self._sm = {"hand_face": 0.0, "torso_tilt": 0.0}
        try:
            import mediapipe as mp
            from mediapipe.tasks import python as mp_python
            from mediapipe.tasks.python import vision
            model_path = _ensure_model()
            options = vision.PoseLandmarkerOptions(
                base_options=mp_python.BaseOptions(model_asset_path=str(model_path)),
                running_mode=vision.RunningMode.VIDEO,
                num_poses=1,
                min_pose_detection_confidence=0.5,
                min_pose_presence_confidence=0.5,
                min_tracking_confidence=0.5)
            self._landmarker = vision.PoseLandmarker.create_from_options(options)
            self._mp = mp
            self._vision = vision
        except Exception:
            self._landmarker = None

    @property
    def available(self):
        return self._landmarker is not None

    def process(self, frame_bgr, ts):
        """返回 dict(ok, hand_face, torso_tilt, shoulders)；模型不可用/无人返回 None。"""
        if self._landmarker is None:
            return None
        h, w = frame_bgr.shape[:2]
        rgb = frame_bgr[:, :, ::-1]
        ts_ms = int(max(ts * 1000.0, 0))
        if ts_ms <= self._last_ts_ms:
            ts_ms = self._last_ts_ms + 1
        self._last_ts_ms = ts_ms
        try:
            mp_image = self._mp.Image(image_format=self._mp.ImageFormat.SRGB,
                                      data=rgb)
            result = self._landmarker.detect_for_video(mp_image, ts_ms)
        except Exception:
            return None
        lms = (result.pose_landmarks or [None])[0]
        if not lms or len(lms) < 17:
            return None

        def pt(i):
            return float(lms[i].x) * w, float(lms[i].y) * h

        def vis(i):
            return float(getattr(lms[i], "visibility", 1.0) or 0.0)

        nose = pt(L_NOSE)
        sh_l, sh_r = pt(L_SH_L), pt(L_SH_R)
        shoulder_w = max(1e-3, math.hypot(sh_r[0] - sh_l[0], sh_r[1] - sh_l[1]))
        shoulders_vis = min(vis(L_SH_L), vis(L_SH_R))

        # 手腕 → 面部（鼻/耳最近点）距离（以肩宽归一）。手腕需抬到肩线以上，
        # 避免把手放在桌面（正常书写）误判为托腮/玩手机
        face_pts = [nose, pt(L_EAR_L), pt(L_EAR_R)]
        best = 99.0
        for wi in (L_WR_L, L_WR_R):
            if vis(wi) < 0.4:
                continue
            wrist = pt(wi)
            d = min(math.hypot(wrist[0] - fp[0], wrist[1] - fp[1]) for fp in face_pts)
            d_norm = d / shoulder_w
            raised = wrist[1] < min(sh_l[1], sh_r[1])   # 图像 y 向下：小于肩线 = 抬起
            score = _clamp(1.0 - (d_norm - 0.55) / 1.05)
            if not raised:
                score *= 0.35
            # 任一只手靠近面部即命中（托腮/撑头是单手动作）；
            # 旧版取两手 min，另一只手放桌面（分数≈0）会把整体拉到 0，单手托腮全漏检
            best = score if best >= 99.0 else max(best, score)
        hand_face = 0.0 if best >= 99.0 else best

        # 躯干倾斜：双肩连线与水平面的夹角（度）
        tilt = math.degrees(math.atan2(abs(sh_r[1] - sh_l[1]),
                                       max(1e-3, abs(sh_r[0] - sh_l[0]))))

        # EMA 平滑（对瞬时抖动）
        a = self._alpha
        self._sm["hand_face"] += a * (hand_face - self._sm["hand_face"])
        self._sm["torso_tilt"] += a * (tilt - self._sm["torso_tilt"])
        return {
            "ok": True,
            "hand_face": round(_clamp(self._sm["hand_face"]), 3),
            "torso_tilt": round(self._sm["torso_tilt"], 1),
            "shoulders": round(shoulders_vis, 2),
        }

    def close(self):
        try:
            if self._landmarker is not None:
                self._landmarker.close()
        except Exception:
            pass
