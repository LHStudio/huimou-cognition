"""应用级设置：少量用户偏好（演示面板开关等）持久化到 data/settings.json。

与 config.py 的区别：config 是算法阈值/启动参数（改代码或命令行），本模块
是运行时可改、立即生效并跨页面共享的用户设置。文件损坏/字段缺失一律回退默认值。

v1.15.1：文件为唯一真值。服务进程与桌面启动器是两个进程，共享同一份
settings.json；旧的「内存覆盖层优先」会让各进程读到自己那一份陈旧值（悬浮窗
自己关了、主页面却还显示「开」的根因）。现在写盘成功即清空覆盖层，且写盘用
原子 replace，避免半写入；只有写盘真正失败时才保留内存覆盖层兜底。
"""
import contextlib
import json
import os
import sys
import threading
import uuid

import config as app_config

_LOCK = threading.RLock()

# 全部设置项与默认值。新增设置只需在这里登记，GET/POST 自动生效。
DEFAULTS = {
    # 仪表盘是否显示「答辩演示快捷键」面板（1/2/3/4/0 快捷键同步生效/失效）
    "demo_panel": False,
    # 桌面悬浮窗：run_app.py 启动时读取，置顶小球实时显示分数（即时开关）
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

# 内存覆盖层：仅在「磁盘写失败」时暂存本次修改，保证本进程内仍生效。
# 写盘成功即清空——绝不让它盖住另一个进程刚写进文件的真值。
_MEMORY: dict = {}


def _lock_acquire(fd):
    """跨平台文件锁获取：Windows 用 msvcrt，POSIX 用 fcntl（局部 import 兼顾两平台）。"""
    if sys.platform == "win32":
        import msvcrt
        msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
    else:
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_EX)


def _lock_release(fd):
    if sys.platform == "win32":
        import msvcrt
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_UN)


@contextlib.contextmanager
def _exclusive():
    """跨进程互斥：服务进程、桌面启动器、Tk 悬浮窗线程会并发写 settings.json，
    threading.RLock 只挡同进程线程。用一把文件锁包住「读-合并-写-replace」全事务，
    避免两个进程各读到旧快照后互相覆盖（lost update）。
    """
    fd = os.open(str(_PATH) + ".lock", os.O_CREAT | os.O_RDWR, 0o600)
    try:
        if os.fstat(fd).st_size == 0:   # msvcrt.locking 要求被锁区域真实存在
            os.write(fd, b"\0")
        os.lseek(fd, 0, os.SEEK_SET)
        _lock_acquire(fd)
        try:
            yield
        finally:
            os.lseek(fd, 0, os.SEEK_SET)
            _lock_release(fd)
    finally:
        os.close(fd)


def _load_raw():
    """磁盘文件为权威；_MEMORY 只在写盘失败时作为兜底叠加（此时通常为空）。"""
    raw = {}
    try:
        with open(_PATH, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            raw.update(data)
    except Exception:
        pass
    raw.update(_MEMORY)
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
    """合并写入设置，返回更新后的完整设置。仅接受已登记的字段。

    从文件真值出发合并 patch，再原子落盘；写盘成功清空内存覆盖层，
    保证跨进程读到的都是最新文件值。
    """
    if not isinstance(patch, dict):
        patch = {}
    # 进程内 RLock + 跨进程文件锁：把「读-合并-写-replace」整段包成一个事务，
    # 否则两个进程会各自读到旧快照、后写覆盖先写（lost update）。
    with _LOCK, _exclusive():
        raw = _load_raw()
        for k in DEFAULTS:
            if k in patch:
                v = bool(patch[k]) if isinstance(DEFAULTS[k], bool) else patch[k]
                raw[k] = v
        # 唯一 tmp：多进程共用固定 .json.tmp 会互相 truncate，导致 os.replace
        # 抛 FileNotFoundError 或写到一半被覆盖；用 pid+随机后缀隔离每次写入。
        tmp = _PATH.with_name("%s.tmp.%d.%s" % (
            _PATH.name, os.getpid(), uuid.uuid4().hex[:8]))
        try:
            app_config.DATA_DIR.mkdir(parents=True, exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(raw, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, _PATH)   # 原子替换：读者不会看到写了一半的文件
            _MEMORY.clear()
        except Exception:
            # 写盘失败（只读目录/磁盘满）：仅把本次 patch 记进覆盖层，本进程内生效
            for k in DEFAULTS:
                if k in patch:
                    _MEMORY[k] = (bool(patch[k]) if isinstance(DEFAULTS[k], bool)
                                  else patch[k])
        finally:
            # 成功时 tmp 已被 os.replace 消费（unlink 抛 FileNotFoundError，被吞）；
            # 失败时清掉半写入的临时文件，避免残留。
            with contextlib.suppress(OSError):
                os.unlink(tmp)
        # 在事务内返回：锁外返回可能被其它进程的并发写覆盖，POST 响应与刚写值不一致。
        return get_settings()
