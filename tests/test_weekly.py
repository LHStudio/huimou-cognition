# -*- coding: utf-8 -*-
"""周报与按日状态聚合回归测试（v1.8.0 新板块）。

无需摄像头、无需网络，直接运行：
    .venv\\Scripts\\python tests\\test_weekly.py

覆盖：
  [1] analytics.overview 逐日聚合 state 状态时长（周报"状态分布"数据源）
  [2] build_weekly 返回 state(this/prev/delta_pct) / hourly / prev_daily
  [3] build_weekly_html 渲染 本周vs上周 / 状态分布 / 24小时时段画像 三个板块
  [4] svg.weekly_compare_bars / state_donut / hourly_bars 输出为良构 SVG
  [5] 空数据（全新库）不崩溃，板块仍可渲染
"""
import json
import shutil
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import analytics
from backend.report import svg_charts as svg
from backend.report import weekly as weekly_mod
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
    """造两周数据：本周 2 个会话（今天/3 天前），上周 2 个（8/9 天前）。"""
    plan = [
        # (sid, 开始偏移天, avg, 分心秒)
        ("today", 0, 82.0, 300.0),
        ("w3", 3, 76.0, 420.0),
        ("p8", 8, 64.0, 700.0),
        ("p9", 9, 58.0, 800.0),
    ]
    for sid, offset, avg, dist_s in plan:
        started = now - offset * 86400.0
        store.create_session(sid, started, "camera")
        summary = {
            "state_time": {"focused": 1500.0, "normal": 600.0,
                           "distracted": dist_s, "fatigued": 60.0},
            "per_minute": [{"minute": m, "avg_score": avg, "distracted_s": 0.0}
                           for m in range(5)],
        }
        store.finish_session(sid, started + 2460.0, 2460.0, avg, summary)


def main():
    tmp = tempfile.mkdtemp()
    try:
        now = 1761000000.0  # 固定时刻，保证日期分桶确定
        store = SessionStore(str(Path(tmp) / "t.db"))
        _seed(store, now)

        print("[1] analytics.overview 按日状态聚合")
        ov = analytics.overview(store, days=14, now=now)
        daily = {d["date"]: d for d in ov["daily"]}
        today_key = analytics._date_str(now)
        st = daily[today_key].get("state") or {}
        check("今日 state 含 focused=1500", abs(st.get("focused", 0.0) - 1500.0) < 1e-6)
        check("今日 state 含 distracted=300", abs(st.get("distracted", 0.0) - 300.0) < 1e-6)
        prev_day = daily[analytics._date_str(now - 8 * 86400.0)].get("state") or {}
        check("上周同口径聚合（distracted=700）", abs(prev_day.get("distracted", 0.0) - 700.0) < 1e-6)
        check("无会话日期 state 为空 dict",
              isinstance(daily[analytics._date_str(now - 5 * 86400.0)].get("state"), dict)
              and not daily[analytics._date_str(now - 5 * 86400.0)]["state"])

        print("[2] build_weekly 新增字段")
        p = weekly_mod.build_weekly(store, now=now)
        check("daily 7 天 + prev_daily 7 天", len(p["daily"]) == 7 and len(p["prev_daily"]) == 7)
        st_this = p["state"]["this"]
        check("本周 state 聚合 focused=3000", abs(st_this.get("focused", 0.0) - 3000.0) < 1e-6)
        check("上周 state 聚合 distracted=1500",
              abs(p["state"]["prev"].get("distracted", 0.0) - 1500.0) < 1e-6)
        check("delta_pct 为数值", isinstance(p["state"]["delta_pct"], (int, float)))
        check("hourly 24 桶", isinstance(p["hourly"], list) and len(p["hourly"]) == 24)

        print("[3] build_weekly_html 新板块")
        html = weekly_mod.build_weekly_html(p)
        for key in ("本周 vs 上周", "状态分布", "24 小时时段画像"):
            check("包含板块「%s」" % key, key in html)
        check("页脚为动态版本号", "v1.3" not in html)

        print("[4] SVG 良构性")
        for name, frag in (
            ("weekly_compare_bars", svg.weekly_compare_bars(p["daily"], p["prev_daily"])),
            ("state_donut", svg.state_donut(st_this)),
            ("hourly_bars", svg.hourly_bars(p["hourly"])),
        ):
            try:
                ET.fromstring(frag)
                check("%s 良构" % name, True)
            except ET.ParseError as exc:
                check("%s 良构（%s）" % (name, exc), False)
        cmp_svg = svg.weekly_compare_bars(p["daily"], p["prev_daily"])
        check("对比图含上周图例", "上周" in cmp_svg and "本周" in cmp_svg)

        print("[5] 空库不崩溃")
        empty_store = SessionStore(str(Path(tmp) / "empty.db"))
        p0 = weekly_mod.build_weekly(empty_store, now=now)
        check("空库 delta_pct 为 None", p0["state"]["delta_pct"] is None)
        html0 = weekly_mod.build_weekly_html(p0)
        check("空库三个板块仍渲染", all(k in html0 for k in
                                        ("本周 vs 上周", "状态分布", "24 小时时段画像")))
        try:
            ET.fromstring(svg.weekly_compare_bars([], []))
            check("空输入对比图良构", True)
        except ET.ParseError:
            check("空输入对比图良构", False)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n== 结果: %d 通过, %d 失败 ==" % (PASS, FAIL))
    if FAIL:
        sys.exit(1)
    print("全部通过")



def test_all():
    "pytest 统一入口：等价于 python tests/test_weekly.py 直跑。"
    rc = main()
    assert (rc or 0) == 0, "自检含失败项，详见测试输出"

if __name__ == "__main__":
    main()
