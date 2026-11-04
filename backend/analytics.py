"""跨会话学习画像分析：今日统计、近 N 日趋势、24 小时时段画像。

数据来源：已完成会话的 summary（含 per_minute 与 state_time），
无需读取明细记录，聚合速度快、可随会话数量线性扩展。
"""
import contextlib
import time


def _date_str(ts):
    return time.strftime("%Y-%m-%d", time.localtime(ts))


def _label(ts):
    return time.strftime("%m-%d", time.localtime(ts))


def overview(store, days=7, now=None):
    now = now or time.time()
    days = max(1, min(30, int(days)))
    sessions = store.list_sessions_with_summary(400)
    finished = [s for s in sessions
                if s.get("duration") and s.get("avg_score") is not None
                and s.get("started_at")]

    # ---- 逐日骨架（最近 days 天）----
    daily_map = {}
    day_seq = []
    for i in range(days - 1, -1, -1):
        ts = now - i * 86400.0
        d = _date_str(ts)
        daily_map[d] = {"date": d, "label": _label(ts), "sessions": 0, "seconds": 0.0,
                        "focus_seconds": 0.0, "score_seconds": 0.0, "state": {}}
        day_seq.append(d)

    # ---- 24 小时骨架 ----
    hourly = [{"hour": h, "seconds": 0.0, "focus_seconds": 0.0, "score_seconds": 0.0}
              for h in range(24)]

    # ---- 今日 24 小时骨架（家长端"今天哪个时段最专注"用；只计今天开始的会话）----
    today_key = _date_str(now)
    today_hourly = [{"hour": h, "seconds": 0.0, "focus_seconds": 0.0, "score_seconds": 0.0}
                    for h in range(24)]

    total_seconds = 0.0
    total_focus = 0.0
    total_score_seconds = 0.0
    n_finished = 0

    for s in finished:
        summary = s.get("summary") or {}
        dur = float(s.get("duration") or 0.0)
        avg = float(s.get("avg_score") or 0.0)
        started = float(s.get("started_at"))
        state_time = summary.get("state_time") or {}
        focus_s = float(state_time.get("focused", 0.0))

        n_finished += 1
        total_seconds += dur
        total_focus += focus_s
        total_score_seconds += avg * dur

        d = _date_str(started)
        if d in daily_map:
            b = daily_map[d]
            b["sessions"] += 1
            b["seconds"] += dur
            b["focus_seconds"] += focus_s
            b["score_seconds"] += avg * dur
            # 按日聚合各状态时长（周报"状态分布"环图用；跨天会话整体计入开始日）
            bs = b["state"]
            for k, v in state_time.items():
                with contextlib.suppress(TypeError, ValueError):
                    bs[k] = bs.get(k, 0.0) + float(v or 0.0)

        # 逐分钟映射到小时
        per_minute = summary.get("per_minute") or []
        if per_minute:
            focus_per_min = focus_s / max(1, len(per_minute))
            for p in per_minute:
                ts_abs = started + float(p.get("minute", 0)) * 60.0
                h = int(time.localtime(ts_abs).tm_hour)
                hb = hourly[h]
                hb["seconds"] += 60.0
                hb["focus_seconds"] += focus_per_min
                hb["score_seconds"] += float(p.get("avg_score", 0.0)) * 60.0
                if d == today_key:
                    th = today_hourly[h]
                    th["seconds"] += 60.0
                    th["focus_seconds"] += focus_per_min
                    th["score_seconds"] += float(p.get("avg_score", 0.0)) * 60.0
        else:
            # 无分钟级数据：按会话开始小时粗分
            h = int(time.localtime(started).tm_hour)
            hourly[h]["seconds"] += dur
            hourly[h]["focus_seconds"] += focus_s
            hourly[h]["score_seconds"] += avg * dur
            if d == today_key:
                today_hourly[h]["seconds"] += dur
                today_hourly[h]["focus_seconds"] += focus_s
                today_hourly[h]["score_seconds"] += avg * dur

    # ---- 组装 ----
    def _fin(bucket):
        secs = bucket["seconds"]
        bucket = dict(bucket)
        bucket["minutes"] = round(secs / 60.0, 1)
        bucket["focus_minutes"] = round(bucket.pop("focus_seconds") / 60.0, 1)
        bucket["avg_score"] = round(bucket.pop("score_seconds") / secs, 1) if secs > 0 else None
        bucket.pop("seconds")
        return bucket

    daily = [_fin(daily_map[d]) for d in day_seq]
    hourly_out = [_fin(h) for h in hourly]
    today_hourly_out = [_fin(h) for h in today_hourly]

    today = today_key
    today_bucket = next((x for x in daily if x["date"] == today), None)
    if today_bucket is None:
        today_bucket = {"date": today, "label": _label(now), "sessions": 0,
                        "minutes": 0.0, "focus_minutes": 0.0, "avg_score": None}

    best_hour = None
    best_hour_score = None
    for h in hourly_out:
        if h["minutes"] >= 10.0 and h["avg_score"] is not None and \
                (best_hour_score is None or h["avg_score"] > best_hour_score):
            best_hour_score = h["avg_score"]
            best_hour = h["hour"]

    # 全量累计走 SQL 聚合：明细窗口(400 条)截断会让"累计"数字倒退
    try:
        lt = store.lifetime_totals()
        totals_block = {
            "sessions": lt["sessions"],
            "minutes": lt["minutes"],
            "focus_minutes": lt["focus_minutes"] if lt["focus_minutes"] is not None
            else round(total_focus / 60.0, 1),
            "avg_score": lt["avg_score"],
            "best_hour": best_hour,
            "best_hour_score": best_hour_score,
        }
    except Exception:
        totals_block = {
            "sessions": n_finished,
            "minutes": round(total_seconds / 60.0, 1),
            "focus_minutes": round(total_focus / 60.0, 1),
            "avg_score": round(total_score_seconds / total_seconds, 1) if total_seconds > 0 else None,
            "best_hour": best_hour,
            "best_hour_score": best_hour_score,
        }

    return {
        "today": today_bucket,
        "daily": daily,
        "hourly": hourly_out,
        "today_hourly": today_hourly_out,
        "totals": totals_block,
        "generated_at": now,
    }
