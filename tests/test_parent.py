# -*- coding: utf-8 -*-
"""家长模式（/m）聚合与规则引擎回归测试（v1.13.0 新板块）。

无需摄像头、无需网络，直接运行：
    .venv\\Scripts\\python tests\\test_parent.py

覆盖：
  [1] 空库：overview 结构完整、headline 有兜底、不抛异常
  [2] 造数据：今日 / 本周（自然周）/ 近 7 天趋势 / 徽章 / 计划完成度
  [3] 实时视图：fake manager.snapshot() → live 块字段映射正确
  [4] 规则引擎：疲劳 / 娱乐应用 / 分心风险 / 今日落后 / 本周落后 / 深夜 / 连续记录
  [5] 免打扰时段：跨零点解析 + warn 降级为 info + 总开关关闭后降级
  [6] 建议：正向优先、条数上限 5、无数据兜底
  [7] 家长偏好：昵称 / 每日目标（0 = 周目标/7）/ 目标分
"""
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("HM_NO_DOTENV", "1")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import config as app_config
from backend import achievements
from backend import parent
from backend.storage.session_store import SessionStore

PASS = 0
FAIL = 0


def check(name, cond):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [PASS] %s" % name)
    else:
        FAIL += 1
        print("  [FAIL] %s" % name)


def _seed(store, now):
    """今天 30 分钟专注 + 昨天 10 分钟，用于验证今日/本周/趋势。"""
    plans = [
        ("s_today", 0, 82.0, {"focused": 1800.0, "distracted": 300.0, "fatigued": 60.0,
                              "normal": 240.0}),
        ("s_yday", 1, 74.0, {"focused": 600.0, "distracted": 120.0}),
    ]
    for sid, offset, avg, state_time in plans:
        started = now - offset * 86400.0 - 1800.0
        store.create_session(sid, started, "camera")
        summary = {"state_time": state_time,
                   "per_minute": [{"minute": m, "avg_score": avg, "distracted_s": 0.0}
                                  for m in range(10)]}
        store.finish_session(sid, started + 2400.0, 2400.0, avg, summary)


def _fake_manager(snap):
    class _M:
        def snapshot(self):
            return snap
    return _M()


def _codes(alerts):
    return [a["code"] for a in alerts]


def test_empty(tmp):
    print("[1] 空库")
    cfg = app_config.Config()
    store = SessionStore(str(Path(tmp) / "empty.db"))
    now = time.mktime((2026, 1, 6, 20, 0, 0, 0, 0, -1))   # 2026-01-06 周二 20:00
    ov = parent.overview(store, cfg, now=now)
    for key in ("generated_at", "as_of", "weekday", "profile", "headline", "live",
                "today", "week", "plan", "badges", "streak_days", "best_hour",
                "alerts", "tips", "days", "privacy"):
        check("overview 含字段 %s" % key, key in ov)
    check("空库 live 为 None", ov["live"] is None)
    check("空库 headline 有兜底文案", bool((ov["headline"] or {}).get("text")))
    check("空库今日 sessions=0", ov["today"]["sessions"] == 0)
    check("空库今日 progress=0", ov["today"]["progress"] == 0)
    check("空库本周 progress=0", ov["week"]["progress"] == 0)
    check("空库计划不存在", ov["plan"]["exists"] is False)
    check("空库趋势 7 天骨架", len(ov["days"]) == 7)
    check("空库建议非空", len(ov["tips"]) >= 1)
    check("隐私声明为只同步数值", ov["privacy"]["no_video"] is True)
    check("as_of 为日期时间文本", len(ov["as_of"]) == 16)
    return cfg


