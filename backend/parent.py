"""家长模式聚合层：把工程视角的实时快照与历史统计，翻译成家长能直接用的结论。

家长打开 /m 只想在三秒内回答三个问题：
    1. 现在怎么样？（在做、专注多久、状态、有没有异常）
    2. 今天/本周到底学了多少？达没达标？
    3. 我现在该做什么？（提醒、鼓励、还是别打扰）

所以本模块不返回"数据表"，而是返回「头条 + 今日 + 本周 + 计划 + 徽章 + 告警 + 建议」这七块
家长语言的结构；原始序列（逐日/逐时）只作为底部趋势的辅助。

设计约束
--------
* 纯规则、零 LLM、零网络：答辩/断网/无 API Key 环境下结果完全可复现。
* 单向只读：不改会话、不训练模型、不落盘任何画面；隐私边界由调用方（路由）守住。
* 单一数据来源：实时 = SessionManager.snapshot()，历史 = analytics / achievements，
  计划 = coach.load_plan()，家长偏好 = app_settings（parent_* 字段）。
* 所有阈值尽量读 cfg（config.py 是算法阈值的唯一来源），只在家长语义处新增常量。
"""

import contextlib
import time

from backend import achievements as achievements_mod
from backend import analytics

WEEKDAY_CN = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")

# 告警分级：alert（需要立刻处理）/ warn（今天要关注）/ info（知道就好）/ good（值得肯定）
LEVEL_ORDER = {"alert": 0, "warn": 1, "info": 2, "good": 3}

# 家长偏好默认值（与 app_settings.DEFAULTS 的 parent_* 字段一一对应）
PARENT_DEFAULTS = {
    "parent_child_name": "",            # 孩子昵称，空则称"孩子"
    "parent_daily_goal_minutes": 0,     # 每日专注目标（分钟），0 = 周目标 / 7
    "parent_target_score": 75,          # 单次会话期望平均分
    "parent_quiet_hours": "22:00-07:00",  # 免打扰时段：此时段内只保留健康类提示
    "parent_alerts_enabled": True,      # 总开关（关掉后只保留 good/info）
}


# ---------------------------------------------------------------- 小工具
def _f(v, default=0.0):
    """安全转 float：None/''/脏数据一律回默认值。"""
    try:
        if v is None or v == "":
            return default
        return float(v)
    except (TypeError, ValueError):
        return default


def _r(v, digits=1):
    """四舍五入；None 原样返回（前端据此显示 '--'）。"""
    if v is None:
        return None
    try:
        return round(float(v), digits)
    except (TypeError, ValueError):
        return None


def _minutes(seconds):
    return round(_f(seconds) / 60.0, 1)


def _date_str(ts):
    return time.strftime("%Y-%m-%d", time.localtime(ts))


def _hm(ts):
    return time.strftime("%H:%M", time.localtime(ts))


def _week_start(now):
    """本周一 00:00（家长理解"本周"就是周一到今天，不是滚动 7 天）。"""
    lt = time.localtime(now)
    midnight = now - (lt.tm_hour * 3600 + lt.tm_min * 60 + lt.tm_sec)
    return midnight - lt.tm_wday * 86400.0


def _settings(settings):
    """合并家长偏好：缺字段补默认值，类型脏则回落。"""
    src = settings if isinstance(settings, dict) else {}
    out = dict(PARENT_DEFAULTS)
    for k, dv in PARENT_DEFAULTS.items():
        if k not in src:
            continue
        v = src[k]
        if isinstance(dv, bool):
            out[k] = bool(v)
        elif isinstance(dv, int):
            try:
                out[k] = int(v)
            except (TypeError, ValueError):
                out[k] = dv
        else:
            out[k] = str(v or "")
    return out


def _profile(settings, cfg, now=None):
    """家长视角的对象画像：昵称 + 两个目标 + 免打扰（含"此刻是否在免打扰中"）。"""
    weekly_goal = max(1.0, _f(getattr(cfg, "weekly_goal_minutes", 600.0), 600.0))
    daily = _f(settings.get("parent_daily_goal_minutes"))
    if daily <= 0:
        daily = weekly_goal / 7.0
    m1, _, m2 = str(settings.get("parent_quiet_hours") or "").partition("-")
    quiet = {"raw": "%s-%s" % (m1, m2) if m2 else "",
             "start": m1.strip(), "end": m2.strip()}
    return {
        "name": (str(settings.get("parent_child_name") or "").strip() or "孩子"),
        "daily_goal_minutes": round(daily, 1),
        "weekly_goal_minutes": round(weekly_goal, 1),
        "target_score": int(settings.get("parent_target_score") or 75),
        "quiet_hours": quiet,
        "alerts_enabled": bool(settings.get("parent_alerts_enabled", True)),
        # v1.13.0：页面要能直接说"现在是免打扰中 / 提醒已关"，否则设置看起来生效却什么也没发生
        "in_quiet": _in_quiet(_f(now, time.time()), quiet),
    }


