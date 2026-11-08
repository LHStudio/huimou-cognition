"""慧眸认知 - 全局配置

所有算法阈值、融合权重、运行时参数集中于此，便于调参与二次开发。
"""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
REPORT_DIR = DATA_DIR / "reports"
DB_PATH = DATA_DIR / "huimou.db"
CALIBRATION_PATH = DATA_DIR / "calibration.json"
STATIC_DIR = ROOT / "static"


def _load_dotenv(path=None):
    """极简 .env 加载：KEY=VALUE 逐行解析，写入 os.environ（不覆盖已有环境变量）。

    便于本地保存 HM_LLM_API_KEY 等敏感配置；.env 已在 .gitignore 中，不进版本库。
    设置 HM_NO_DOTENV=1 可禁用（如自动化测试需要确定性离线行为时）。
    """
    if str(os.environ.get("HM_NO_DOTENV", "")).strip().lower() in ("1", "true", "yes"):
        return
    p = Path(path) if path else (ROOT / ".env")
    try:
        if not p.is_file():
            return
        for line in p.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            key, val = key.strip(), val.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = val
    except Exception:
        pass


_load_dotenv()


def _env_int(key, default):
    """环境变量安全转 int：空串/非法值回退默认值，而不是让启动崩溃。"""
    raw = os.environ.get(key)
    if raw is None or str(raw).strip() == "":
        return default
    try:
        return int(str(raw).strip())
    except ValueError:
        print(f"[配置] 环境变量 {key}={raw!r} 不是合法整数，使用默认值 {default}")
        return default


def _env_float(key, default):
    raw = os.environ.get(key)
    if raw is None or str(raw).strip() == "":
        return default
    try:
        return float(str(raw).strip())
    except ValueError:
        print(f"[配置] 环境变量 {key}={raw!r} 不是合法数字，使用默认值 {default}")
        return default


def _env_flag(key, default=False):
    """布尔型环境变量：'1/true/yes/on' 开、'0/false/no/off' 关（未设置/空串回退默认值）。"""
    raw = str(os.environ.get(key, "")).strip().lower()
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    return default