def test_data(cfg, tmp):
    print("[2] 造数据聚合")
    store = SessionStore(str(Path(tmp) / "data.db"))
    now = time.mktime((2026, 1, 6, 20, 0, 0, 0, 0, -1))
    _seed(store, now)
    ov = parent.overview(store, cfg, now=now)

    t = ov["today"]
    check("今日 focus≈30 分钟", abs((t["focus_minutes"] or 0) - 30.0) < 1.5)
    check("今日分心≈5 分钟", abs((t["distracted_minutes"] or 0) - 5.0) < 0.5)
    check("今日疲劳≈1 分钟", abs((t["fatigued_minutes"] or 0) - 1.0) < 0.2)
    check("今日会话数=1", t["sessions"] == 1)
    check("今日均分≈82", abs((t["avg_score"] or 0) - 82.0) < 0.5)
    check("今日 weekday=周二", t["weekday"] == "周二")
    check("今日目标=周目标/7≈85.7", abs(t["goal_minutes"] - 600.0 / 7.0) < 0.2)
    check("今日与昨日对比=+20", abs((t["delta_minutes"] or 0) - 20.0) < 1.0)

    w = ov["week"]
    check("本周（周一起）含今日+昨日专注 ≈40", abs(w["focus_minutes"] - 40.0) < 2.0)
    check("本周会话数=2", w["sessions"] == 2)
    check("本周 progress≈0.067", abs(w["progress"] - 40.0 / 600.0) < 0.01)
    check("本周达标=False", w["reached"] is False)
    check("本周还剩≈560 分钟", abs(w["remaining_minutes"] - 560.0) < 3.0)
    check("本周剩余天数=5（周二）", w["days_left"] == 5)
    check("本周每日所需≈112", abs(w["need_per_day"] - 112.0) < 3.0)
    check("本周有效天数=2", w["active_days"] == 2)

    check("趋势最后一天是今天", ov["days"][-1]["date"] == t["date"])
    check("趋势 is_today 标记唯一", sum(1 for d in ov["days"] if d.get("is_today")) == 1)
    check("趋势 ratio 在 0..1", all(0 <= d["ratio"] <= 1 for d in ov["days"]))
    check("徽章总数与定义一致", ov["badges"]["total"] == len(achievements.BADGE_DEFS))
    check("徽章下一枚有进度", ov["badges"]["next"] is None or "progress" in ov["badges"]["next"])
    check("连续天数>=1", ov["streak_days"] >= 1)

    # 计划块
    plan = {"created_at": now - 600, "items": [
        {"id": "p1", "text": "复习错题 20 分钟", "tag": "纠错", "done": True},
        {"id": "p2", "text": "背 30 个单词", "tag": "专注", "done": False},
    ]}
    ov2 = parent.overview(store, cfg, plan=plan, now=now)
    check("计划 total=2 done=1", ov2["plan"]["total"] == 2 and ov2["plan"]["done"] == 1)
    check("计划 progress=0.5", abs(ov2["plan"]["progress"] - 0.5) < 1e-6)
    check("计划非 stale（当天生成）", ov2["plan"]["stale"] is False)
    old_plan = dict(plan, created_at=now - 3 * 86400.0)
    check("跨天计划标记 stale", parent.overview(store, cfg, plan=old_plan, now=now)["plan"]["stale"] is True)
    return store, now