def _in_quiet(now, quiet):
    """是否处于免打扰时段（支持跨零点，如 22:00-07:00）。"""
    start, end = quiet.get("start") or "", quiet.get("end") or ""
    try:
        sh, sm = [int(x) for x in start.split(":")[:2]]
        eh, em = [int(x) for x in end.split(":")[:2]]
    except (TypeError, ValueError):
        return False
    lt = time.localtime(now)
    cur = lt.tm_hour * 60 + lt.tm_min
    a, b = sh * 60 + sm, eh * 60 + em
    if a == b:
        return False
    return (a <= cur < b) if a < b else (cur >= a or cur < b)


def _state_label(state, cfg=None):
    labels = {"focused": "专注", "distracted": "分心", "fatigued": "疲劳",
              "away": "离开", "normal": "一般", "unknown": "未知"}
    return labels.get(str(state or ""), str(state or "未知"))


# ---------------------------------------------------------------- 实时视图
def _live(manager, cfg=None):
    """实时快照 → 家长看得懂的"此刻"；无 manager（测试/演示）时返回 None。"""
    if manager is None:
        return None
    try:
        snap = manager.snapshot()
    except Exception:
        return None
    if not isinstance(snap, dict) or not snap:
        return None

    pomo = snap.get("pomodoro") or {}
    goal = snap.get("goal") or {}
    desk = snap.get("desktop") or {}
    eye = snap.get("eye") or {}
    env = snap.get("env") or {}
    fc = snap.get("forecast") or {}
    expr = snap.get("expression") or {}
    state = str(snap.get("state") or "unknown")
    study_s = _f(snap.get("study_time"))
    fun_s = _f(snap.get("fun_time"))
    return {
        "active": bool(snap.get("session_active")),
        "state": state,
        "state_label": snap.get("state_label") or _state_label(state),
        "present": bool(snap.get("present", True)),
        "score": _r(snap.get("score")),
        "focus_streak_minutes": _minutes(snap.get("focus_streak")),
        "study_minutes": _minutes(study_s),
        "fun_minutes": _minutes(fun_s),
        "risk": _r(fc.get("risk"), 3),
        "risk_level": str(fc.get("level") or ""),
        # 预测窗口（秒）：文案里的"N 秒分心风险"必须来自配置，不能写死在页面
        "lead_s": _r(getattr(cfg, "predict_horizon_s", 15.0), 0),
        "focus_ratio": _r(study_s / (study_s + fun_s), 3) if (study_s + fun_s) > 0 else None,
        "desktop": {"title": str(desk.get("title") or ""),
                    "app": str(desk.get("app") or ""),
                    "category": str(desk.get("category") or ""),
                    "idle_minutes": _minutes(desk.get("idle_s"))},
        "gaze": {"zone": str(snap.get("gaze", {}).get("zone") or ""),
                 "label": str(snap.get("gaze", {}).get("zone_label") or "")},
        "eye": {"perclos": _r(eye.get("perclos"), 3),
                "blink_rate": _r(eye.get("blink_rate"), 1),
                "closed": bool(eye.get("closed"))},
        "env": {"brightness": _r(env.get("brightness"), 1),
                "extra_faces": int(env.get("extra_faces") or 0)},
        "expression": {"label_cn": str(expr.get("label_cn") or ""),
                       "confusion": _r(expr.get("confusion"), 3)},
        "pomodoro": {"active": bool(pomo.get("active")),
                     "phase": str(pomo.get("phase") or ""),
                     "phase_label": str(pomo.get("phase_label") or ""),
                     "remaining_minutes": _minutes(pomo.get("remaining")),
                     "cycle": int(pomo.get("cycle") or 0),
                     "focus_min": _r(pomo.get("focus_min")),
                     "break_min": _r(pomo.get("break_min")),
                     "adaptive": bool(pomo.get("adapted") or pomo.get("adaptive"))},
        "goal": {"target_minutes": _minutes(goal.get("target_s")),
                 "target_score": _r(goal.get("target_score")),
                 "progress": _r(goal.get("progress"), 3),
                 "reached": bool(goal.get("reached"))},
    }