class Config:
    """运行时配置对象，由 run.py 按命令行参数覆盖。"""

    def __init__(self):
        # ---------------- 服务 ----------------
        self.host = "127.0.0.1"
        self.port = 8012
        self.open_browser = True
        # LAN 模式鉴权（可选）：默认空=不启用；--host 0.0.0.0 暴露到局域网时
        # 建议设置 HM_LAN_TOKEN，则所有请求需携带 X-HM-Token 头 / ?token= / cookie
        self.lan_token = str(os.environ.get("HM_LAN_TOKEN", "")).strip()
        try:
            from backend.version import __version__ as _ver
        except Exception:  # pragma: no cover - 直接以脚本方式运行时的兜底
            _ver = "1.11.0"
        self.version = _ver

        # ---------------- 采集 ----------------
        self.camera_index = 0
        self.frame_width = 1280
        self.frame_height = 720
        self.mirror = True            # 镜像画面（自拍视角），更符合直觉
        self.process_every_n = 1      # 每 N 帧做一次 Face Mesh 推理（性能不足时调大）
        self.jpeg_quality = 82

        # ---------------- 演示模式 ----------------
        self.demo = False
        self.demo_speed = 1.0         # 演示时间加速倍率（模拟时钟倍速）

        # ---------------- 节流 ----------------
        self.snapshot_hz = 10.0       # WebSocket 推送频率
        self.record_hz = 2.0          # 会话采样记录频率

        # ---------------- 头部姿态符号约定 ----------------
        # 经过镜像画面 + solvePnP 后的实测方向；如与实际相反可在此翻转
        self.yaw_sign = -1.0          # 正值 = 头部向用户右侧转
        self.pitch_sign = 1.0         # 正值 = 抬头
        self.roll_sign = -1.0         # 仅用于展示

        # ---------------- 眨眼 / PERCLOS ----------------
        self.ear_close_ratio = 0.62   # EAR 低于 开眼基线*该系数 视为闭眼
        self.ear_min_baseline = 0.16  # EAR 基线保护下限
        self.blink_min_ms = 40        # 有效眨眼的最短闭眼时长
        self.blink_max_ms = 800       # 超过该时长视为"长时间闭眼"而非眨眼
        self.prolonged_close_ms = 1500  # 长时间闭眼（疲劳）判定
        self.perclos_window_s = 60.0  # PERCLOS 统计窗口

        # ---------------- 哈欠 ----------------
        self.mar_yawn_threshold = 0.62
        self.yawn_min_ms = 700

        # ---------------- 疲劳 / 分心阈值 ----------------
        self.perclos_fatigue = 0.30        # PERCLOS 进入疲劳阈值
        self.perclos_fatigue_exit = 0.16   # 疲劳解除阈值（滞回）
        self.blink_rate_low = 7.0          # 次/分，低于则提示
        self.blink_rate_high = 27.0        # 次/分，高于则提示
        self.fidget_window_s = 10.0        # 小动作（头部姿态波动）统计窗口
        self.fidget_high = 0.55            # 归一化小动作分 > 该值视为焦躁

        # ---------------- 注意力融合（七维：视线/头部/稳定/清醒/键鼠/表情/身体姿态）----------------
        # v1.7.0 加入"身体姿态"维度（MediaPipe Pose，主脸单人），原六维按比例归一
        self.w_gaze = 0.34
        self.w_head = 0.18
        self.w_stability = 0.14
        self.w_alertness = 0.11
        self.w_engagement = 0.08     # 键鼠活跃度（键盘鼠标行为融合）
        self.w_expression = 0.05     # 表情状态（困惑/无聊/愉悦）
        self.w_posture = 0.10        # 身体姿态（手脸距离/躯干倾斜）
        # MediaPipe Pose 开关（关闭或模型不可用时该维度取中性值，不参与事件）
        self.pose_enabled = True
        self.torso_tilt_limit_deg = 30.0   # 躯干倾斜归一上限（度）
        self.ema_tau_s = 1.2               # 注意力分数下降侧平滑时间常数（防抖）
        self.ema_tau_up_s = 0.6            # 上升侧时间常数（更快，进入专注的分数响应更跟手）
        self.eye_deg_per_unit_h = 75.0     # 眼球水平归一化偏移 -> 角度
        self.eye_deg_per_unit_v = 60.0     # 眼球垂直归一化偏移 -> 角度
        self.gaze_center_tol_deg = 15.0    # 视线"在屏"容差
        self.gaze_h_limit_deg = 42.0       # 水平偏航归一上限
        self.gaze_v_limit_deg = 38.0       # 垂直视线归一上限（独立于头部俯仰参数，垂直眼动范围略小于水平）
        self.head_yaw_free_deg = 38.0      # 头部旋转归一上限
        self.head_pitch_free_deg = 32.0
        self.score_focused = 75.0          # 进入专注的分数阈值
        self.score_distracted = 45.0       # 进入分心的分数阈值

        # 评分曲线（重平衡：正常注视可达 85-95 分，明显远离屏幕仍然低分）
        self.gaze_dev_exp = 1.1            # 视线偏离惩罚指数（>1：小偏差更宽容）
        self.head_dev_exp = 1.15           # 头部偏离惩罚指数（>1：更宽容）
        self.fidget_exp = 1.15             # 小动作惩罚指数（>1：小动作更宽容）
        self.gate_base = 0.5               # 视线门控基值（0.5~1.0，越低对远离屏幕越严格）

        # 疲劳封顶（软化：轻度自然眨眼不再压分）
        self.perclos_soft = 0.08           # PERCLOS 软起点（低于此值不封顶）
        self.fatigue_cap_drop = 45.0       # 封顶最大降幅（满分 -> 55）

        # ---------------- 状态机 ----------------
        self.state_min_dwell_s = 1.2       # 状态最短驻留
        self.focused_hold_s = 2.0
        self.distracted_hold_s = 2.5
        self.away_hold_s = 1.5
        self.fatigue_hold_s = 4.0
        self.too_close_ratio = 1.35        # 人脸高度/基线 > 该值提示距离过近
        self.too_far_ratio = 0.55

        # ---------------- 校准 ----------------
        self.calibration_duration_s = 3.0
        self.auto_calibration = True       # 无历史校准时自动采集基线

        # ---------------- 阅读姿态 / 视线门限 ----------------
        # 允许的"低头阅读"角度：向下看小角度（看资料/记笔记）不按分心计
        self.gaze_down_free_deg = 12.0

        # ---------------- 环境光线 ----------------
        self.low_light_threshold = 55.0    # 画面平均亮度低于该值视为光线不足
        self.low_light_hold_s = 5.0        # 持续时长
        self.low_light_interval_s = 180.0  # 提醒间隔

        # ---------------- 他人干扰（第二张人脸） ----------------
        self.extra_face_hold_s = 2.0       # 持续时长判定"他人干扰"
        self.extra_face_interval_s = 60.0  # 提醒间隔
        self.extra_face_penalty = 0.72     # 干扰期间注意力折扣

        # ---------------- 坐姿提醒 ----------------
        self.head_down_deg = 20.0          # 头部俯仰低于该值视为低头
        self.head_down_hold_s = 10.0
        self.tilt_deg = 14.0               # 头部侧倾阈值
        self.tilt_hold_s = 10.0
        self.posture_interval_s = 180.0    # 坐姿提醒间隔

        # ---------------- 疑似使用手机（启发式，非手机检测） ----------------
        # FaceMesh 只有人脸，无法直接看到手/手机；当「深度低头（超过阅读免罚区
        # 一倍以上）+ 键鼠无输入 + 前台非学习应用」同时成立时给出提示。
        # 注意：长时间看纸质材料也会命中，属自律参考信号。
        self.phone_suspect_deg = 28.0      # 低头角度阈值
        self.phone_suspect_hold_s = 8.0    # 持续时长
        self.phone_suspect_interval_s = 180.0  # 提醒间隔

        # ---------------- 身体姿态提醒（MediaPipe Pose，v1.7.0） ----------------
        self.hand_face_alert = 0.55        # 手脸接近度阈值（托腮/玩手机）
        self.hand_face_hold_s = 8.0        # 持续时长
        self.hand_face_interval_s = 180.0  # 提醒间隔
        self.slouch_deg = 22.0             # 躯干倾斜阈值（转身/侧趴）
        self.slouch_hold_s = 10.0
        self.slouch_interval_s = 180.0

        # ---------------- 久坐提醒 ----------------
        self.sedentary_interval_s = 45 * 60.0   # 连续在座时长
        self.sedentary_reset_away_s = 120.0     # 离开超过该时长视为起身，重置计时

        # ---------------- 番茄钟 ----------------
        self.pomodoro_focus_min = 25.0
        self.pomodoro_break_min = 5.0
        # 自适应番茄钟：检测到疲劳趋势（PERCLOS 高 / 分心风险高）时
        # 自动缩短专注段并延长休息，而不是死守固定的 25/5
        self.pomodoro_adaptive = True
        self.adaptive_tired_perclos = 0.24    # 高于该 PERCLOS 视为疲劳趋势
        self.adaptive_tired_hold_s = 20.0     # 疲劳趋势持续该时长后触发缩短
        self.adaptive_extend_break_min = 2.0  # 自动延长的休息分钟数
        self.adaptive_risk_high = 0.80        # 分心预测风险高于该值也视为疲劳趋势

        # ---------------- 分心预测预警（轻量序列模型） ----------------
        # 用历史会话数据在线训练一个轻量逻辑回归（纯 Python，无 GPU），
        # 基于最近 30s 的六维特征预测"未来 15s 内是否分心"。
        # 预警提前量 15s（v1.9：30s 太长，预警到达时用户已难以及时调整；
        # 特征窗口保持 30s 不动——窗口过短会让窗口统计（斜率/方差）噪声剧增）
        self.predict_window_s = 30.0       # 特征窗口
        self.predict_horizon_s = 15.0      # 预警提前量（未来 15 秒）
        self.predict_interval_s = 2.0      # 预测频率
        self.predict_risk_warn = 0.72      # 触发预警的风险阈值（v1.7.1 上调，降低误报）
        self.predict_risk_high = 0.90      # 高风险阈值（v1.7.1 上调）
        self.predict_min_samples = 60      # 少于该样本量退化为启发式模型
        # 时序卷积模型（双模型选型）：样本足够时与逻辑回归做时间切分回测对比
        self.predict_temporal_min_samples = 120   # 训练时序模型所需最少样本量
        self.predict_temporal_epochs = 160        # 时序模型训练轮数（纯 numpy，CPU 秒级）
        self.predict_temporal_target_far = 0.15   # 时序模型阈值标定的目标虚警率
        # 时序模型后端："cnn"（1D-CNN，默认）| "lstm"（v1.6.1 同接口可互换），
        # 也可用环境变量 HM_TEMPORAL_MODEL=lstm 切换；选型对比逻辑两者通用
        _tm = str(os.environ.get("HM_TEMPORAL_MODEL", "cnn")).strip().lower()
        self.predict_temporal_model = _tm if _tm in ("cnn", "lstm") else "cnn"

        # ---------------- 表情 / 情绪（blendshapes） ----------------
        self.expression_ema_tau_s = 2.0    # 表情平滑时间常数
        # 表情自训练分类头（规则蒸馏冷启动 + 在线/人工样本增量训练）
        self.expression_head_enabled = True
        self.expression_head_min_samples = 200   # 训练分类头所需最少样本量
        self.confusion_alert = 0.55        # 困惑告警阈值（持续产生事件）
        self.confusion_interval_s = 120.0  # 困惑提醒间隔

        # ---------------- 键盘鼠标行为融合（仅计数，不记录内容） ----------------
        self.input_poll_s = 0.25           # 输入活动采样间隔
        self.input_rate_full = 60.0        # 次/分 视为完全活跃（映射到 1.0；
                                           # 60 即正常打字/操作节奏，旧值 120 几乎达不到）

        # ---------------- 隐私打码演示模式 ----------------
        self.privacy_mode = False          # 启动时默认关闭，可运行时一键开启
        self.privacy_style = "blur"        # blur（高斯打码） / skeleton（骨架化）

        # ---------------- 演示快捷键（答辩互动） ----------------
        self.demo_force_s = 20.0           # 按 1/2/3 强制触发的持续时长

        # ---------------- 桌面活动监控（判断"是否在学习"） ----------------
        # 通过前台窗口标题/进程名分类：study（学习）/ fun（娱乐）/ neutral / idle
        # 仅在本机读取窗口标题，不截屏、不上传；按需增删关键词即可适配自己的常用软件
        self.desktop_monitor = True
        self.desktop_poll_s = 2.0            # 轮询间隔
        self.desktop_idle_s = 180.0          # 无键盘鼠标输入超过该时长视为"挂机"
        self.fun_alert_hold_s = 15.0         # 娱乐应用持续提醒阈值
        self.fun_alert_interval_s = 180.0    # 娱乐提醒间隔
        self.activity_study_apps = [
            "wps", "winword", "powerpnt", "excel", "et", "wpp",
            "acrobat", "acrord32", "foxit", "sumatrapdf", "cajviewer", "pdf",
            "notepad", "notepad++", "sublime_text", "code", "cursor",
            "pycharm", "idea", "clion", "eclipse", "jupyter", "matlab", "rstudio",
            "obsidian", "typora", "onenote", "zotero", "anki", "xmind", "mubu",
            "xuexitong", "chaoxing", "rainclassroom", "zoom", "teams",
            "dingtalk", "wemeet", "tencentmeeting",
        ]
        self.activity_study_keywords = [
            "课件", "讲义", "论文", "作业", "题", "课程", "笔记", "教程", "教材",
            "实验报告", "文献", "mooc", "中国大学", "学习通", "雨课堂", "超星", "知网",
            "pdf", "ppt", "word", "excel", "jupyter", "python", "c++", "java",
        ]
        self.activity_fun_apps = [
            "steam", "wegame", "leagueclient", "riotclient", "tslgame",
            "yuanshen", "genshinimpact", "starrail", "bh3", "dota2", "cs2",
            "gta5", "minecraft", "dnf", "crossfire", "cf",
            "douyin", "kuaishou", "iqiyi", "qqlive", "youku", "mgtv",
        ]
        self.activity_fun_keywords = [
            "抖音", "快手", "爱奇艺", "优酷", "腾讯视频", "芒果tv", "哔哩哔哩",
            "英雄联盟", "王者荣耀", "和平精英", "原神", "崩坏", "我的世界",
            "游戏", "直播", "斗鱼", "虎牙", "微博", "小红书", "youtube",
        ]

        # ---------------- 成就 / 游戏化 ----------------
        self.weekly_goal_minutes = 600.0   # 每周专注目标（分钟），成就页展示挑战进度

        # ---------------- 学习小组（局域网自动发现）----------------
        # 同一 WiFi 下的实例通过 UDP 广播互相发现（无需手输 IP/端口）；
        # 组播/广播被网络环境禁用时，仍可在小组页面手填地址加入。
        self.group_discovery_port = _env_int("HM_GROUP_DISCOVERY_PORT", 45888)

        # ---------------- 每日学习日报（SMTP 邮件 / Webhook 推送）----------------
        # 可推送给家长或自己；敏感口令优先从环境变量读取，不写入代码库：
        #   HM_SMTP_HOST / HM_SMTP_PORT / HM_SMTP_USER / HM_SMTP_PASS / HM_SMTP_TO
        #   HM_WEBHOOK（企业微信/钉钉/飞书等机器人 Webhook 地址）
        self.daily_report_enabled = _env_flag("HM_DAILY_ENABLED", False)
        self.daily_report_hour = max(0, min(23, _env_int("HM_DAILY_HOUR", 21)))
        self.daily_report_minute = max(0, min(59, _env_int("HM_DAILY_MINUTE", 0)))
        self.smtp_host = os.environ.get("HM_SMTP_HOST", "")
        self.smtp_port = _env_int("HM_SMTP_PORT", 465)
        self.smtp_user = os.environ.get("HM_SMTP_USER", "")
        self.smtp_pass = os.environ.get("HM_SMTP_PASS", "")
        self.smtp_to = os.environ.get("HM_SMTP_TO", "")
        self.webhook_url = os.environ.get("HM_WEBHOOK", "")

        # ---------------- AI 学习教练（报告对话解读）----------------
        # OpenAI 兼容端点；不配置 BASE_URL/MODEL 时自动回退本地规则引擎（离线可用）：
        #   HM_LLM_BASE_URL / HM_LLM_API_KEY / HM_LLM_MODEL / HM_LLM_TIMEOUT
        self.llm_base_url = os.environ.get("HM_LLM_BASE_URL", "").strip()
        self.llm_api_key = os.environ.get("HM_LLM_API_KEY", "")
        self.llm_model = os.environ.get("HM_LLM_MODEL", "").strip()
        self.llm_timeout_s = _env_float("HM_LLM_TIMEOUT", 30.0)
        # 智能体（Agent）模式：LLM 可用时教练通过工具调用主动取数/执行动作
        self.llm_agent_enabled = _env_flag("HM_LLM_AGENT", True)
        self.llm_agent_rounds = max(1, _env_int("HM_LLM_AGENT_ROUNDS", 4))   # 工具调用最大轮次
        self.coach_history_max = 12          # 服务端多轮对话记忆条数上限

    def ensure_dirs(self):
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        REPORT_DIR.mkdir(parents=True, exist_ok=True)


STATE_LABELS = {
    "focused": "专注",
    "normal": "一般",
    "distracted": "分心",
    "fatigued": "疲劳",
    "away": "离开",
}

STATE_COLORS = {
    "focused": "#22c55e",
    "normal": "#38bdf8",
    "distracted": "#f59e0b",
    "fatigued": "#ef4444",
    "away": "#64748b",
}

GAZE_ZONE_LABELS = {
    "center": "注视屏幕中央",
    "left": "看向左侧",
    "right": "看向右侧",
    "up": "抬头向上看",
    "down": "低头向下看",
    "left_up": "看向左上",
    "right_up": "看向右上",
    "left_down": "看向左下",
    "right_down": "看向右下",
}