def test_live(cfg, store, now):
    print("[3] 实时视图映射")
    snap = {
        "type": "snapshot", "t": now, "session_active": True, "state": "focused",
        "state_label": "专注", "score": 84.2, "present": True,
        "focus_streak": 1080.0, "study_time": 2400.0, "fun_time": 300.0,
        "forecast": {"risk": 0.31, "level": "low"},
        "desktop": {"title": "第一章 绪论.pptx", "app": "wpp.exe", "category": "study", "idle_s": 12},
        "gaze": {"zone": "center", "zone_label": "注视屏幕中央"},
        "eye": {"perclos": 0.12, "blink_rate": 16.0, "closed": False},
        "env": {"brightness": 128.0, "extra_faces": 0},
        "expression": {"confusion": 0.1, "label_cn": "平静"},
        "pomodoro": {"active": True, "phase": "focus", "phase_label": "专注",
                     "remaining": 900.0, "cycle": 2, "focus_min": 25.0, "break_min": 5.0,
                     "adaptive": True},
        "goal": {"target_s": 1500.0, "target_score": 80.0, "progress": 0.72, "reached": False},
    }
    ov = parent.overview(store, cfg, manager=_fake_manager(snap), now=now)
    lv = ov["live"]
    check("live 存在", lv is not None)
    check("live.state_label=专注", lv["state_label"] == "专注")
    check("live 专注连续 18 分钟", abs(lv["focus_streak_minutes"] - 18.0) < 0.1)
    check("live 学习 40 分钟", abs(lv["study_minutes"] - 40.0) < 0.1)
    check("live 番茄剩余 15 分钟", abs(lv["pomodoro"]["remaining_minutes"] - 15.0) < 0.1)
    check("live 目标 25 分钟", abs(lv["goal"]["target_minutes"] - 25.0) < 0.1)
    check("live 前台窗口透传", lv["desktop"]["title"].endswith(".pptx"))
    check("专注时刻 headline tone=good", ov["headline"]["tone"] == "good")
    check("headline 含连续分钟", "连续" in ov["headline"]["text"])