# ---------------------------------------------------------------- 今日 / 本周
def _hours(ova):
    """今日 24 小时专注分布（家长看"今天哪个时段最在状态"）。

    数据来自 analytics.overview 的 today_hourly（逐分钟映射到小时）；
    没有分钟级数据的会话按开始小时整段计入，保证老数据也有形状。
    """
    src = [x for x in (ova.get("today_hourly") or []) if isinstance(x, dict)]
    by_hour = {}
    for x in src:
        with contextlib.suppress(TypeError, ValueError):
            by_hour[int(_f(x.get("hour"), -1))] = x
    out = []
    for h in range(24):
        b = by_hour.get(h) or {}
        out.append({
            "hour": h,
            "minutes": _r(b.get("minutes")),
            "focus_minutes": _r(b.get("focus_minutes")),
            "avg_score": _r(b.get("avg_score")),
        })
    return out


def _peak(hours):
    """今日最专注的时段（专注≥5 分钟才认，避免一分钟也算"黄金时段"）。"""
    best = None
    for b in hours or []:
        fm = _f(b.get("focus_minutes"))
        if fm < 5.0:
            continue
        if best is None or fm > _f(best.get("focus_minutes")):
            best = b
    if best is None:
        return None
    h = int(best["hour"])
    return {"hour": h,
            "label": "%02d:00-%02d:00" % (h, (h + 1) % 24),
            "focus_minutes": _r(best.get("focus_minutes"))}


def _today(ova, profile, now):
    """今日汇总：时长 + 专注/分心/疲劳构成 + 目标进度 + 与昨日对比。"""
    t = ova.get("today") or {}
    st = t.get("state") or {}
    focus = _f(t.get("focus_minutes"))
    goal = max(1.0, _f(profile.get("daily_goal_minutes"), 60.0))
    lt = time.localtime(now)
    elapsed_ratio = round(min(1.0, (lt.tm_hour * 3600 + lt.tm_min * 60 + lt.tm_sec) / 86400.0), 3)

    yesterday_key = _date_str(now - 86400.0)
    y = next((d for d in (ova.get("daily") or []) if d.get("date") == yesterday_key), {})
    y_focus = _f(y.get("focus_minutes"))
    hours = _hours(ova)

    return {
        "date": str(t.get("date") or _date_str(now)),
        "label": str(t.get("label") or "今天"),
        "weekday": WEEKDAY_CN[lt.tm_wday],
        "sessions": int(t.get("sessions") or 0),
        "minutes": _r(t.get("minutes")),
        "focus_minutes": _r(focus),
        "distracted_minutes": _minutes(st.get("distracted")),
        "fatigued_minutes": _minutes(st.get("fatigued")),
        "away_minutes": _minutes(st.get("away")),
        "avg_score": _r(t.get("avg_score")),
        "goal_minutes": _r(goal),
        "progress": _r(min(1.0, focus / goal), 3),
        "reached": focus >= goal,
        "elapsed_ratio": elapsed_ratio,
        "pace_minutes": _r(goal * elapsed_ratio),          # 按时间进度"应到"多少
        "yesterday_focus_minutes": _r(y_focus),
        "delta_minutes": _r(focus - y_focus) if y_focus > 0 else None,
        "hours": hours,
        "peak": _peak(hours),
    }


def _week(ova, cfg, profile, now):
    """自然周（周一 00:00 至今）：专注/会话/均分/还差多少/每天需多少。"""
    start_date = _date_str(_week_start(now))
    focus = 0.0
    minutes = 0.0
    sessions = 0
    score_num = 0.0
    score_den = 0.0
    active_days = 0
    for d in ova.get("daily") or []:
        if str(d.get("date") or "") < start_date:
            continue
        fm = _f(d.get("focus_minutes"))
        focus += fm
        minutes += _f(d.get("minutes"))
        sessions += int(d.get("sessions") or 0)
        dur = _f(d.get("minutes"))
        if d.get("avg_score") is not None and dur > 0:
            score_num += _f(d.get("avg_score")) * dur
            score_den += dur
        if fm >= 10.0:
            active_days += 1

    goal = max(1.0, _f(profile.get("weekly_goal_minutes"), 600.0))
    lt = time.localtime(now)
    days_left = 6 - lt.tm_wday                    # 周一→6，周日→0
    remaining = max(0.0, goal - focus)
    return {
        "label": "本周（周一起）",
        "focus_minutes": _r(focus),
        "minutes": _r(minutes),
        "sessions": sessions,
        "avg_score": _r(score_num / score_den, 1) if score_den > 0 else None,
        "goal_minutes": _r(goal),
        "progress": _r(min(1.0, focus / goal), 3),
        "reached": focus >= goal,
        "remaining_minutes": _r(remaining),
        "days_left": days_left,
        "need_per_day": _r(remaining / days_left, 0) if days_left > 0 else _r(remaining, 0),
        "active_days": active_days,
        "elapsed_ratio": _r(min(1.0, (lt.tm_wday + 1) / 7.0), 3),
    }


