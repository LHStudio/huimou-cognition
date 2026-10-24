# -*- coding: utf-8 -*-
"""帧级分析结果数据结构（不依赖 numpy，演示模式可直接构造）。"""
from dataclasses import dataclass, field


@dataclass
class FrameAnalysis:
    """单帧（或单次采样）的多模态行为指标。"""

    ts: float = 0.0                 # 流水线时钟（秒）
    present: bool = False           # 是否检测到人脸
    extra_faces: int = 0            # 除主脸外检测到的其他人脸数量（他人干扰）
    brightness: float = 0.0         # 画面平均亮度 0~255（环境光线估计）
    phase: str = "focus"            # 学习阶段（focus / break，由番茄钟写入）
    desktop: object = None          # 桌面活动（标题/应用/分类），摄像头模式由监控线程写入

    # ---- 头部姿态（度）----
    yaw: float = 0.0                # 偏航，正=用户右侧
    pitch: float = 0.0              # 俯仰，正=抬头
    roll: float = 0.0               # 侧倾

    # ---- 视线（眼球在眼眶中的归一化偏移，中心=0）----
    gaze_h: float = 0.0             # 正=向用户右侧
    gaze_v: float = 0.0             # 正=向下
    eye_h_deg: float = 0.0          # 眼球水平角度（正=右）
    eye_v_deg: float = 0.0          # 眼球垂直角度（正=上）
    combined_h: float = 0.0         # 头部+眼球水平融合角度
    combined_v: float = 0.0         # 头部+眼球垂直融合角度（正=上）
    gaze_zone: str = "center"

    # ---- 眼部状态 ----
    ear: float = 0.0                # 眼睛纵横比
    ear_baseline: float = 0.30
    eye_closed: bool = False
    blink: int = 0                  # 本帧是否完成一次眨眼
    perclos: float = 0.0            # 60s 窗口闭眼比例
    blink_rate: float = 0.0         # 次/分
    blink_total: int = 0

    # ---- 嘴部 / 行为 ----
    mar: float = 0.0                # 嘴部纵横比
    yawning: bool = False           # 本帧是否完成一次哈欠
    yawn_rate: float = 0.0          # 次/分（近 5 分钟）
    yawn_total: int = 0
    fidget: float = 0.0             # 小动作/坐姿波动 0~1
    closeness: float = 1.0          # 人脸尺度 / 基线，>1 更近
    face_h: float = 0.0             # 人脸像素高度

    # ---- 表情 / 情绪（blendshapes 或关键点回退）----
    confusion: float = 0.0          # 困惑度 0~1（皱眉+眯眼+抿嘴）
    boredom: float = 0.0            # 无聊度 0~1（嘴角下垂+目光下移）
    smile: float = 0.0              # 愉悦度 0~1
    expression: str = "neutral"     # neutral/thinking/confused/bored/happy

    # ---- 键盘鼠标行为（由桌面监控线程统计，仅计数）----
    input_rate: float = 0.0         # 键鼠输入频率（次/分）

    # ---- 身体姿态（MediaPipe Pose，主脸单人；v1.7.0 第 7 维）----
    pose_ok: bool = False           # 本帧是否取得有效姿态数据（关闭/不可用为 False）
    hand_face: float = 0.0          # 手腕靠近面部程度 0~1（托腮/玩手机）
    torso_tilt: float = 0.0         # 躯干（双肩连线）倾斜角（度）

    # ---- 执行层 ----
    fps: float = 0.0
    extra_analyses: object = None   # 其他人脸的轻量分析（课堂模式逐人统计用）

    # ---- 融合层（由 AttentionScorer 回填）----
    score: float = 0.0
    state: str = "normal"
    components: dict = field(default_factory=dict)
