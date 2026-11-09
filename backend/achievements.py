"""成就 / 游戏化：连续专注徽章、连续学习天数、周目标挑战。

从已完成会话的 summary 计算，可重复调用（纯读操作）；
用于仪表盘、家长端 /m、学习画像与每日日报，增强对目标用户群的吸引力。
"""
import time
from datetime import date, timedelta

BADGE_DEFS = (
    {"id": "first_focus", "name": "初次专注", "desc": "完成第一次有效专注（≥1 分钟）",
     "target": 1, "unit": "次"},
    {"id": "focus_30", "name": "专注半小时", "desc": "累计专注满 30 分钟",
     "target": 30, "unit": "分钟"},
    {"id": "focus_300", "name": "专注五小时", "desc": "累计专注满 5 小时",
     "target": 300, "unit": "分钟"},
    {"id": "focus_1800", "name": "专注三十小时", "desc": "累计专注满 30 小时",
     "target": 1800, "unit": "分钟"},
    {"id": "deep_25", "name": "深度学习", "desc": "单次专注片段达到 25 分钟",
     "target": 25, "unit": "分钟"},
    {"id": "sharp", "name": "高能状态", "desc": "单次会话平均注意力 ≥ 90 分（≥5 分钟）",
     "target": 90, "unit": "分"},
    {"id": "streak_3", "name": "连续三天", "desc": "连续 3 天进行专注学习",
     "target": 3, "unit": "天"},
    {"id": "streak_7", "name": "连续七天", "desc": "连续 7 天进行专注学习",
     "target": 7, "unit": "天"},
    {"id": "week_goal", "name": "周目标达成", "desc": "本周专注时长达到目标",
     "target": 600, "unit": "分钟"},
    {"id": "early_bird", "name": "清晨学习者", "desc": "7:30 前开始一次专注 ≥15 分钟的会话",
     "target": 1, "unit": "次"},
    {"id": "focus_60", "name": "专注一小时", "desc": "累计专注满 1 小时",
     "target": 60, "unit": "分钟"},
    {"id": "focus_120", "name": "专注两小时", "desc": "累计专注满 2 小时",
     "target": 120, "unit": "分钟"},
    {"id": "focus_600", "name": "专注十小时", "desc": "累计专注满 10 小时",
     "target": 600, "unit": "分钟"},
    {"id": "focus_1200", "name": "专注二十小时", "desc": "累计专注满 20 小时",
     "target": 1200, "unit": "分钟"},
    {"id": "focus_3000", "name": "专注五十小时", "desc": "累计专注满 50 小时",
     "target": 3000, "unit": "分钟"},
    {"id": "sessions_5", "name": "五次坚持", "desc": "完成 5 次有效专注会话",
     "target": 5, "unit": "次"},
    {"id": "sessions_25", "name": "稳扎稳打", "desc": "完成 25 次有效专注会话",
     "target": 25, "unit": "次"},
    {"id": "sessions_100", "name": "百次专注", "desc": "完成 100 次有效专注会话",
     "target": 100, "unit": "次"},
    {"id": "streak_60", "name": "双月同行", "desc": "连续 60 天进行专注学习",
     "target": 60, "unit": "天"},
    {"id": "deep_60", "name": "专注一小时挑战", "desc": "单次专注片段达到 60 分钟",
     "target": 60, "unit": "分钟"},
    {"id": "week_goal_10", "name": "十周目标达成", "desc": "累计达成每周专注目标 10 次",
     "target": 10, "unit": "周"},
    {"id": "focus_3600", "name": "专注百小时", "desc": "累计专注满 100 小时",
     "target": 6000, "unit": "分钟"},
    {"id": "deep_15", "name": "稳步深入", "desc": "单次专注片段达到 15 分钟",
     "target": 15, "unit": "分钟"},
    {"id": "deep_45", "name": "沉浸时刻", "desc": "单次专注片段达到 45 分钟",
     "target": 45, "unit": "分钟"},
    {"id": "streak_14", "name": "半月坚持", "desc": "连续 14 天进行专注学习",
     "target": 14, "unit": "天"},
    {"id": "streak_30", "name": "月度习惯", "desc": "连续 30 天进行专注学习",
     "target": 30, "unit": "天"},
    {"id": "sessions_10", "name": "十次启程", "desc": "完成 10 次有效专注会话",
     "target": 10, "unit": "次"},
    {"id": "sessions_50", "name": "专注常客", "desc": "完成 50 次有效专注会话",
     "target": 50, "unit": "次"},
    {"id": "week_goal_3", "name": "三周达标", "desc": "累计达成每周专注目标 3 次",
     "target": 3, "unit": "周"},
)


def _date_str(ts):
    return time.strftime("%Y-%m-%d", time.localtime(ts))


def _focus_minutes(summary):
    try:
        return float((summary.get("state_time") or {}).get("focused", 0.0)) / 60.0
    except Exception:
        return 0.0