# ---------------------------------------------------------------- 计划 / 徽章 / 趋势
def _plan_block(plan, now):
    """学习计划完成度（coach 生成、孩子勾选）。"""
    if not isinstance(plan, dict):
        return {"exists": False, "total": 0, "done": 0, "progress": 0.0, "items": [],
                "created_text": "", "stale": False,
                "note": "还没有今日学习计划，可在 AI 教练页一键生成"}
    items = [it for it in (plan.get("items") or [])
             if isinstance(it, dict) and str(it.get("text") or "").strip()]
    done = sum(1 for it in items if it.get("done"))
    created = _f(plan.get("created_at"))
    created_text = _hm(created) if created > 0 else ""
    stale = bool(created > 0) and _date_str(created) != _date_str(now)
    total = len(items)
    return {
        "exists": True,
        "total": total,
        "done": done,
        "progress": _r(done / total, 3) if total else 0.0,
        "items": [{"text": str(it.get("text"))[:100], "tag": str(it.get("tag") or "专注"),
                   "done": bool(it.get("done"))} for it in items[:6]],
        "created_text": created_text,
        "stale": stale,
        "note": ("计划生成于 %s，已不是今天的" % created_text) if stale else "",
    }


def _badge_block(ach):
    """徽章进度：家长看"孩子攒到几个、下一枚差多少"。"""
    badges = ach.get("badges") or []
    earned = [b for b in badges if b.get("earned")]
    pending = [b for b in badges if not b.get("earned")]
    nxt = None
    if pending:
        best = max(pending, key=lambda b: _f(b.get("progress")))
        nxt = {"name": str(best.get("name") or ""), "desc": str(best.get("desc") or ""),
               "value": _r(best.get("value")), "target": _r(best.get("target")),
               "unit": str(best.get("unit") or ""), "progress": _r(best.get("progress"), 3)}
    return {"earned": len(earned), "total": len(badges),
            "names": [str(b.get("name") or "") for b in earned][:4], "next": nxt}


def _days(ova, count=7):
    """底部趋势条：最近 7 天的时长/专注/均分（含今天）。"""
    daily = [d for d in (ova.get("daily") or []) if isinstance(d, dict)][-count:]
    peak = max([_f(d.get("minutes")) for d in daily] + [1.0])
    out = []
    for d in daily:
        date = str(d.get("date") or "")
        try:
            wd = WEEKDAY_CN[time.strptime(date, "%Y-%m-%d").tm_wday]
        except (ValueError, TypeError):
            wd = ""
        out.append({
            "date": date,
            "weekday": wd,
            "label": wd or str(d.get("label") or "")[-2:],
            "minutes": _r(d.get("minutes")),
            "focus_minutes": _r(d.get("focus_minutes")),
            "avg_score": _r(d.get("avg_score")),
            "ratio": _r(_f(d.get("minutes")) / peak, 3),
            "is_today": date == _date_str(time.time()) or bool(d.get("is_today")),
        })
    return out


