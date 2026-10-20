# -*- coding: utf-8 -*-
"""头部姿态估计：基于 solvePnP 的 6 点模型 + 欧拉角分解。

坐标系约定（输出前已按 config 符号校正）：
  yaw   正 = 头部向用户右侧转
  pitch 正 = 抬头
  roll  仅用于展示与稳定性评估
"""
import numpy as np
import cv2

# 标准人脸 3D 模型（OpenCV 经典模型按 ~1/7.7 缩放，单位近似 cm）
MODEL_POINTS = np.array(
    [
        [0.0, 0.0, 0.0],          # 鼻尖
        [0.0, -63.6, -12.5],      # 下巴
        [-43.3, 32.7, -26.0],     # 左眼外角（图像左侧）
        [43.3, 32.7, -26.0],      # 右眼外角（图像右侧）
        [-28.9, -28.9, -24.1],    # 左嘴角
        [28.9, -28.9, -24.1],     # 右嘴角
    ],
    dtype=np.float64,
)


class HeadPoseEstimator:
    """每帧调用 estimate()，内部对角度做 EMA 平滑。"""

    def __init__(self, cfg, smooth_alpha=0.5):
        self.cfg = cfg
        self.alpha = smooth_alpha
        self._sm = None
        # 镜像后图像左右互换：图像左侧外眼角是 landmark 263
        if cfg.mirror:
            self._ids = (1, 152, 263, 33, 291, 61)
        else:
            self._ids = (1, 152, 33, 263, 61, 291)

    def estimate(self, pts, w, h):
        """pts: (N,2) 像素坐标；返回 (yaw, pitch, roll) 度，失败返回 None。"""
        try:
            image_points = np.array([pts[i] for i in self._ids], dtype=np.float64)
            focal = float(w)
            cam = np.array(
                [[focal, 0.0, w / 2.0], [0.0, focal, h / 2.0], [0.0, 0.0, 1.0]],
                dtype=np.float64,
            )
            dist = np.zeros((4, 1), dtype=np.float64)
            ok, rvec, _tvec = cv2.solvePnP(
                MODEL_POINTS, image_points, cam, dist, flags=cv2.SOLVEPNP_ITERATIVE
            )
            if not ok:
                return None
            rmat, _ = cv2.Rodrigues(rvec)
            angles, *_ = cv2.RQDecomp3x3(rmat)
            pitch, yaw, roll = angles[0], angles[1], angles[2]
        except Exception:
            return None

        yaw = yaw * self.cfg.yaw_sign
        pitch = pitch * self.cfg.pitch_sign
        roll = roll * self.cfg.roll_sign
        # 数值保护
        yaw = max(-80.0, min(80.0, yaw))
        pitch = max(-70.0, min(70.0, pitch))
        roll = max(-70.0, min(70.0, roll))

        vals = (yaw, pitch, roll)
        if self._sm is None:
            self._sm = list(vals)
        else:
            a = self.alpha
            self._sm = [self._sm[i] + a * (vals[i] - self._sm[i]) for i in range(3)]
        return tuple(self._sm)

    def reset(self):
        self._sm = None
