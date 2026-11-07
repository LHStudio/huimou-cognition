"""应用级设置：少量用户偏好（演示面板开关等）持久化到 data/settings.json。

与 config.py 的区别：config 是算法阈值/启动参数（改代码或命令行），本模块
是运行时可改、立即生效并跨页面共享的用户设置。文件损坏/字段缺失一律回退默认值。
"""
import json
import threading

import config as app_config

_LOCK = threading.Lock()

# 全部设置项与默认值。新增设置只需在这里登记，GET/POST 自动生效。
DEFAULTS = {
    # 仪表盘是否显示「答辩演示快捷键」面板（1/2/3/4/0 快捷键同步生效/失效）
    "demo_panel": False,
    # 桌面悬浮窗：run_app.py 启动时读取，置顶小球实时显示分数（重启应用后生效）
    "floating": False,
    # 悬浮窗上次拖动位置 "x,y"（物理像素，多屏虚拟桌面坐标）；空表示用默认右上角
    "floating_pos": "",
    # 悬浮窗不透明度（百分比 55~100）：右键菜单可调，弱化置顶窗口对内容的遮挡
    "floating_alpha": 100,
    # AI 大模型（DeepSeek 等 OpenAI 兼容端点）：设置页可改，覆盖 .env 同名变量；
    # API key 为敏感信息，API 层脱敏（读取只返回是否已设置），文件不进版本库
    "llm_base_url": "",
    "llm_api_key": "",
    "llm_model": "",
    # 每周专注目标（分钟）：学习画像页可改，成就「周目标达成」实时生效
    "weekly_goal_minutes": 600,
    # ---- 家长端（/m）偏好：家长自己调，孩子端只显示目标 ----
    # 孩子昵称（空则统称"孩子"）
    "parent_child_name": "",
    # 每日专注目标（分钟）：0 表示按周目标 / 7 自动折算
    "parent_daily_goal_minutes": 0,
    # 家长期望的单次会话平均分（低于它才提醒）
    "parent_target_score": 75,
    # 免打扰时段：此时段内只保留健康类提示，学习类提醒降级
    "parent_quiet_hours": "22:00-07:00",
    # 家长提醒总开关（关闭后只保留中性/正向提示）
    "parent_alerts_enabled": True,
}

_PATH = app_config.DATA_DIR / "settings.json"

# 内存覆盖层：磁盘写失败（只读目录/磁盘满）时本次运行内的修改依然生效
_MEMORY: dict[str, object] = {}


def _load_raw():
    raw = dict(_MEMORY)
    try:
        with open(_PATH, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            for k, v in data.items():
                raw.setdefault(k, v)
    except Exception:
        pass
    return raw


def get_settings():
    """当前设置（缺省字段补默认值）。"""
    with _LOCK:
        raw = _load_raw()
    out = dict(DEFAULTS)
    for k in DEFAULTS:
        if k in raw:
            out[k] = raw[k]
    # 布尔型设置强转
    out["demo_panel"] = bool(out["demo_panel"])
    out["floating"] = bool(out["floating"])
    return out


def update_settings(patch):
    """合并写入设置，返回更新后的完整设置。仅接受已登记的字段。"""
    if not isinstance(patch, dict):
        patch = {}
    with _LOCK:
        for k in DEFAULTS:
            if k in patch:
                v = bool(patch[k]) if isinstance(DEFAULTS[k], bool) else patch[k]
                _MEMORY[k] = v
        raw = _load_raw()
        for k in DEFAULTS:
            if k in _MEMORY:
                raw[k] = _MEMORY[k]
        try:
            app_config.DATA_DIR.mkdir(parents=True, exist_ok=True)
            with open(_PATH, "w", encoding="utf-8") as f:
                json.dump(raw, f, ensure_ascii=False, indent=2)
        except Exception:
            pass   # 写盘失败不致命：内存覆盖层保证本次运行内仍然生效
    return get_settings()