# ---------------------------------------------------------------- 规则引擎：告警
def build_alerts(now=None, live=None, today=None, week=None, plan=None, cfg=None,
                 profile=None, days=None, streak=0, limit=6):
    """家长告警规则表（纯函数，便于单测）。

    每条告警都带 code / level / title / detail / action，前端按 level 上色、
    按 action 给出下一步（不需要家长自己解读数字）。
    """
    now = _f(now, time.time())
    today = today or {}
    week = week or {}
    plan = plan or {}
    profile = profile or _profile(PARENT_DEFAULTS, cfg)
    live = live or {}
    days = days or []
    hour = time.localtime(now).tm_hour
    quiet = _in_quiet(now, profile.get("quiet_hours") or {})
    out = []

    def add(code, level, title, detail, action=""):
        if not profile.get("alerts_enabled", True) and level in ("alert", "warn"):
            level = "info"
        if quiet and level == "warn":
            level = "info"       # 免打扰时段：只记录，不催促
        out.append({"code": code, "level": level, "title": title,
                    "detail": detail, "action": action})

    # ---- 实时类 ----
    if live:
        perclos = _f(live.get("eye", {}).get("perclos"))
        fat_thr = _f(getattr(cfg, "perclos_fatigue", 0.30), 0.30)
        if live.get("state") == "fatigued" or perclos >= fat_thr:
            add("fatigued", "alert",
                "孩子看起来疲劳了",
                "眼睑闭合比例 %.0f%%，超过疲劳阈值 %.0f%%；当前状态「%s」"
                % (perclos * 100, fat_thr * 100, live.get("state_label") or "疲劳"),
                "建议现在休息 10-15 分钟（远眺/喝水），回来再进番茄钟")
        if live.get("state") == "away" and live.get("active"):
            add("away", "info", "暂时离开画面",
                "摄像头看不到人，计时仍在继续；离开时长会计入「离开」而不是专注",
                "如果孩子其实还在学，让他回到座位前调整一下摄像头角度")
        risk = _f(live.get("risk"))
        risk_thr = _f(getattr(cfg, "predict_risk_high", 0.90), 0.90)
        if risk >= risk_thr:
            add("risk_high", "warn", "分心风险偏高",
                "预测模型给出未来 15 秒分心风险 %.0f%%（阈值 %.0f%%）" % (risk * 100, risk_thr * 100),
                "先别出声，观察 1 分钟；持续偏高再轻轻提醒")
        cat = str(live.get("desktop", {}).get("category") or "")
        if cat == "fun":
            title = str(live.get("desktop", {}).get("title") or "").strip()
            add("fun_app", "warn", "前台是娱乐应用",
                "当前前台窗口「%s」被判为娱乐，已持续 %s 分钟"
                % (title[:30] or "未知窗口", live.get("fun_minutes") or 0),
                "约定娱乐窗口（如完成 1 个番茄 = 10 分钟），避免直接对抗")
        faces = int(live.get("env", {}).get("extra_faces") or 0)
        if faces > 0:
            add("extra_face", "info", "画面里有其他人",
                "检测到 %d 张额外人脸，注意力分数已按干扰折扣计算" % faces,
                "如果是在讨论题目属正常；如果是一直有人陪伴，分数仅供参考")
        bright = live.get("env", {}).get("brightness")
        bright_thr = _f(getattr(cfg, "low_light_threshold", 55.0), 55.0)
        if bright is not None and _f(bright) < bright_thr:
            add("low_light", "info", "环境偏暗",
                "画面平均亮度 %.0f，低于建议值 %.0f" % (_f(bright), bright_thr),
                "开一盏台灯：亮度不足时更容易疲劳、眨眼频率也会上升")
        sedentary_s = _f(getattr(cfg, "sedentary_interval_s", 2700.0), 2700.0)
        if _f(live.get("study_minutes")) * 60.0 >= sedentary_s and not live.get("pomodoro", {}).get("active"):
            add("sedentary", "warn", "坐得有点久了",
                "本次已连续学习 %.0f 分钟没有起身" % _f(live.get("study_minutes")),
                "提醒站起来活动 2 分钟；或开启番茄钟让它自动排休息")
        pomo = live.get("pomodoro") or {}
        if pomo.get("active") and pomo.get("phase") == "break":
            add("pomodoro_break", "good", "正在按节奏休息",
                "第 %d 个番茄的休息段，还剩 %.0f 分钟" % (int(pomo.get("cycle") or 1),
                                                          _f(pomo.get("remaining_minutes"))),
                "别在这时候催他继续，休息是专注的一部分")
        if (live.get("goal") or {}).get("reached"):
            add("goal_reached", "good", "本次专注目标达成",
                "已达成 %.0f 分钟 / %.0f 分的目标" % (_f(live.get("goal", {}).get("target_minutes")),
                                                     _f(live.get("goal", {}).get("target_score"))),
                "这时候的一句具体肯定，比一整天的唠叨有效")

    # ---- 今日类 ----
    sessions = int(today.get("sessions") or 0)
    if sessions == 0 and hour >= 16:
        add("no_session", "info", "今天还没有学习记录",
            "到 %02d:%02d 为止系统没有采集到有效会话" % (hour, time.localtime(now).tm_min),
            "先确认孩子是否在学习（可能没开摄像头）；别急着下结论")
    elapsed = _f(today.get("elapsed_ratio"))
    progress = _f(today.get("progress"))
    if elapsed >= 0.5 and progress < elapsed * 0.6 and _f(today.get("focus_minutes")) > 0:
        add("today_behind", "warn", "今日节奏落后",
            "已过 %.0f%% 的白天，专注只到 %.0f%%（%.0f / %.0f 分钟）"
            % (elapsed * 100, progress * 100, _f(today.get("focus_minutes")),
               _f(today.get("goal_minutes"))),
            "把「还差 %.0f 分钟」拆成两个番茄，比笼统说「多学点」可执行"
            % max(0.0, _f(today.get("goal_minutes")) - _f(today.get("focus_minutes"))))
    elif today.get("reached"):
        add("today_goal", "good", "今日目标达成",
            "专注 %.0f 分钟，已达到每日目标 %.0f 分钟"
            % (_f(today.get("focus_minutes")), _f(today.get("goal_minutes"))),
            "剩下的时间可以安排复盘或娱乐，别再加码")

    # ---- 成绩类 ----
    today_score = today.get("avg_score")
    base_scores = [_f(d.get("avg_score")) for d in days[:-1]
                   if d.get("avg_score") is not None and _f(d.get("minutes")) >= 10]
    if today_score is not None and base_scores and _f(today.get("focus_minutes")) >= 15:
        base = sum(base_scores) / len(base_scores)
        if _f(today_score) <= base - 10.0:
            add("score_drop", "warn", "今天状态低于平时",
                "今日平均 %.0f 分，近 7 天平均 %.0f 分" % (_f(today_score), base),
                "先问「是不是没睡好 / 题目太难」，而不是「怎么又走神」")

    # v1.13.0：parent_target_score 以前是"死设置"——页面可改、文案说"低于它会提醒"，
    # 但规则表从不读，家长的期望分永远不触发任何提示。这里让它真正参与判断。
    target = int(profile.get("target_score") or 0)
    if (target > 0 and today_score is not None
            and _f(today.get("focus_minutes")) >= 15 and _f(today_score) < target):
        add("score_below_target", "warn", "今日平均分低于你设的期望",
            "今日平均 %.0f 分，你设的期望是 %d 分（差 %.0f 分）"
            % (_f(today_score), target, target - _f(today_score)),
            "期望分只用来对照趋势，别当成一次考试的成绩；先看今天的专注时长是否正常")

    # ---- 本周类 ----
    if week.get("reached"):
        add("week_goal", "good", "本周专注目标达成",
            "本周已专注 %.0f 分钟（目标 %.0f）" % (_f(week.get("focus_minutes")),
                                                 _f(week.get("goal_minutes"))), "")
    elif _f(week.get("elapsed_ratio")) >= 0.5 and _f(week.get("progress")) < _f(week.get("elapsed_ratio")) - 0.2:
        add("week_behind", "info", "本周进度偏慢",
            "本周已过 %.0f%%，专注完成 %.0f%%，还差 %.0f 分钟"
            % (_f(week.get("elapsed_ratio")) * 100, _f(week.get("progress")) * 100,
               _f(week.get("remaining_minutes"))),
            "剩 %d 天，每天 %.0f 分钟就能补上" % (int(week.get("days_left") or 0),
                                                _f(week.get("need_per_day"))))

    # ---- 计划类 ----
    if plan.get("exists") and plan.get("total"):
        if int(plan.get("done") or 0) == int(plan.get("total") or 0):
            add("plan_done", "good", "今日计划全部完成",
                "%d 项计划都打了勾" % int(plan.get("total") or 0), "记得把这份完成感说出来")
        elif not int(plan.get("done") or 0) and hour >= 18:
            add("plan_idle", "info", "今日计划一项都没开始",
                "共 %d 项计划，当前 0 项完成" % int(plan.get("total") or 0),
                "和孩子一起挑最容易的一项先做（两分钟启动法）")

    # ---- 连续记录 / 作息 ----
    if int(streak) >= 2 and _f(today.get("focus_minutes")) < 10.0 and hour >= 20:
        add("streak_risk", "info", "连续记录可能中断",
            "已连续 %d 天有专注记录，今天还没开始" % int(streak),
            "哪怕 10 分钟也算，先把记录接上")
    if (hour >= 22 or hour < 6) and (live.get("active") or _f(today.get("focus_minutes")) > 0):
        add("late_night", "warn", "深夜还在学习",
            "当前 %02d:%02d，属于免打扰时段 %s"
            % (hour, time.localtime(now).tm_min, (profile.get("quiet_hours") or {}).get("raw") or "—"),
            "熬夜换来的时长通常第二天就亏回去；把复盘挪到次日早晨")

    out.sort(key=lambda a: LEVEL_ORDER.get(a["level"], 9))
    return out if limit is None else out[:limit]