def test_rules():
    print("[4] 规则引擎")
    cfg = app_config.Config()
    now = time.mktime((2026, 1, 6, 20, 0, 0, 0, 0, -1))
    prof = parent._profile(parent.PARENT_DEFAULTS, cfg)

    tired = {"state": "fatigued", "state_label": "疲劳", "active": True,
             "eye": {"perclos": 0.35}, "env": {}, "desktop": {}, "pomodoro": {}, "goal": {}}
    alerts = parent.build_alerts(now=now, live=tired, today={}, week={}, plan={},
                                 cfg=cfg, profile=prof, days=[], streak=0)
    check("疲劳触发 alert", alerts and alerts[0]["code"] == "fatigued")
    check("疲劳为最高级 alert", alerts[0]["level"] == "alert")
    check("疲劳附行动建议", bool(alerts[0]["action"]))

    fun = {"state": "distracted", "state_label": "分心", "active": True, "fun_minutes": 12.0,
           "eye": {"perclos": 0.05}, "env": {"brightness": 120.0, "extra_faces": 1},
           "desktop": {"category": "fun", "title": "哔哩哔哩 - 番剧"}, "pomodoro": {}, "goal": {}}
    codes = _codes(parent.build_alerts(now=now, live=fun, today={}, week={}, plan={},
                                       cfg=cfg, profile=prof, days=[], streak=0))
    check("娱乐应用触发 fun_app", "fun_app" in codes)
    check("额外人脸触发 extra_face", "extra_face" in codes)

    risk = {"state": "focused", "state_label": "专注", "active": True, "risk": 0.95,
            "eye": {"perclos": 0.05}, "env": {"brightness": 120.0},
            "desktop": {}, "pomodoro": {}, "goal": {}}
    codes = _codes(parent.build_alerts(now=now, live=risk, today={}, week={}, plan={},
                                       cfg=cfg, profile=prof, days=[], streak=0))
    check("高风险触发 risk_high", "risk_high" in codes)

    today_behind = {"sessions": 1, "focus_minutes": 20.0, "goal_minutes": 90.0,
                    "progress": 0.22, "elapsed_ratio": 0.83, "avg_score": 70.0}
    codes = _codes(parent.build_alerts(now=now, live=None, today=today_behind, week={},
                                       plan={}, cfg=cfg, profile=prof, days=[], streak=0))
    check("今日落后触发 today_behind", "today_behind" in codes)

    today_ok = {"sessions": 2, "focus_minutes": 100.0, "goal_minutes": 90.0,
                "progress": 1.0, "elapsed_ratio": 0.5, "reached": True, "avg_score": 88.0}
    codes = _codes(parent.build_alerts(now=now, live=None, today=today_ok, week={},
                                       plan={}, cfg=cfg, profile=prof, days=[], streak=0))
    check("达标触发 today_goal", "today_goal" in codes)
    check("达标不再报落后", "today_behind" not in codes)

    # 成绩下滑：需要一个近 7 天基准
    days = [{"date": "2026-01-01", "minutes": 40.0, "avg_score": 90.0},
            {"date": "2026-01-05", "minutes": 40.0, "avg_score": 90.0},
            {"date": "2026-01-06", "minutes": 40.0, "avg_score": 70.0}]
    today_low = {"sessions": 1, "focus_minutes": 25.0, "goal_minutes": 90.0,
                 "progress": 0.3, "elapsed_ratio": 0.4, "avg_score": 70.0}
    codes = _codes(parent.build_alerts(now=now, live=None, today=today_low, week={},
                                       plan={}, cfg=cfg, profile=prof, days=days, streak=0))
    check("均分下滑触发 score_drop", "score_drop" in codes)

    week_behind = {"focus_minutes": 100.0, "goal_minutes": 600.0, "progress": 0.17,
                   "elapsed_ratio": 0.57, "remaining_minutes": 500.0, "days_left": 3,
                   "need_per_day": 167.0}
    codes = _codes(parent.build_alerts(now=now, live=None, today={}, week=week_behind,
                                       plan={}, cfg=cfg, profile=prof, days=[], streak=0))
    check("本周落后触发 week_behind", "week_behind" in codes)

    late = time.mktime((2026, 1, 6, 23, 10, 0, 0, 0, -1))
    night = {"state": "focused", "active": True, "eye": {"perclos": 0.05},
             "env": {"brightness": 120.0}, "desktop": {}, "pomodoro": {}, "goal": {}}
    alerts = parent.build_alerts(now=late, live=night, today={"focus_minutes": 80.0},
                                 week={}, plan={}, cfg=cfg, profile=prof, days=[], streak=0)
    check("深夜触发 late_night", "late_night" in _codes(alerts))
    check("免打扰时段 warn 降级 info",
          [a["level"] for a in alerts if a["code"] == "late_night"] == ["info"])

    no_sess = time.mktime((2026, 1, 6, 17, 0, 0, 0, 0, -1))
    codes = _codes(parent.build_alerts(now=no_sess, live=None, today={"sessions": 0},
                                       week={}, plan={}, cfg=cfg, profile=prof, days=[], streak=0))
    check("下午无会话提醒 no_session", "no_session" in codes)

    codes = _codes(parent.build_alerts(now=now, live=None, today={"sessions": 0, "focus_minutes": 0},
                                       week={}, plan={}, cfg=cfg, profile=prof, days=[], streak=4))
    check("连击将断提醒 streak_risk", "streak_risk" in codes)

    plan_done = {"exists": True, "total": 3, "done": 3}
    codes = _codes(parent.build_alerts(now=now, live=None, today={}, week={}, plan=plan_done,
                                       cfg=cfg, profile=prof, days=[], streak=0))
    check("计划完成触发 plan_done", "plan_done" in codes)
    plan_idle = {"exists": True, "total": 3, "done": 0}
    codes = _codes(parent.build_alerts(now=late, live=None, today={}, week={}, plan=plan_idle,
                                       cfg=cfg, profile=prof, days=[], streak=0))
    check("18 点后计划未启动 plan_idle", "plan_idle" in codes)

    many = {"sessions": 1, "focus_minutes": 20.0, "goal_minutes": 90.0, "progress": 0.1,
            "elapsed_ratio": 0.9, "avg_score": 60.0}
    got = parent.build_alerts(now=late, live=tired, today=many, week=week_behind,
                              plan=plan_idle, cfg=cfg, profile=prof, days=days, streak=5)
    check("告警条数上限 6", len(got) <= 6)
    check("告警按级别有序",
          [a["level"] for a in got] == sorted([a["level"] for a in got],
                                              key=lambda x: parent.LEVEL_ORDER[x]))


