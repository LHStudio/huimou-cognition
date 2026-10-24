# -*- coding: utf-8 -*-
"""MediaPipe Face Mesh 封装：输出 478 点坐标（468 网格 + 10 虹膜点）。

兼容两种 API：
  * 新版 Tasks API（mediapipe >= 1.0，默认）——使用 FaceLandmarker + .task 模型，
    模型缺失时自动从官方地址下载到 models/ 目录；
  * 旧版 Solutions API（mediapipe 0.10.x）——直接可用。
"""
import os
import shutil
import tempfile
import time
import urllib.request
from pathlib import Path

import numpy as np

# mediapipe 导入需要 1-3 秒：必须在模块顶层惰性加载，否则会阻塞
# `from backend.app import create_app`（服务启动关键路径）。available() 用
# find_spec 只查元数据（毫秒级），真正 import 推迟到 FaceMeshProcessor 构造
# （摄像头线程内，那时服务已就绪、窗口已打开）。
_mp = None   # 成功加载后为模块；加载失败为 False


def _load_mp():
    global _mp
    if _mp is None:
        try:
            import mediapipe as mp_mod
        except Exception:  # pragma: no cover - 缺依赖时降级
            mp_mod = False
        _mp = mp_mod
    return _mp or None


def available() -> bool:
    """mediapipe 是否已安装（不真正导入，避免拖慢服务启动）。"""
    if _mp is not None:
        return bool(_mp)
    try:
        import importlib.util
        return importlib.util.find_spec("mediapipe") is not None
    except Exception:
        return False


MODEL_URL = ("https://storage.googleapis.com/mediapipe-models/face_landmarker/"
             "face_landmarker/float16/1/face_landmarker.task")
MODEL_DIR = Path(__file__).resolve().parent.parent.parent / "models"
MODEL_PATH = MODEL_DIR / "face_landmarker.task"


def _ascii_safe(path) -> bool:
    try:
        str(path).encode("ascii")
        return True
    except UnicodeEncodeError:
        return False


def _cache_path() -> Path:
    """mediapipe C++ 层无法打开含中文的路径，非 ASCII 工程目录时使用纯英文缓存目录。"""
    for base in (os.environ.get("LOCALAPPDATA"), tempfile.gettempdir()):
        if not base:
            continue
        p = Path(base) / "huimou-cognition" / "face_landmarker.task"
        if _ascii_safe(p):
            return p
    return Path(tempfile.gettempdir()) / "face_landmarker.task"


def _download(dst: Path):
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".part")
    urllib.request.urlretrieve(MODEL_URL, tmp)
    tmp.replace(dst)


def _valid(p: Path) -> bool:
    try:
        return p.exists() and p.stat().st_size > 100000
    except OSError:
        return False


def _ensure_model() -> Path:
    """返回一个可被 mediapipe 打开的模型路径。"""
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


MAX_FACES = 2   # 主脸 + 最多一张干扰脸（用于"他人干扰"检测）


class FaceMeshProcessor:
    """对 BGR 帧做人脸网格推理，返回 (N, 2) 像素坐标（N=478）。"""

    def __init__(self):
        mp = _load_mp()
        if mp is None:
            raise RuntimeError("mediapipe 未安装，无法启用人脸网格")
        self._mp = mp
        self._api = None
        self._mesh = None
        self._landmarker = None
        self._last_ts_ms = 0

        # 1) 旧版 Solutions API
        try:
            self._mesh = mp.solutions.face_mesh.FaceMesh(
                static_image_mode=False,
                max_num_faces=MAX_FACES,
                refine_landmarks=True,       # 关键：启用虹膜关键点(468-477)
                min_detection_confidence=0.5,
                min_tracking_confidence=0.5,
            )
            self._api = "solutions"
            return
        except Exception:
            pass

        # 2) 新版 Tasks API
        from mediapipe.tasks import python as mp_python
        from mediapipe.tasks.python import vision

        model_path = _ensure_model()
        options = vision.FaceLandmarkerOptions(
            base_options=mp_python.BaseOptions(model_asset_path=str(model_path)),
            running_mode=vision.RunningMode.VIDEO,
            num_faces=MAX_FACES,
            min_face_detection_confidence=0.5,
            min_face_presence_confidence=0.5,
            min_tracking_confidence=0.5,
            output_face_blendshapes=True,   # 52 路面部动作单元（表情/困惑检测）
            output_facial_transformation_matrixes=False,
        )
        self._landmarker = vision.FaceLandmarker.create_from_options(options)
        self._api = "tasks"

    def process_full(self, frame_bgr):
        """返回 (faces, blendshapes)。

        faces: 每项 (478,2) 像素坐标，按人脸高度降序（主脸在前）；
        blendshapes: 与 faces 对齐的 {category_name: score} 列表
                     （旧版 API / 推理失败时为 None）。
        """
        h, w = frame_bgr.shape[:2]
        rgb = np.ascontiguousarray(frame_bgr[:, :, ::-1])

        if self._api == "solutions":
            try:
                results = self._mesh.process(rgb)
            except Exception:
                return [], None
            if not results.multi_face_landmarks:
                return [], None
            lms_list = [lm.landmark for lm in results.multi_face_landmarks]
            shapes = None
        else:
            mp = self._mp
            ts_ms = int(time.monotonic() * 1000)
            if ts_ms <= self._last_ts_ms:
                ts_ms = self._last_ts_ms + 1
            self._last_ts_ms = ts_ms
            mp_image = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
            try:
                result = self._landmarker.detect_for_video(mp_image, ts_ms)
            except Exception:
                return [], None
            if not result.face_landmarks:
                return [], None
            lms_list = result.face_landmarks
            shapes = []
            for bs in (result.face_blendshapes or []):
                try:
                    shapes.append({c.category_name: float(c.score) for c in bs})
                except Exception:
                    shapes.append({})
            if len(shapes) != len(lms_list):
                shapes = None

        # faces 与 blendshapes 必须同步过滤/排序：只过滤 faces 会让表情系数
        # 整体错位一格，把 A 脸的表情安到 B 脸上
        pairs = []
        bs_list = shapes if shapes is not None else [None] * len(lms_list)
        for lms, bs in zip(lms_list, bs_list):
            pts = np.array([(lm.x * w, lm.y * h) for lm in lms], dtype=np.float64)
            if pts.shape[0] >= 468:
                pairs.append((pts, bs))
        # 主脸 = 画面中最大的一张（通常是用户本人）
        order = sorted(range(len(pairs)),
                       key=lambda i: float(pairs[i][0][:, 1].max() - pairs[i][0][:, 1].min()),
                       reverse=True)
        pairs = [pairs[i] for i in order]
        faces = [p[0] for p in pairs]
        if shapes is not None:
            shapes = [p[1] for p in pairs]
        return faces, shapes

    def process_multi(self, frame_bgr):
        """返回人脸列表（每项 (478,2) 像素坐标），按人脸高度降序（主脸在前）。"""
        faces, _ = self.process_full(frame_bgr)
        return faces

    def process(self, frame_bgr):
        """返回 (478, 2) np.float64 像素坐标（主脸）；未检测到人脸返回 None。"""
        faces = self.process_multi(frame_bgr)
        return faces[0] if faces else None

    def close(self):
        try:
            if self._mesh is not None:
                self._mesh.close()
        except Exception:
            pass
        try:
            if self._landmarker is not None:
                self._landmarker.close()
        except Exception:
            pass