# ---------------------------------------------------------------- 规则引擎：建议
def build_tips(now=None, live=None, today=None, week=None, plan=None, cfg=None,
               profile=None, days=None, streak=0):
    """家长行动建议（正向优先，最多 5 条）：说什么 / 怎么做。"""
    now = _f(now, time.time())
    today = today or {}
    week = week or {}
    plan = plan or {}
    live = live or {}
    days = days or []
    profile = profile or _profile(PARENT_DEFAULTS, cfg)
    hour = time.localtime(now).tm_hour
    quiet = _in_quiet(now, profile.get("quiet_hours") or {})
    tips = []

    focus_today = _f(today.get("focus_minutes"))
    if focus_today >= 10.0:
        delta = today.get("delta_minutes")
        extra = ("，比昨天同期%s %.0f 分钟" % ("多" if _f(delta) >= 0 else "少", abs(_f(delta)))
                 if delta is not None else "")
        tips.append({"tone": "good", "title": "先肯定具体行为",
                     "detail": "「今天已经专注 %.0f 分钟%s，我看到你一直在座位上」——"
                               "夸「具体做了什么」比夸「聪明」更能维持动机。" % (focus_today, extra)})

    if live.get("state") == "fatigued" or _f(live.get("eye", {}).get("perclos")) >= _f(
            getattr(cfg, "perclos_fatigue", 0.30), 0.30):
        tips.append({"tone": "warn", "title": "该休息了，不是该更努力",
                     "detail": "疲劳状态下继续学，记住的内容留不住。让他离开屏幕 10 分钟，"
                               "回来后用 25+5 的番茄钟重启。"})
    elif _f(today.get("distracted_minutes")) >= 20.0:
        tips.append({"tone": "warn", "title": "先改环境，再谈自律",
                     "detail": "今天分心累计 %.0f 分钟。检查三件事：手机是否在手边、"
                               "是否有消息弹窗、桌面是否只留当前科目。" % _f(today.get("distracted_minutes"))})

    # v1.13.0：期望分也进建议（原来只在设置里显示，家长改完毫无反馈）
    target = int(profile.get("target_score") or 0)
    if (target > 0 and today.get("avg_score") is not None
            and focus_today >= 15.0 and _f(today.get("avg_score")) < target - 5.0):
        tips.append({"tone": "info", "title": "期望分只用来对照，不用来打分",
                     "detail": "今日平均 %.0f 分，你设的期望是 %d 分。比起追问分数，"
                               "更有效的是翻一下「今日时段分布」，看看哪个时段掉分最多，"
                               "把最难的科目挪到最专注的时段。" % (_f(today.get("avg_score")), target)})

    if not week.get("reached") and _f(week.get("remaining_minutes")) > 0 and int(week.get("days_left") or 0) > 0:
        tips.append({"tone": "info", "title": "把目标折算成每天",
                     "detail": "本周还差 %.0f 分钟，剩 %d 天，每天 %.0f 分钟即可达成——"
                               "把「再努力点」换成一个具体数字。" % (
                                   _f(week.get("remaining_minutes")), int(week.get("days_left") or 0),
                                   _f(week.get("need_per_day")))})

    if plan.get("exists") and plan.get("total"):
        left = int(plan.get("total") or 0) - int(plan.get("done") or 0)
        if left > 0:
            tips.append({"tone": "info", "title": "计划还剩 %d 项" % left,
                         "detail": "让孩子自己挑下一项（自主感比指令更有效）："
                                   "「你想先做哪个？还是先休息 5 分钟？」"})

    if not today.get("sessions"):
        tips.append({"tone": "info", "title": "先确认，再判断",
                     "detail": "今天还没有会话记录%s。可能是没开摄像头、也可能真的没开始，"
                               "先问一句「今天打算什么时候开始」，别用「你又没学」开场。"
                               % ("（现在 %02d:%02d）" % (hour, time.localtime(now).tm_min))})

    if quiet and hour >= 22:
        tips.append({"tone": "info", "title": "现在属于免打扰时段",
                     "detail": "免打扰时段（%s）内系统只记录不催促。孩子若还在学，"
                               "更值得提醒的是睡觉时间，而不是时长。"
                               % ((profile.get("quiet_hours") or {}).get("raw") or "—")})

    if not tips:
        tips.append({"tone": "info", "title": "先建立基线",
                     "detail": "还没有足够数据。让孩子用摄像头模式学满 5 分钟，"
                               "系统就能开始给出针对性的观察。"})
    return tips[:5]


