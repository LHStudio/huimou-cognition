"""时序分析：滚动统计、专注片段提取、趋势回归与总结报告计算。

输入为会话记录列表（2Hz 采样），每条记录含 score/state/各模态信号；
输出可供报告生成器直接渲染的结构化 summary（不依赖 numpy）。
"""
from config import STATE_LABELS

FOCUS_STATE_SCORE = 65.0      # 专注片段的最低平均分
FOCUS_MIN_DURATION_S = 10.0   # 专注片段最短时长
FOCUS_MERGE_GAP_S = 5.0       # 相邻片段间隔小于该值则合并


def moving_average(values, k):
    if k <= 1:
        return list(values)
    out = []
    acc = 0.0
    q = []
    for v in values:
        q.append(v)
        acc += v
        if len(q) > k:
            acc -= q.pop(0)
        out.append(acc / len(q))
    return out


def percentile(values, p):
    if not values:
        return 0.0
    s = sorted(values)
    idx = int(round((len(s) - 1) * p / 100.0))
    return s[max(0, min(len(s) - 1, idx))]


def linear_slope(xs, ys):
    """最小二乘斜率（y 单位 / x 单位）。"""
    n = len(xs)
    if n < 2:
        return 0.0
    mx = sum(xs) / n
    my = sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    den = sum((x - mx) ** 2 for x in xs)
    if den < 1e-9:
        return 0.0
    return num / den


def extract_focus_segments(records):
    """从记录中提取专注片段（score >= 阈值，允许小间隙合并）。"""
    segments = []
    cur = None
    for r in records:
        t, s = r["t"], r["score"]
        if s >= FOCUS_STATE_SCORE:
            if cur is None:
                cur = {"start": t, "end": t, "sum": s, "n": 1}
            else:
                if t - cur["end"] <= FOCUS_MERGE_GAP_S:
                    cur["end"] = t
                    cur["sum"] += s
                    cur["n"] += 1
                else:
                    segments.append(cur)
                    cur = {"start": t, "end": t, "sum": s, "n": 1}
        else:
            # 非专注记录不延伸片段 end；只有超过合并间隙才关闭。
            # 修正：旧版在非专注记录上持续延伸 end（2Hz 采样下间隙永远 ≤5s），
            # 导致片段永不关闭、longest_focus_s 覆盖整段分心时间。
            if cur is not None and t - cur["end"] > FOCUS_MERGE_GAP_S:
                segments.append(cur)
                cur = None
    if cur is not None:
        segments.append(cur)

    out = []
    for seg in segments:
        dur = seg["end"] - seg["start"]
        if dur >= FOCUS_MIN_DURATION_S:
            out.append({
                "start": round(seg["start"], 1),
                "end": round(seg["end"], 1),
                "duration": round(dur, 1),
                "avg_score": round(seg["sum"] / max(1, seg["n"]), 1),
            })
    return out


def zone_bucket(h, v, tol=15.0):
    """综合注视方向 -> 五方位（center/left/right/up/down），斜角取主导方向。"""
    h, v = float(h or 0.0), float(v or 0.0)
    if abs(h) <= tol and abs(v) <= tol:
        return "center"
    hz = "left" if h < -tol else ("right" if h > tol else "")
    vz = "up" if v > tol else ("down" if v < -tol else "")
    if hz and vz:
        return hz if abs(h) >= abs(v) else vz
    return hz or vz