def overview(store, cfg, now=None):
    now = now or time.time()
    week_goal_min = float(getattr(cfg, "weekly_goal_minutes", 600.0))
    sessions = store.list_sessions_with_summary(400)
    finished = [s for s in sessions
                if s.get("started_at") and s.get("duration") and s.get("summary")]

    total_focus = 0.0
    long_segment_max = 0.0
    best_avg = 0.0
    early_bird = False
    valid_sessions = 0
    day_focus = {}
    for s in finished:
        summary = s.get("summary") or {}
        fm = _focus_minutes(summary)
        total_focus += fm
        if fm >= 1.0:
            valid_sessions += 1
        long_segment_max = max(long_segment_max, float(summary.get("longest_focus_s") or 0.0))
        if float(s.get("duration") or 0.0) >= 300.0:
            best_avg = max(best_avg, float(s.get("avg_score") or 0.0))
        started = float(s.get("started_at"))
        d = _date_str(started)
        day_focus[d] = day_focus.get(d, 0.0) + fm
        if fm >= 15.0:
            lt = time.localtime(started)
            if lt.tm_hour < 7 or (lt.tm_hour == 7 and lt.tm_min < 30):
                early_bird = True

    # 连续学习天数：从今天（或昨天）向前数
    today = _date_str(now)
    yesterday = _date_str(now - 86400.0)
    streak = 0
    cursor = now
    if day_focus.get(today, 0.0) < 10.0:
        cursor = now - 86400.0
        if day_focus.get(yesterday, 0.0) < 10.0:
            cursor = now
    for _ in range(365):
        d = _date_str(cursor)
        if day_focus.get(d, 0.0) >= 10.0:
            streak += 1
            cursor -= 86400.0
        else:
            break

    # 当前自然周（周一至周日）；周目标徽章累计统计已经结束的自然周。
    today_date = date.fromisoformat(today)
    monday = today_date - timedelta(days=today_date.weekday())
    week_dates = [(monday + timedelta(days=i)).isoformat() for i in range(7)]
    week_focus = sum(day_focus.get(d, 0.0) for d in week_dates)
    week_progress = min(1.0, week_focus / max(1e-6, week_goal_min))

    current_week_key = monday.isoformat()
    completed_weeks = {}
    for day, minutes in day_focus.items():
        day_date = date.fromisoformat(day)
        week_key = (day_date - timedelta(days=day_date.weekday())).isoformat()
        if week_key != current_week_key:
            completed_weeks[week_key] = completed_weeks.get(week_key, 0.0) + minutes
    goal_weeks = sum(1 for minutes in completed_weeks.values()
                     if minutes >= week_goal_min)
    values = {
        "first_focus": valid_sessions,
        "sessions_5": valid_sessions,
        "sessions_10": valid_sessions,
        "sessions_25": valid_sessions,
        "sessions_50": valid_sessions,
        "sessions_100": valid_sessions,
        "focus_30": total_focus,
        "focus_60": total_focus,
        "focus_120": total_focus,
        "focus_300": total_focus,
        "focus_600": total_focus,
        "focus_1200": total_focus,
        "focus_1800": total_focus,
        "focus_3000": total_focus,
        "focus_3600": total_focus,
        "deep_15": long_segment_max / 60.0,
        "deep_25": long_segment_max / 60.0,
        "deep_45": long_segment_max / 60.0,
        "deep_60": long_segment_max / 60.0,
        "sharp": best_avg,
        "streak_3": streak,
        "streak_7": streak,
        "streak_14": streak,
        "streak_30": streak,
        "streak_60": streak,
        "week_goal": week_focus,
        "week_goal_3": goal_weeks,
        "week_goal_10": goal_weeks,
        "early_bird": 1 if early_bird else 0,
    }
    targets = {b["id"]: float(b["target"]) for b in BADGE_DEFS}
    targets["week_goal"] = week_goal_min

    badges = []
    for b in BADGE_DEFS:
        val = float(values.get(b["id"], 0.0))
        target = targets[b["id"]]
        progress = min(1.0, val / target) if target > 0 else 1.0
        badges.append({
            "id": b["id"], "name": b["name"], "desc": b["desc"],
            "earned": val >= target,
            "value": round(val, 1), "target": round(target, 1),
            "unit": b["unit"], "progress": round(progress, 3),
        })

    earned = sum(1 for b in badges if b["earned"])
    return {
        "badges": badges,
        "earned": earned,
        "total": len(badges),
        "streak_days": streak,
        "week": {
            "focus_minutes": round(week_focus, 1),
            "goal_minutes": round(week_goal_min, 1),
            "progress": round(week_progress, 3),
            "reached": week_focus >= week_goal_min,
        },
        "totals": {
            "focus_minutes": round(total_focus, 1),
            "sessions": valid_sessions,
            "best_avg_score": round(best_avg, 1) if best_avg is not None else None,
            "longest_focus_minutes": round(long_segment_max / 60.0, 1),
        },
        "today_focus_minutes": round(day_focus.get(today, 0.0), 1),
        "generated_at": now,
    }