def _headline(live, today, week, alerts, streak, name="孩子"):
    """一句话头条：家长抬眼就知道「此刻好不好」。"""
    name = str(name or "孩子")
    if live and live.get("active"):
        st = live.get("state")
        streak_min = int(_f(live.get("focus_streak_minutes")))
        if st == "focused":
            return {"tone": "good", "state": st, "label": "专注中",
                    "text": "%s正在专注%s" % (name, "，已连续 %d 分钟" % streak_min if streak_min >= 3 else "")}
        if st == "fatigued":
            return {"tone": "alert", "state": st, "label": "疲劳",
                    "text": "%s看起来累了，建议现在休息" % name}
        if st == "distracted":
            return {"tone": "warn", "state": st, "label": "分心",
                    "text": "%s暂时不在专注状态，已持续一段时间" % name}
        if st == "away":
            return {"tone": "info", "state": st, "label": "离开",
                    "text": "%s暂时离开了座位" % name}
        return {"tone": "info", "state": st or "unknown", "label": live.get("state_label") or "进行中",
                "text": "%s正在学习中" % name}
    if today.get("sessions"):
        return {"tone": "info", "state": "idle", "label": "未开始新会话",
                "text": "今天已专注 %.0f 分钟（%d 次），当前不在会话中"
                        % (_f(today.get("focus_minutes")), int(today.get("sessions") or 0))}
    if week.get("sessions"):
        return {"tone": "info", "state": "idle", "label": "今天还没开始",
                "text": "今天还没有学习记录；本周已专注 %.0f 分钟" % _f(week.get("focus_minutes"))}
    return {"tone": "info", "state": "empty", "label": "还没有数据",
            "text": "还没有可用的学习记录，开始一次会话后这里会实时更新"}