def _per_minute(records):
    buckets = {}
    for r in records:
        m = int(r["t"] // 60)
        b = buckets.setdefault(m, {"n": 0, "sum": 0.0, "distracted": 0.0, "perclos": 0.0,
                                   "blink": 0.0, "fidget": 0.0, "bright": 0.0, "bright_n": 0})
        b["n"] += 1
        b["sum"] += r["score"]
        b["distracted"] += 1.0 if r["state"] == "distracted" else 0.0
        b["perclos"] += r.get("perclos", 0.0)
        b["blink"] += r.get("blink_rate", 0.0)
        b["fidget"] += r.get("fidget", 0.0)
        if r.get("brightness"):
            b["bright"] += r["brightness"]
            b["bright_n"] += 1
    out = []
    step = 0.5  # 2Hz 采样 -> 每条记录代表 0.5s
    for m in sorted(buckets):
        b = buckets[m]
        n = b["n"]
        out.append({
            "minute": m,
            "avg_score": round(b["sum"] / n, 1),
            "distracted_s": round(b["distracted"] * step, 1),
            "perclos": round(b["perclos"] / n, 3),
            "blink_rate": round(b["blink"] / n, 1),
            "fidget": round(b["fidget"] / n, 3),
            "brightness": round(b["bright"] / b["bright_n"], 1) if b["bright_n"] else None,
        })
    return out


def compute_summary(records, events, meta):
    """生成会话总结结构。records 需按时间升序，2Hz。"""
    step = 0.5
    if not records:
        return {
            "empty": True,
            "duration": 0.0,
            "records_count": 0,
            "events": events,
            "meta": meta,
            "state_time": {},
            "per_minute": [],
            "segments": [],
            "curve": [],
            "component_avgs": {},
            "recommendations": [],
            "goal": None,
            "pomodoro": {"used": False, "done": 0},
            "desktop": None,
            "fun_events": 0,
            "confusion_avg": 0.0, "confusion_max": 0.0,
            "boredom_avg": 0.0, "smile_avg": 0.0, "expression_time": {},
            "confused_events": 0, "input_rate_avg": 0.0,
            "risk_max": 0.0, "risk_avg": 0.0, "risk_events": 0,
        }

    scores = [r["score"] for r in records]
    duration = records[-1]["t"] - records[0]["t"]
    state_time = dict.fromkeys(STATE_LABELS, 0.0)
    for r in records:
        state_time[r["state"]] = state_time.get(r["state"], 0.0) + step

    gaze_avg = sum(r.get("combined_h", 0.0) for r in records) / len(records)
    on_screen = sum(1 for r in records if abs(r.get("combined_h", 99)) <= 20.0
                    and abs(r.get("combined_v", 99)) <= 22.0 and r["state"] != "away")
    present_n = sum(1 for r in records if r["state"] != "away")

    per_minute = _per_minute(records)
    segments = extract_focus_segments(records)

    minute_xs = [p["minute"] for p in per_minute]
    minute_ys = [p["avg_score"] for p in per_minute]
    slope = linear_slope(minute_xs, minute_ys) if len(minute_xs) >= 2 else 0.0

    comp_keys = ("gaze", "head", "stability", "alertness", "engagement",
                 "expression", "posture")
    component_avgs = {}
    for k in comp_keys:
        vals = [(r.get("components") or {}).get(k) for r in records]
        vals = [v for v in vals if v is not None]
        component_avgs[k] = round(sum(vals) / len(vals), 3) if vals else 0.0

    distracted_s = state_time.get("distracted", 0.0)
    fatigued_s = state_time.get("fatigued", 0.0)
    away_s = state_time.get("away", 0.0)
    focused_s = state_time.get("focused", 0.0)

    # 降采样曲线（<=400 点），保留状态用于色带
    stride = max(1, len(records) // 400)
    curve = [
        {"t": round(r["t"], 1), "score": r["score"], "state": r["state"]}
        for r in records[::stride]
    ]
    if curve and curve[-1]["t"] != round(records[-1]["t"], 1):
        r = records[-1]
        curve.append({"t": round(r["t"], 1), "score": r["score"], "state": r["state"]})

    scatter = []
    stride2 = max(1, len(records) // 350)
    for r in records[::stride2]:
        if r["state"] != "away":
            scatter.append({"yaw": round(r.get("yaw", 0.0), 1),
                            "pitch": round(r.get("pitch", 0.0), 1),
                            "score": r["score"]})

    blink_rates = [r.get("blink_rate", 0.0) for r in records]
    perclos_list = [r.get("perclos", 0.0) for r in records]
    fidget_list = [r.get("fidget", 0.0) for r in records]
    yawn_count = sum(1 for e in events if e.get("etype") == "yawn")
    too_close_count = sum(1 for e in events if e.get("etype") == "too_close")

    # ---- 表情 / 键鼠 / 分心预测 ----
    confusion_list = [r.get("confusion", 0.0) for r in records]
    boredom_list = [r.get("boredom", 0.0) for r in records]
    smile_list = [r.get("smile", 0.0) for r in records]
    input_list = [r.get("input_rate", 0.0) for r in records]
    risk_list = [r.get("risk", 0.0) for r in records]
    expression_time = {}
    for r in records:
        if r.get("state") == "away":
            continue
        k = r.get("expression") or "neutral"
        expression_time[k] = expression_time.get(k, 0.0) + step

    # ---- 环境光线 ----
    # 用 is not None 而非 truthy：brightness=0（全黑）是有效采样，truthy 会
    # 把它丢掉并误报「无亮度数据」，低光统计随之失真。
    brightness_list = [r.get("brightness", 0.0) for r in records if r.get("brightness") is not None]
    low_light_n = sum(1 for b in brightness_list if b < 55.0)

    # ---- 学习阶段（番茄钟）----
    study_s = sum(step for r in records if r.get("phase", "focus") == "focus")
    break_s = sum(step for r in records if r.get("phase", "focus") == "break")
    focused_in_study_s = sum(step for r in records
                             if r.get("phase", "focus") == "focus" and r["state"] == "focused")
    break_count = sum(1 for e in events if e.get("etype") == "pomodoro_break")

    # ---- 视线方位分布 ----
    gaze_zones = dict.fromkeys(("center", "left", "right", "up", "down"), 0)
    distracted_zones = dict.fromkeys(("center", "left", "right", "up", "down"), 0)
    for r in records:
        if r["state"] == "away":
            continue
        z = zone_bucket(r.get("combined_h", 0.0), r.get("combined_v", 0.0))
        gaze_zones[z] += 1
        if r["state"] == "distracted":
            distracted_zones[z] += 1

    # ---- 学习目标评估 ----
    goal = None
    goal_meta = (meta or {}).get("goal")
    if goal_meta:
        target = max(1e-6, float(goal_meta.get("target_s", 0.0)))
        score_ok = None
        ts_target = float(goal_meta.get("target_score") or 0.0)
        if ts_target > 0:
            score_ok = round(sum(scores) / len(scores), 1) >= ts_target
        goal = {
            "target_s": round(target, 1),
            "target_score": ts_target or None,
            "achieved_s": round(study_s, 1),
            "ratio": round(min(1.0, study_s / target), 3),
            "reached": study_s >= target,
            "score_target_ok": score_ok,
        }

    # ---- 番茄钟统计 ----
    pom_meta = (meta or {}).get("pomodoro") or {}
    pomodoro = {
        "used": bool(pom_meta.get("used")) or break_count > 0,
        "done": max(break_count, int(pom_meta.get("done") or 0)),
        "focus_min": pom_meta.get("focus_min"),
        "break_min": pom_meta.get("break_min"),
    }

    return {
        "empty": False,
        "duration": round(duration, 1),
        "records_count": len(records),
        "meta": meta,
        "avg_score": round(sum(scores) / len(scores), 1),
        "min_score": round(min(scores), 1),
        "max_score": round(max(scores), 1),
        "p50_score": round(percentile(scores, 50), 1),
        "p90_score": round(percentile(scores, 90), 1),
        "score_std": round((sum((s - sum(scores) / len(scores)) ** 2 for s in scores) / len(scores)) ** 0.5, 1),
        "state_time": {k: round(v, 1) for k, v in state_time.items()},
        # 分母保底 1s（一个采样步长）：单记录会话 duration=0 时比率不至于爆成天文数字
        "focus_ratio": round(focused_s / max(1.0, duration), 3),
        "on_screen_ratio": round(on_screen / max(1e-6, present_n), 3) if present_n else 0.0,
        "distracted_ratio": round(distracted_s / max(1.0, duration), 3),
        "fatigued_ratio": round(fatigued_s / max(1.0, duration), 3),
        "away_ratio": round(away_s / max(1.0, duration), 3),
        "gaze_avg_h": round(gaze_avg, 2),
        "longest_focus_s": round(max([s["duration"] for s in segments], default=0.0), 1),
        "segments": segments,
        "segment_count": len(segments),
        "distracted_events": sum(1 for e in events if e.get("etype") == "distracted_enter"),
        "fatigue_events": sum(1 for e in events if e.get("etype") == "fatigued_enter"),
        "away_events": sum(1 for e in events if e.get("etype") == "away_enter"),
        "yawn_count": yawn_count,
        "too_close_count": too_close_count,
        "blink_rate_avg": round(sum(blink_rates) / len(blink_rates), 1) if blink_rates else 0.0,
        "blink_rate_min": round(min(blink_rates), 1) if blink_rates else 0.0,
        "blink_rate_max": round(max(blink_rates), 1) if blink_rates else 0.0,
        "perclos_avg": round(sum(perclos_list) / len(perclos_list), 3) if perclos_list else 0.0,
        "perclos_max": round(max(perclos_list), 3) if perclos_list else 0.0,
        "fidget_avg": round(sum(fidget_list) / len(fidget_list), 3) if fidget_list else 0.0,
        "trend_slope": round(slope, 2),           # 每分钟平均分变化
        "component_avgs": component_avgs,
        "per_minute": per_minute,
        "curve": curve,
        "scatter": scatter,
        "events": events,
        # ---- 扩展统计 ----
        "brightness_avg": round(sum(brightness_list) / len(brightness_list), 1) if brightness_list else 0.0,
        "brightness_min": round(min(brightness_list), 1) if brightness_list else 0.0,
        "low_light_ratio": round(low_light_n / max(1, len(brightness_list)), 3) if brightness_list else 0.0,
        "study_time": round(study_s, 1),
        "break_time": round(break_s, 1),
        "focus_ratio_in_study": round(focused_in_study_s / max(1e-6, study_s), 3) if study_s > 0 else None,
        "gaze_zones": gaze_zones,
        "distracted_zones": distracted_zones,
        "extra_face_events": sum(1 for e in events if e.get("etype") == "extra_face"),
        "low_light_events": sum(1 for e in events if e.get("etype") == "low_light"),
        "goal_reached": sum(1 for e in events if e.get("etype") == "goal_reached") > 0,
        "goal": goal,
        "pomodoro": pomodoro,
        # ---- 表情 / 键鼠活跃度 / 分心预测 ----
        "confusion_avg": round(sum(confusion_list) / len(confusion_list), 3) if confusion_list else 0.0,
        "confusion_max": round(max(confusion_list), 3) if confusion_list else 0.0,
        "boredom_avg": round(sum(boredom_list) / len(boredom_list), 3) if boredom_list else 0.0,
        "smile_avg": round(sum(smile_list) / len(smile_list), 3) if smile_list else 0.0,
        "expression_time": {k: round(v, 1) for k, v in expression_time.items()},
        "confused_events": sum(1 for e in events if e.get("etype") == "confused"),
        "input_rate_avg": round(sum(input_list) / len(input_list), 1) if input_list else 0.0,
        "risk_max": round(max(risk_list), 3) if risk_list else 0.0,
        "risk_avg": round(sum(risk_list) / len(risk_list), 3) if risk_list else 0.0,
        "risk_events": sum(1 for e in events if e.get("etype") == "distraction_risk"),
        # ---- 桌面活动（学习/娱乐应用）----
        "desktop": (meta or {}).get("desktop"),
        "fun_events": sum(1 for e in events if e.get("etype") == "entertainment"),
    }