def test_quiet_and_switch():
    print("[5] 免打扰与开关")
    now = time.mktime((2026, 1, 6, 23, 0, 0, 0, 0, -1))
    q = parent._in_quiet(now, {"start": "22:00", "end": "07:00"})
    check("22:00-07:00 跨零点命中 23:00", q is True)
    check("22:00-07:00 命中 02:00",
          parent._in_quiet(time.mktime((2026, 1, 6, 2, 0, 0, 0, 0, -1)),
                           {"start": "22:00", "end": "07:00"}) is True)
    check("22:00-07:00 不命中 12:00",
          parent._in_quiet(time.mktime((2026, 1, 6, 12, 0, 0, 0, 0, -1)),
                           {"start": "22:00", "end": "07:00"}) is False)
    check("非法时段不命中", parent._in_quiet(now, {"start": "", "end": ""}) is False)

    cfg = app_config.Config()
    prof = parent._profile({"parent_alerts_enabled": False}, cfg)
    check("开关关闭后 alerts_enabled=False", prof["alerts_enabled"] is False)
    live = {"state": "fatigued", "state_label": "疲劳", "active": True,
            "eye": {"perclos": 0.5}, "env": {}, "desktop": {}, "pomodoro": {}, "goal": {}}
    alerts = parent.build_alerts(now=now, live=live, today={}, week={}, plan={},
                                 cfg=cfg, profile=prof, days=[], streak=0)
    check("开关关闭后 warn 降级 info", all(a["level"] in ("info", "good") for a in alerts))


def test_profile_and_tips():
    print("[6] 家长偏好与建议")
    cfg = app_config.Config()
    prof = parent._profile({"parent_child_name": "小明", "parent_daily_goal_minutes": 120,
                            "parent_target_score": 85}, cfg)
    check("昵称生效", prof["name"] == "小明")
    check("每日目标 120 分钟", prof["daily_goal_minutes"] == 120)
    check("目标分 85", prof["target_score"] == 85)
    check("每日目标为 0 时按周目标/7", parent._profile({"parent_daily_goal_minutes": 0},
                                                       cfg)["daily_goal_minutes"] > 1)
    check("昵称空白回落为孩子", parent._profile({"parent_child_name": "   "}, cfg)["name"] == "孩子")

    now = time.mktime((2026, 1, 6, 15, 0, 0, 0, 0, -1))
    tips = parent.build_tips(now=now, live=None,
                             today={"focus_minutes": 40.0, "delta_minutes": 12.0},
                             week={"remaining_minutes": 300.0, "days_left": 4,
                                   "need_per_day": 75.0, "reached": False},
                             plan={"exists": True, "total": 3, "done": 1},
                             cfg=cfg, profile=prof, days=[], streak=2)
    check("有专注数据时首条是正向肯定", tips and tips[0]["tone"] == "good")
    check("建议条数上限 5", len(tips) <= 5)
    tips_empty = parent.build_tips(now=now, live=None, today={"sessions": 0}, week={},
                                   plan={}, cfg=cfg, profile=prof, days=[], streak=0)
    check("无数据也有兜底建议", len(tips_empty) >= 1)
    check("无数据建议不为正向", all(t["tone"] != "good" for t in tips_empty))


def main():
    tmp = tempfile.mkdtemp()
    try:
        cfg = test_empty(tmp)
        store, now = test_data(cfg, tmp)
        test_live(cfg, store, now)
        test_rules()
        test_quiet_and_switch()
        test_profile_and_tips()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n== 结果: %d 通过, %d 失败 ==" % (PASS, FAIL))
    if FAIL:
        sys.exit(1)
    print("全部通过")


def test_all():
    "pytest 统一入口：等价于 python tests/test_parent.py 直跑。"
    rc = main()
    assert (rc or 0) == 0, "自检含失败项，详见测试输出"


if __name__ == "__main__":
    main()