# ---------------------------------------------------------------- 汇总入口
def overview(store, cfg, manager=None, plan=None, settings=None, now=None):
    """家长端聚合总入口（一次调用拿全）。

    参数
    ----
    store    : SessionStore（读历史会话）
    cfg      : config.Config（读算法阈值与周目标）
    manager  : SessionManager | None（读实时快照；None 时 live 为 None）
    plan     : coach.load_plan() 的结果 | None
    settings : app_settings.get_settings() 的结果 | None（读 parent_* 偏好）
    now      : 固定时间戳（测试用；None 取当前时间）
    """
    now = _f(now, time.time())
    st = _settings(settings)
    profile = _profile(st, cfg, now)

    ova = analytics.overview(store, days=8, now=now)
    try:
        ach = achievements_mod.overview(store, cfg, now=now)
    except Exception:
        ach = {}
    live = _live(manager, cfg)
    today = _today(ova, profile, now)
    week = _week(ova, cfg, profile, now)
    plan_block = _plan_block(plan, now)
    badge_block = _badge_block(ach)
    days = _days(ova, 7)
    for d in days:
        d["is_today"] = d["date"] == today["date"]
    streak = int(ach.get("streak_days") or 0)

    alerts_all = build_alerts(now=now, live=live, today=today, week=week, plan=plan_block,
                              cfg=cfg, profile=profile, days=days, streak=streak, limit=None)
    alerts = alerts_all[:6]
    tips = build_tips(now=now, live=live, today=today, week=week, plan=plan_block,
                      cfg=cfg, profile=profile, days=days, streak=streak)
    totals = ova.get("totals") or {}
    best_hour = totals.get("best_hour")

    return {
        "generated_at": now,
        "as_of": "%s %s" % (_date_str(now), _hm(now)),
        "weekday": WEEKDAY_CN[time.localtime(now).tm_wday],
        "profile": profile,
        "headline": _headline(live, today, week, alerts, streak, profile.get("name") or "孩子"),
        "live": live,
        "today": today,
        "week": week,
        "plan": plan_block,
        "badges": badge_block,
        "streak_days": streak,
        "best_hour": ({"hour": best_hour, "text": "%d 点" % best_hour,
                       "avg_score": _r(totals.get("best_hour_score"))}
                      if best_hour is not None else None),
        "alerts": alerts,
        # 真实条数：alerts 只带前 6 条，页面标题写「共 N 条」必须用这个值
        "alert_total": len(alerts_all),
        "tips": tips,
        "days": days,
        "privacy": {"no_video": True,
                    "note": "家长端只同步学习数值与前台应用名/窗口标题（用于判断是否在学习），"
                            "不传输任何画面、摄像头帧或桌面截图"},
    }
