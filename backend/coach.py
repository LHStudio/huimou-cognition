"""AI 学习教练（智能体版）：大模型通过工具调用主动取数/执行动作，回答学习问题。

接入方式（环境变量或项目根目录 .env，可选）：
    HM_LLM_BASE_URL  OpenAI 兼容端点，如 https://api.deepseek.com/v1、http://localhost:11434/v1
    HM_LLM_API_KEY   访问密钥（Ollama 等无需鉴权的端点可留空）
    HM_LLM_MODEL     模型名，如 deepseek-chat / gpt-4o-mini / qwen2.5:7b
    HM_LLM_TIMEOUT   请求超时秒数（默认 30）
    HM_LLM_AGENT     1=智能体模式（工具调用，默认）；0=纯问答模式（单轮全量上下文）
    HM_LLM_AGENT_ROUNDS  工具调用最大轮次（默认 4）

未配置 BASE_URL/MODEL 时自动回退本地规则引擎：基于报告同一套统计
（分心热点分钟 / 视线方位 / 疲劳指标 / 桌面活动 / 目标 / 周对比）作答，
离线可用、答辩现场零外部依赖。LLM 调用失败同样自动回退。

隐私边界：发送给云端的只有聚合数值与统计 JSON，不含任何画面/原始帧。
"""
import contextlib
import json
import threading
import time

import httpx

import config as app_config
from backend import achievements as achievements_mod
from backend import analytics as analytics_mod
from backend.report import svg_charts as svg
from backend.report.generator import build_recommendations

MAX_QUESTION = 300
MAX_ANSWER = 2000

SAMPLE_QUESTIONS = ("我为什么这段时间分心？", "和上周比怎么样？", "如何改进？", "疲劳情况如何？")
AGENT_SAMPLE_QUESTIONS = SAMPLE_QUESTIONS + ("帮我看看现在的实时状态", "给我开一个 25 分钟番茄钟")

_NO_DATA = ("还没有可分析的已结束会话。先完成一次 10 分钟以上的学习，再问我——"
            "比如「我为什么这段时间分心」「和上周比怎么样」，我会基于真实统计数据回答。")


def engine(cfg):
    if str(getattr(cfg, "llm_base_url", "") or "").strip() and \
            str(getattr(cfg, "llm_model", "") or "").strip():
        return "llm"
    return "offline"


def agent_enabled(cfg):
    return engine(cfg) == "llm" and bool(getattr(cfg, "llm_agent_enabled", True))


def status(cfg):
    eng = engine(cfg)
    agent = agent_enabled(cfg)
    return {
        "engine": eng,
        "configured": eng == "llm",
        "agent": agent,
        # 注册的工具全集（智能体模式可用；离线模式下仅展示工具清单）
        "tools": [t["function"]["name"] for t in _AGENT_TOOLS],
        "model": (getattr(cfg, "llm_model", "") or "") if eng == "llm" else "",
        "samples": list(AGENT_SAMPLE_QUESTIONS if agent else SAMPLE_QUESTIONS),
    }


def _f(v, d=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return d


def _short(text, limit):
    text = str(text or "").strip()
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _summary(bundle):
    s = (bundle.get("session") or {}).get("summary") or {}
    return {} if s.get("empty") else s


# ----------------------------------------------------------------------
# 上下文：当前会话 + 历史会话 + 近 14 天画像
# ----------------------------------------------------------------------
def build_bundle(store, sid=None):
    sessions = store.list_sessions_with_summary(200)
    finished = [s for s in sessions if s.get("duration") and s.get("avg_score") is not None
                and s.get("started_at")]
    sid = (sid or "").strip()
    cur = next((s for s in finished if s.get("id") == sid), None) if sid else None
    if (cur is None or not cur.get("summary")) and finished:
        cur = finished[0]
    prev = None
    if cur and cur.get("id"):
        p = store.previous_session(cur["id"])
        if p:
            prev = {"started_at": p.get("started_at"), "duration": p.get("duration"),
                    "avg_score": p.get("avg_score")}
    return {
        "session": cur,
        "prev": prev,
        "history": finished[:40],
        "analytics": analytics_mod.overview(store, days=14),
        "now": time.time(),
    }


def _trim_summary(summary):
    """LLM 上下文裁剪：只保留对回答有用的统计，控制 prompt 体积。"""
    if not summary or summary.get("empty"):
        return {"empty": True}
    out = {}
    for k in ("duration", "avg_score", "p50_score", "max_score", "focus_ratio",
              "trend_slope", "perclos_avg", "blink_rate_avg", "yawn_count",
              "distracted_events", "risk_events", "risk_max", "longest_focus_s",
              "extra_face_events", "confused_events", "on_screen_ratio",
              "low_light_ratio", "brightness_avg", "input_rate_avg",
              "study_time", "break_time", "segment_count"):
        v = summary.get(k)
        if v is not None:
            out[k] = round(v, 2) if isinstance(v, (int, float)) else v
    for k in ("state_time", "distracted_zones", "expression_time"):
        if summary.get(k):
            out[k] = summary[k]
    desk = summary.get("desktop") or {}
    if desk:
        out["desktop"] = {
            "category_time": desk.get("category_time"),
            "fun_time": desk.get("fun_time"),
            "top_apps": (desk.get("top_apps") or [])[:5],
        }
    if summary.get("goal"):
        g = summary["goal"]
        out["goal"] = {"target_s": g.get("target_s"), "reached": g.get("reached"),
                       "ratio": g.get("ratio")}
    pom = summary.get("pomodoro") or {}
    if pom.get("used"):
        out["pomodoro"] = {"done": pom.get("done"), "focus_min": pom.get("focus_min"),
                           "break_min": pom.get("break_min")}
    pm = [p for p in (summary.get("per_minute") or []) if p.get("avg_score") is not None]
    if pm:
        lows = sorted(pm, key=lambda p: _f(p.get("avg_score"), 999))[:4]
        hot = sorted(pm, key=lambda p: -_f(p.get("distracted_s")))[:4]
        out["lowest_minutes"] = [{"minute": p.get("minute"), "avg_score": p.get("avg_score")}
                                 for p in lows]
        out["most_distracted_minutes"] = [
            {"minute": p.get("minute"), "distracted_s": p.get("distracted_s")} for p in hot]
    ev = summary.get("events") or []
    if ev:
        out["events"] = [{"t_s": e.get("t"), "type": e.get("etype"),
                          "level": e.get("level"), "msg": _short(e.get("msg"), 40)}
                         for e in ev[:60]]
    return out


def _llm_context(bundle):
    cur = bundle.get("session") or {}
    an = bundle.get("analytics") or {}
    hist = []
    for x in (bundle.get("history") or [])[:20]:
        sm = x.get("summary") or {}
        hist.append({
            "date": time.strftime("%m-%d %H:%M", time.localtime(_f(x.get("started_at")))),
            "minutes": round(_f(x.get("duration")) / 60.0, 1),
            "avg_score": x.get("avg_score"),
            "focus_ratio": round(_f(sm.get("focus_ratio")), 2),
        })
    prev = bundle.get("prev") or None
    return {
        "current_session": _trim_summary(cur.get("summary")),
        "current_session_id": cur.get("id"),
        "previous_session": ({"avg_score": prev.get("avg_score"),
                              "minutes": round(_f(prev.get("duration")) / 60.0, 1)}
                             if prev else None),
        "recent_sessions": hist,
        "last_14_days": {"totals": an.get("totals"), "today": an.get("today"),
                         "daily": an.get("daily")},
    }


# ----------------------------------------------------------------------
# 云端 LLM（OpenAI 兼容）
# ----------------------------------------------------------------------
_LLM_SYSTEM = (
    "你是「慧眸认知」学习状态系统的 AI 学习教练，面向学生本人。"
    "只能依据用户提供的统计数据回答，禁止编造数据；引用具体数字（分数/分钟/次数）；"
    "语气友好、直接；简体中文；分点作答，总长 120-220 字；"
    "若数据不足以回答，如实说明并给出下一步建议。"
)


def _llm_url(cfg):
    return str(cfg.llm_base_url).rstrip("/") + "/chat/completions"


def _llm_headers(cfg, *, sse=False):
    headers = {"Content-Type": "application/json"}
    if sse:
        headers["Accept"] = "text/event-stream"
    key = str(getattr(cfg, "llm_api_key", "") or "")
    if key:
        headers["Authorization"] = "Bearer " + key
    return headers


def _chat_json(cfg, payload):
    """POST /chat/completions 拿 JSON dict（httpx）。

    连接失败/HTTP 5xx 自动重试一次；4xx/请求体异常直接抛出，
    由调用方 `_brief_error` 转成可读提示。
    """
    timeout = _f(getattr(cfg, "llm_timeout_s", 30), 30.0)
    resp = None
    for attempt in range(2):
        try:
            resp = httpx.post(_llm_url(cfg), json=payload,
                              headers=_llm_headers(cfg), timeout=timeout)
            if resp.status_code < 500 or attempt == 1:
                break
        except httpx.HTTPError:
            if attempt == 1:
                raise
    resp.raise_for_status()
    return resp.json()


def _call_llm(cfg, question, bundle):
    payload = {
        "model": cfg.llm_model,
        "messages": [
            {"role": "system", "content": _LLM_SYSTEM},
            {"role": "user", "content": "【统计 JSON】%s\n\n【用户问题】%s" % (
                json.dumps(_llm_context(bundle), ensure_ascii=False), question)},
        ],
        "temperature": 0.4,
        "max_tokens": 700,
    }
    data = _chat_json(cfg, payload)
    text = ((((data.get("choices") or [{}])[0].get("message") or {})
             .get("content")) or "").strip()
    return text[:MAX_ANSWER]


def _brief_error(exc):
    name = type(exc).__name__
    msg = str(exc).strip().replace("\n", " ")
    return _short("%s: %s" % (name, msg) if msg else name, 60)


# ----------------------------------------------------------------------
# 离线规则引擎：与报告同一套统计口径，按问题意图路由
# ----------------------------------------------------------------------
def _offline(question, bundle):
    """离线规则引擎。损坏 summary（如 distracted_zones/state_time 值为 None）会让
    具体规则抛异常——这里兜底返回安全文案，保证 answer() 的 :966 直调路径与
    answer_stream() 的离线兜底流永不 500/断流。"""
    try:
        return _offline_route(question, bundle)
    except Exception as exc:
        return _NO_DATA + "\n\n（本地规则引擎计算异常：%s）" % _brief_error(exc)


def _offline_route(question, bundle):
    q = question or ""
    if any(k in q for k in ("上周", "上星期", "上一周", "对比", "比较", "比上次", "进步", "趋势")):
        return _compare(bundle)
    if any(k in q for k in ("疲劳", "困", "累", "哈欠", "睡眠", "休息")):
        return _fatigue(bundle)
    if any(k in q for k in ("建议", "改进", "提高", "提升", "怎么办", "怎么", "如何")):
        return _suggest(bundle)
    if any(k in q for k in ("分心", "走神", "不专注", "为什么", "注意力")):
        return _why_distracted(bundle)
    return _overview(bundle)


def _top_advice(s, limit=2):
    recs = build_recommendations(s)
    pri = [m for t, m in recs if t in ("warn", "alert")] or [m for t, m in recs]
    return [_short(m, 90) for m in pri[:limit]]


def _why_distracted(bundle):
    s = _summary(bundle)
    if not s:
        return _NO_DATA
    st = s.get("state_time") or {}
    pm = [p for p in (s.get("per_minute") or []) if p.get("avg_score") is not None]
    worst = min(pm, key=lambda p: _f(p.get("avg_score"), 999)) if pm else None
    lines = ["本次会话平均注意力 %.1f 分，分心状态累计 %s，共记录 %d 次分心事件。"
             % (_f(s.get("avg_score")), svg.fmt_dur(_f(st.get("distracted"))),
                int(_f(s.get("distracted_events"))))]
    if worst:
        lines.append("注意力最低谷出现在第 %d 分钟（均分 %.1f）。"
                     % (int(_f(worst.get("minute"))) + 1, _f(worst.get("avg_score"))))

    causes = []
    extra_faces = int(_f(s.get("extra_face_events")))
    if extra_faces > 0:
        causes.append("画面中出现过他人干扰 %d 次" % extra_faces)
    desk = s.get("desktop") or {}
    fun_s = _f(desk.get("fun_time"))
    if fun_s >= 60:
        apps = desk.get("top_apps") or []
        app_txt = ("（%s 等）" % _short(apps[0].get("app"), 12)) if apps else ""
        causes.append("有约 %.0f 分钟停留在娱乐类应用%s" % (fun_s / 60.0, app_txt))
    if _f(s.get("low_light_ratio")) >= 0.25:
        causes.append("约 %.0f%% 的时间环境光线偏暗" % (_f(s.get("low_light_ratio")) * 100))
    if _f(s.get("perclos_avg")) >= 0.2 or int(_f(s.get("yawn_count"))) >= 4:
        causes.append("疲劳信号明显（闭眼占比 %.0f%%、哈欠 %d 次）"
                      % (_f(s.get("perclos_avg")) * 100, int(_f(s.get("yawn_count")))))
    zones = s.get("distracted_zones") or {}
    total_z = sum(zones.values())
    if total_z >= 20:
        worst_z, n_z = max(zones.items(), key=lambda kv: kv[1])
        direction = {"left": "左侧", "right": "右侧", "up": "上方", "down": "下方"}.get(worst_z)
        if direction and n_z / total_z >= 0.4:
            causes.append("分心时视线主要偏向%s（占分心时段 %.0f%%），该方向可能有手机/他人等干扰源"
                          % (direction, n_z / total_z * 100))
    if _f(s.get("trend_slope")) <= -3:
        causes.append("注意力随时间整体下滑（约 %.1f 分/分钟）" % _f(s.get("trend_slope")))
    risk_n = int(_f(s.get("risk_events")))
    if risk_n >= 1:
        causes.append("提前 15 秒的分心预警触发过 %d 次" % risk_n)

    if causes:
        lines.append("主要原因线索：")
        for i, c in enumerate(causes[:4], 1):
            lines.append("%d) %s" % (i, c))

    if worst:
        wm = _f(worst.get("minute"))
        env_types = ("extra_face", "low_light", "entertainment", "yawn", "too_close",
                     "distraction_risk", "sedentary", "fidget", "tilt")
        near = []
        for e in (s.get("events") or []):
            if e.get("etype") not in env_types:
                continue
            if abs(_f(e.get("t")) / 60.0 - wm) <= 1.5 and e.get("msg") not in near:
                near.append(e.get("msg"))
        if near:
            lines.append("低谷时段记录到：" + "；".join(_short(m, 40) for m in near[:2]))

    advice = _top_advice(s)
    if advice:
        lines.append("建议：")
        for i, m in enumerate(advice, 1):
            lines.append("%d) %s" % (i, m))
    return "\n".join(lines)


def _compare(bundle):
    now = bundle.get("now") or time.time()
    hist = [x for x in (bundle.get("history") or []) if x.get("started_at")]
    w1 = [x for x in hist if x["started_at"] >= now - 7 * 86400]
    w0 = [x for x in hist if now - 14 * 86400 <= x["started_at"] < now - 7 * 86400]

    def agg(rows):
        if not rows:
            return None
        dur = sum(_f(x.get("duration")) for x in rows)
        if dur > 0:
            avg = sum(_f(x.get("avg_score")) * _f(x.get("duration")) for x in rows) / dur
        else:
            avg = sum(_f(x.get("avg_score")) for x in rows) / len(rows)
        focus = sum(_f(((x.get("summary") or {}).get("state_time") or {}).get("focused"))
                    for x in rows)
        return {"n": len(rows), "minutes": round(dur / 60.0, 1), "avg": round(avg, 1),
                "focus_minutes": round(focus / 60.0, 1)}

    a1, a0 = agg(w1), agg(w0)
    lines = []
    if a1:
        lines.append("近 7 天：%d 次会话、共约 %.0f 分钟，平均注意力 %.1f 分（专注合计约 %.0f 分钟）。"
                     % (a1["n"], a1["minutes"], a1["avg"], a1["focus_minutes"]))
    else:
        lines.append("近 7 天还没有已结束的学习会话。")
    if a0 and a1:
        d = a1["avg"] - a0["avg"]
        lines.append("此前 7 天：%d 次会话、平均 %.1f 分 —— 与之前相比平均注意力%s %.1f 分。"
                     % (a0["n"], a0["avg"], "提升" if d >= 0 else "下降", abs(d)))
        fm = a1["focus_minutes"] - a0["focus_minutes"]
        if abs(fm) >= 10:
            lines.append("专注总时长%s约 %.0f 分钟。" % ("增加" if fm >= 0 else "减少", abs(fm)))
    elif a1:
        lines.append("更早 7 天暂无记录，先积累几次会话（建议每次 ≥25 分钟），周对比才有意义。")
    prev = bundle.get("prev") or {}
    cur = _summary(bundle)
    if cur and prev.get("avg_score") is not None:
        d = _f(cur.get("avg_score")) - _f(prev.get("avg_score"))
        if abs(d) < 0.05:
            lines.append("与上一次会话（%.1f 分）基本持平。" % _f(prev.get("avg_score")))
        else:
            lines.append("与上一次会话（%.1f 分）相比%s了 %.1f 分。"
                         % (_f(prev.get("avg_score")), "进步" if d >= 0 else "回落", abs(d)))
    if a1 and a1["avg"] < 65:
        lines.append("建议：把高难度任务放到你状态最好的时段（学习画像页有逐时统计），单次学习控制在 25-40 分钟。")
    elif a1:
        lines.append("建议：保持当前节奏，优先守住每天固定的专注时段，让周对比曲线继续向上。")
    return "\n".join(lines)


def _fatigue(bundle):
    s = _summary(bundle)
    if not s:
        return _NO_DATA
    perclos = _f(s.get("perclos_avg"))
    yawns = int(_f(s.get("yawn_count")))
    lines = ["疲劳相关指标：平均闭眼占比（PERCLOS）%.0f%%（健康参考 <10%%），哈欠 %d 次，"
             "眨眼 %.0f 次/分（正常 12-20）。"
             % (perclos * 100, yawns, _f(s.get("blink_rate_avg")))]
    if perclos >= 0.2 or yawns >= 4:
        lines.append("结论：存在明显疲劳迹象，注意力下降更可能是「生理性疲劳」而非不够自律。")
        lines.append("建议：\n1) 今晚保证 7 小时以上睡眠；\n2) 按 25/5 番茄节奏学习，休息时离开座位远眺；\n"
                     "3) 遵循 20-20-20 护眼法则。")
    elif perclos >= 0.12:
        lines.append("结论：出现早期疲劳苗头，建议及时安排 5-10 分钟短休息，避免硬撑到效率崩掉。")
    else:
        lines.append("结论：疲劳水平总体可控，继续保持规律作息和番茄节奏。")
    return "\n".join(lines)


def _suggest(bundle):
    s = _summary(bundle)
    if not s:
        return _NO_DATA
    advice = _top_advice(s, limit=3)
    if not advice:
        return _overview(bundle)
    lines = ["基于本次会话数据，优先改进建议如下："]
    for i, m in enumerate(advice, 1):
        lines.append("%d) %s" % (i, m))
    lines.append("完成比完美重要：先落实第 1 条，下次会话后回来对比进步曲线。")
    return "\n".join(lines)


def _overview(bundle):
    s = _summary(bundle)
    if not s:
        return _NO_DATA
    pm = [p for p in (s.get("per_minute") or []) if p.get("avg_score") is not None]
    lines = ["本次会话约 %s，平均注意力 %.1f 分，专注占比 %.0f%%，最长连续专注 %s。"
             % (svg.fmt_dur(_f(s.get("duration"))), _f(s.get("avg_score")),
                _f(s.get("focus_ratio")) * 100, svg.fmt_dur(_f(s.get("longest_focus_s"))))]
    if pm:
        best = max(pm, key=lambda p: _f(p.get("avg_score")))
        worst = min(pm, key=lambda p: _f(p.get("avg_score")))
        lines.append("状态最好在第 %d 分钟（%.1f 分），最差在第 %d 分钟（%.1f 分）。"
                     % (int(_f(best.get("minute"))) + 1, _f(best.get("avg_score")),
                        int(_f(worst.get("minute"))) + 1, _f(worst.get("avg_score"))))
    slope = _f(s.get("trend_slope"))
    lines.append("整体趋势%s（约 %+.1f 分/分钟）。"
                 % ("向上" if slope > 3 else "向下" if slope < -3 else "平稳", slope))
    advice = _top_advice(s, limit=1)
    if advice:
        lines.append("最值得关注：%s" % _short(advice[0], 100))
    return "\n".join(lines)


# ----------------------------------------------------------------------
# 智能体（Agent）模式：工具定义 + 本地执行器 + 多轮对话记忆
# ----------------------------------------------------------------------
_AGENT_SYSTEM = (
    "你是「慧眸认知」学习状态感知系统内置的 AI 学习教练智能体，服务对象是学生本人。"
    "你可以调用工具主动查询真实学习数据（实时状态/今日概览/周对比/历史会话/成就/预测模型），"
    "也可以在用户明确要求时执行动作（启动番茄钟）。规则："
    "① 回答只依据工具返回的真实数据与给定摘要，禁止编造数字；引用具体数值（分数/分钟/次数）；"
    "② 需要自己查的数据先调工具，不要反问用户能查到的东西；"
    "③ 执行动作后须向用户确认结果（成功与否与关键参数）；"
    "④ 简体中文、语气友好直接、分点作答，总长 120-260 字；"
    "⑤ 数据不足以回答时如实说明，并给出下一步建议。"
)

_AGENT_TOOLS = [
    {"type": "function", "function": {
        "name": "get_current_status",
        "description": "获取当前实时状态：是否在学习、当前注意力分数与状态（专注/一般/分心/疲劳/离开）、"
                       "未来 15 秒分心风险、番茄钟进度、本次已学习时长",
        "parameters": {"type": "object", "properties": {}, "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "get_today_overview",
        "description": "获取今日学习概览：会话次数、总学习时长、专注时长、平均注意力",
        "parameters": {"type": "object", "properties": {}, "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "get_weekly_comparison",
        "description": "获取近 7 天与前 7 天的对比：学习天数、总时长、加权均分、专注时长",
        "parameters": {"type": "object", "properties": {}, "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "get_recent_sessions",
        "description": "列出最近的学习会话（开始时间/时长/均分/专注占比）",
        "parameters": {"type": "object", "properties": {
            "limit": {"type": "integer", "description": "返回条数，1-10，默认 5"}},
            "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "get_session_detail",
        "description": "获取某次会话的详细统计：状态分布/最低谷分钟/疲劳指标/桌面应用/事件/目标达成；"
                       "session_id 省略时取最近一次已结束会话",
        "parameters": {"type": "object", "properties": {
            "session_id": {"type": "string", "description": "会话 ID，可省略"}},
            "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "get_achievements",
        "description": "获取成就徽章、连续学习天数、本周目标进度",
        "parameters": {"type": "object", "properties": {}, "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "get_forecast_model_card",
        "description": "获取分心预测模型卡片：模型架构（逻辑回归/时序卷积）、训练样本量、"
                       "准确率、近 7 天回测命中率、双模型对比",
        "parameters": {"type": "object", "properties": {}, "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "start_pomodoro",
        "description": "为用户启动一个番茄钟（专注/休息循环）。仅在用户明确要求时调用；"
                       "需要当前有进行中的学习会话，否则返回失败原因",
        "parameters": {"type": "object", "properties": {
            "focus_min": {"type": "number", "description": "专注分钟数，5-120，默认 25"},
            "break_min": {"type": "number", "description": "休息分钟数，1-30，默认 5"}},
            "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "search_notes",
        "description": "检索用户本地课程资料/错题本（data/notes 目录下的 .md/.txt）。"
                       "当用户提问涉及具体知识点、题目、课程内容（如\"顶点式怎么配方\"\"这道题为什么错\"）"
                       "时调用，把资料里的相关段落作为讲题依据",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string", "description": "检索关键词或问题，如：二次函数 顶点 判别式"}},
            "required": ["query"], "additionalProperties": False}}},
]

# 服务端多轮对话记忆（内存态，重启即清空；key = 会话 id 或 "global"）
_HISTORY: dict[str, list] = {}
_HISTORY_LOCK = threading.Lock()


def _history_get(key, limit):
    with _HISTORY_LOCK:
        return list(_HISTORY.get(key) or [])[-limit:]


def _history_append(key, role, content, limit):
    with _HISTORY_LOCK:
        h = _HISTORY.setdefault(key, [])
        h.append({"role": role, "content": str(content or "")[:MAX_ANSWER]})
        del h[:-max(2, limit)]


def reset_history(key=None):
    """清空对话记忆；key 为空时全部清空。"""
    with _HISTORY_LOCK:
        if key:
            _HISTORY.pop(key, None)
        else:
            _HISTORY.clear()


def _clamp_num(v, lo, hi, default):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return default
    return min(hi, max(lo, v))


def _mini_digest(bundle):
    """随用户问题附带的单行数据摘要：简单问题可零工具直接作答，节省轮次。"""
    s = _summary(bundle)
    an = (bundle.get("analytics") or {}).get("today") or {}
    d = {}
    if s:
        d["最近会话"] = {"均分": _f(s.get("avg_score")), "分钟": round(_f(s.get("duration")) / 60.0, 1),
                        "专注占比": round(_f(s.get("focus_ratio")), 2)}
    if an:
        d["今日"] = an
    return json.dumps(d, ensure_ascii=False) if d else "{}"


# ---------------------------------------------------------- 工具实现
def _tool_current_status(ctx):
    live = (ctx.get("services") or {}).get("live")
    if not callable(live):
        return {"error": "实时状态服务不可用"}
    snap = live() or {}
    out = {
        "session_active": bool(snap.get("session_active")),
        "score": snap.get("score"), "state": snap.get("state"),
        "state_label": snap.get("state_label"),
        "study_time_s": snap.get("study_time"),
        "forecast": snap.get("forecast"),
        "pomodoro": (snap.get("pomodoro") or None),
        "records": snap.get("records"),
    }
    pom = out.get("pomodoro") or {}
    if pom:
        out["pomodoro"] = {k: pom.get(k) for k in
                           ("active", "phase", "phase_label", "remaining", "cycle",
                            "focus_min", "break_min")}
    return out


def _tool_today(ctx):
    an = analytics_mod.overview(ctx["store"], days=1)
    return {"today": an.get("today"), "totals": an.get("totals")}


def _agg_sessions(rows):
    if not rows:
        return None
    dur = sum(_f(x.get("duration")) for x in rows)
    avg = (sum(_f(x.get("avg_score")) * _f(x.get("duration")) for x in rows) / dur) if dur > 0 \
        else sum(_f(x.get("avg_score")) for x in rows) / len(rows)
    focus = sum(_f(((x.get("summary") or {}).get("state_time") or {}).get("focused")) for x in rows)
    days = len({time.strftime("%m-%d", time.localtime(_f(x.get("started_at")))) for x in rows})
    return {"sessions": len(rows), "minutes": round(dur / 60.0, 1),
            "avg_score": round(avg, 1), "focus_minutes": round(focus / 60.0, 1),
            "active_days": days}


def _tool_weekly(ctx):
    now = time.time()
    hist = [s for s in ctx["store"].list_sessions_with_summary(200)
            if s.get("started_at") and s.get("duration") and s.get("avg_score") is not None]
    w1 = [s for s in hist if s["started_at"] >= now - 7 * 86400]
    w0 = [s for s in hist if now - 14 * 86400 <= s["started_at"] < now - 7 * 86400]
    return {"近7天": _agg_sessions(w1), "前7天": _agg_sessions(w0)}


def _tool_recent_sessions(ctx, args):
    limit = int(_clamp_num(args.get("limit"), 1, 10, 5))
    out = []
    for x in (ctx["store"].list_sessions_with_summary(limit * 2) or []):
        if not (x.get("duration") and x.get("avg_score") is not None and x.get("started_at")):
            continue
        sm = x.get("summary") or {}
        out.append({
            "id": x.get("id"),
            "date": time.strftime("%m-%d %H:%M", time.localtime(_f(x.get("started_at")))),
            "minutes": round(_f(x.get("duration")) / 60.0, 1),
            "avg_score": x.get("avg_score"),
            "focus_ratio": round(_f(sm.get("focus_ratio")), 2),
        })
        if len(out) >= limit:
            break
    return {"sessions": out}


def _tool_session_detail(ctx, args):
    sid = str(args.get("session_id") or "").strip() or ctx.get("sid") or ""
    bundle = build_bundle(ctx["store"], sid)
    s = _summary(bundle)
    if not s:
        return {"error": "暂无已结束会话数据"}
    return _trim_summary(s)


def _tool_achievements(ctx):
    return achievements_mod.overview(ctx["store"], ctx["cfg"])


def _tool_model_card(ctx):
    fn = (ctx.get("services") or {}).get("model_card")
    if not callable(fn):
        return {"error": "模型卡片服务不可用"}
    card = fn() or {}
    keep = ("source", "trained", "samples", "accuracy", "pos_rate", "active_arch",
            "comparison", "window_s", "horizon_s", "warn_threshold", "updated_at")
    out = {k: card.get(k) for k in keep if card.get(k) is not None}
    t = card.get("temporal")
    if t:
        out["temporal"] = {k: t.get(k) for k in
                           ("params", "samples", "val_acc", "epochs", "trained_at") if t.get(k) is not None}
    return out


def _tool_start_pomodoro(ctx, args):
    fn = (ctx.get("services") or {}).get("start_pomodoro")
    if not callable(fn):
        return {"error": "当前环境不支持执行动作"}
    focus = _clamp_num(args.get("focus_min"), 5, 120, 25)
    brk = _clamp_num(args.get("break_min"), 1, 30, 5)
    try:
        return fn(focus, brk) or {"ok": False, "error": "番茄钟服务无响应"}
    except Exception as exc:
        return {"ok": False, "error": _brief_error(exc)}


def _run_tool(name, args, ctx):
    if name == "get_current_status":
        return _tool_current_status(ctx)
    if name == "get_today_overview":
        return _tool_today(ctx)
    if name == "get_weekly_comparison":
        return _tool_weekly(ctx)
    if name == "get_recent_sessions":
        return _tool_recent_sessions(ctx, args)
    if name == "get_session_detail":
        return _tool_session_detail(ctx, args)
    if name == "get_achievements":
        return _tool_achievements(ctx)
    if name == "get_forecast_model_card":
        return _tool_model_card(ctx)
    if name == "start_pomodoro":
        return _tool_start_pomodoro(ctx, args)
    if name == "search_notes":
        return _tool_search_notes(ctx, args)
    return {"error": "未知工具: %s" % name}


def _tool_search_notes(ctx, args):
    """本地课程资料/错题本检索（轻量 RAG）：问题关键词 → 最相关段落。"""
    query = str((args or {}).get("query") or "").strip()
    if not query:
        return {"error": "query 不能为空"}
    try:
        from backend import notes as notes_mod
        hits = notes_mod.search(query)
        st = notes_mod.status()
        if not hits:
            return {"results": [], "note_dir": st["dir"],
                    "hint": "资料库中无命中；用户可在 %s 放入 .md/.txt 课程笔记或错题" % st["dir"]}
        return {"results": hits, "note_dir": st["dir"], "files": st["files"]}
    except Exception as exc:
        return {"error": _brief_error(exc)}


# ---------------------------------------------------------- Agent 主循环
def _http_chat(cfg, payload):
    return _chat_json(cfg, payload)


def _agent_chat(cfg, question, bundle, ctx, history):
    """工具调用循环：最多 cfg.llm_agent_rounds 轮；返回 (回答文本, 工具调用记录)。"""
    messages = ([{"role": "system", "content": _AGENT_SYSTEM}]
                + list(history or [])
                + [{"role": "user", "content": "【数据摘要】%s\n【用户问题】%s"
                                             % (_mini_digest(bundle), question)}])
    tools_used = []
    rounds = max(1, int(getattr(cfg, "llm_agent_rounds", 4) or 4))
    for _ in range(rounds):
        payload = {
            "model": cfg.llm_model,
            "messages": messages,
            "tools": _AGENT_TOOLS,
            "tool_choice": "auto",
            "temperature": 0.4,
            "max_tokens": 900,
        }
        data = _http_chat(cfg, payload)
        msg = (data.get("choices") or [{}])[0].get("message") or {}
        calls = msg.get("tool_calls") or []
        if not calls:
            return (msg.get("content") or "").strip()[:MAX_ANSWER], tools_used
        # 协议要求每个 tool_call 必须紧跟对应 tool 消息：只执行并回传前 4 个，
        # assistant 消息里的 tool_calls 也必须同步截断，否则下轮请求 400。
        calls = [dict(c, id=str((c.get("id") or "") or "call_%d" % i))
                 for i, c in enumerate(calls)][:4]
        messages.append({"role": "assistant", "content": msg.get("content") or "",
                         "tool_calls": calls})
        for call in calls:
            fn = (call.get("function") or {})
            name = str(fn.get("name") or "")
            try:
                args = json.loads(fn.get("arguments") or "{}")
                if not isinstance(args, dict):
                    args = {}
            except Exception:
                args = {}
            t0 = time.time()
            try:
                result = _run_tool(name, args, ctx)
                ok = not (isinstance(result, dict) and result.get("error"))
            except Exception as exc:
                result, ok = {"error": _brief_error(exc)}, False
            tools_used.append({"name": name, "args": args, "ok": ok,
                               "ms": int((time.time() - t0) * 1000)})
            messages.append({
                "role": "tool",
                "tool_call_id": str(call.get("id") or ""),
                "content": _short(json.dumps(result, ensure_ascii=False, default=str), 2400),
            })
    # 轮次耗尽：强制其基于已取到的数据总结（不再给工具）
    payload = {
        "model": cfg.llm_model,
        "messages": messages + [{"role": "user", "content": "请基于已经获取到的数据直接给出最终回答。"}],
        "temperature": 0.4,
        "max_tokens": 900,
    }
    data = _http_chat(cfg, payload)
    msg = (data.get("choices") or [{}])[0].get("message") or {}
    return (msg.get("content") or "").strip()[:MAX_ANSWER], tools_used


# ---------------------------------------------------------- 流式接口（v1.11）
def _http_chat_stream(cfg, payload):
    """流式版 _http_chat：OpenAI 兼容 SSE，逐行解析 `data: {json}` 与 `data: [DONE]`。

    payload 需已含 "stream": true。逐个 yield choices[0].delta 对象；
    content 增量与 tool_calls 分片（按 index 聚合 id/function.name/arguments）
    由调用方完成。
    """
    timeout = _f(getattr(cfg, "llm_timeout_s", 30), 30.0)
    with httpx.stream("POST", _llm_url(cfg), json=payload,
                      headers=_llm_headers(cfg, sse=True), timeout=timeout) as resp:
        resp.raise_for_status()
        for raw in resp.iter_lines():
            line = raw.strip()
            if not line.startswith("data:"):
                continue  # 空行 / 注释行 / 其他 SSE 字段
            data_str = line[len("data:"):].strip()
            if data_str == "[DONE]":
                break
            try:
                data = json.loads(data_str)
            except (ValueError, TypeError):
                continue
            choices = data.get("choices") or []
            delta = ((choices[0] if choices else {}) or {}).get("delta") or {}
            if delta:
                yield delta


def _stream_round(cfg, payload):
    """一轮流式调用：返回 (content 增量列表, 按 index 聚合排序的 tool_calls 列表)。"""
    content_parts, calls_map = [], {}
    for delta in _http_chat_stream(cfg, payload):
        piece = str(delta.get("content") or "")
        if piece:
            content_parts.append(piece)
        for tc in delta.get("tool_calls") or []:
            try:
                idx = int(tc.get("index") or 0)
            except (TypeError, ValueError):
                idx = 0
            slot = calls_map.setdefault(idx, {"id": "", "name": "", "arguments": ""})
            if tc.get("id"):
                slot["id"] = str(tc["id"])
            fn = tc.get("function") or {}
            if fn.get("name"):
                slot["name"] = str(fn["name"])
            slot["arguments"] += str(fn.get("arguments") or "")
    calls = [calls_map[i] for i in sorted(calls_map)]
    return content_parts, calls


def _agent_chat_stream(cfg, question, bundle, ctx, history):
    """流式版工具调用循环（generator）：事件语义与 _agent_chat 一致。

    逐个 yield 事件 dict：
        {"type": "phase", "phase": "thinking"}              进入推理
        {"type": "text",  "text": 增量}                      回答内容增量
        {"type": "tool",  "tool": {name, args, ok, ms, brief}}  工具执行结果
        {"type": "final", "answer", "source", "model", "tools"}  收尾
    多轮工具调用：每轮流式收集 content 与 tool_calls；有 tool_calls 执行并
    继续；无 tool_calls 时把流式 content 增量直接透传后收尾。
    """
    messages = ([{"role": "system", "content": _AGENT_SYSTEM}]
                + list(history or [])
                + [{"role": "user", "content": "【数据摘要】%s\n【用户问题】%s"
                                               % (_mini_digest(bundle), question)}])
    tools_used = []
    rounds = max(1, int(getattr(cfg, "llm_agent_rounds", 4) or 4))
    for _ in range(rounds):
        payload = {
            "model": cfg.llm_model,
            "messages": messages,
            "tools": _AGENT_TOOLS,
            "tool_choice": "auto",
            "stream": True,
            "temperature": 0.4,
            "max_tokens": 900,
        }
        parts, calls = _stream_round(cfg, payload)
        if not calls:
            text = "".join(parts).strip()[:MAX_ANSWER]
            yield {"type": "text", "text": text}
            yield _final_event(text, "llm", tools_used, cfg)
            return
        # 同非流式路径：tool_calls 截断到前 4 个，与 tool 消息保持协议一致。
        calls = [dict(c, id=c["id"] or "call_%d" % i) for i, c in enumerate(calls)][:4]
        messages.append({"role": "assistant", "content": "".join(parts),
                         "tool_calls": [{"id": c["id"], "type": "function",
                                         "function": {"name": c["name"],
                                                      "arguments": c["arguments"]}}
                                        for c in calls]})
        for call in calls:
            name = call["name"]
            try:
                args = json.loads(call["arguments"] or "{}")
                if not isinstance(args, dict):
                    args = {}
            except Exception:
                args = {}
            t0 = time.time()
            try:
                result = _run_tool(name, args, ctx)
                ok = not (isinstance(result, dict) and result.get("error"))
            except Exception as exc:
                result, ok = {"error": _brief_error(exc)}, False
            record = {"name": name, "args": args, "ok": ok,
                      "ms": int((time.time() - t0) * 1000),
                      "brief": _short(json.dumps(result, ensure_ascii=False,
                                                 default=str), 200)}
            tools_used.append(record)
            yield {"type": "tool", "tool": record}
            messages.append({"role": "tool",
                             "tool_call_id": str(call["id"]),
                             "content": _short(json.dumps(result, ensure_ascii=False,
                                                          default=str), 2400)})
    # 轮次耗尽：强制其基于已取到的数据总结（同样走流式，不再给工具）
    payload = {
        "model": cfg.llm_model,
        "messages": messages + [{"role": "user",
                                 "content": "请基于已经获取到的数据直接给出最终回答。"}],
        "stream": True,
        "temperature": 0.4,
        "max_tokens": 900,
    }
    parts, _disc = _stream_round(cfg, payload)
    text = "".join(parts).strip()[:MAX_ANSWER]
    yield {"type": "text", "text": text}
    yield _final_event(text, "llm", tools_used, cfg)


def _final_event(answer, source, tools, cfg=None):
    """final 收尾事件：回传完整回答、来源、模型名与工具记录列表。"""
    model = ""
    if cfg is not None and source == "llm":
        model = str(getattr(cfg, "llm_model", "") or "")
    return {"type": "final", "answer": str(answer or ""), "source": source,
            "model": model, "tools": list(tools or [])}


def _typewriter_chunks(text, size=16):
    """把完整文本切成约 size 字小块（离线打字机效果用）。"""
    text = str(text or "")
    return [text[i:i + size] for i in range(0, len(text), size)]


def _offline_stream(question, bundle):
    """离线规则引擎的流式版：整段语切成 ~16 字小块逐块推送（打字机效果）。"""
    text = _offline(question, bundle)
    yield {"type": "phase", "phase": "thinking"}
    for chunk in _typewriter_chunks(text):
        yield {"type": "text", "text": chunk}
        time.sleep(0.02)
    yield _final_event(text, "offline", [])


# ----------------------------------------------------------------------
def answer(store, cfg, sid, question, services=None):
    """入口：返回 {answer, source, model?, agent?, tools?}；LLM 失败自动回退离线规则引擎。

    services（可选，app 层注入）：
        live           callable() -> 实时快照 dict（get_current_status 工具）
        start_pomodoro callable(focus_min, break_min) -> dict（动作工具）
        model_card     callable() -> 预测模型卡片 dict
    """
    question = (question or "").strip()[:MAX_QUESTION]
    bundle = build_bundle(store, sid)
    if engine(cfg) == "llm":
        try:
            if agent_enabled(cfg):
                key = sid or "global"
                hist_limit = int(getattr(cfg, "coach_history_max", 12) or 12)
                ctx = {"store": store, "cfg": cfg, "sid": sid,
                       "services": services or {}}
                text, tools_used = _agent_chat(cfg, question, bundle, ctx,
                                               _history_get(key, hist_limit))
                if text:
                    _history_append(key, "user", question, hist_limit)
                    _history_append(key, "assistant", text, hist_limit)
                    return {"answer": text, "source": "llm", "agent": True,
                            "tools": tools_used,
                            "model": getattr(cfg, "llm_model", "")}
            else:
                text = _call_llm(cfg, question, bundle)
                if text:
                    return {"answer": text, "source": "llm", "agent": False,
                            "model": getattr(cfg, "llm_model", "")}
        except Exception as exc:
            note = _brief_error(exc)
            return {"answer": _offline(question, bundle)
                    + "\n\n（云端模型暂不可用：%s，已自动切换本地规则引擎）" % note,
                    "source": "offline", "model": "", "llm_error": note}
    return {"answer": _offline(question, bundle), "source": "offline", "model": ""}


def answer_stream(store, cfg, sid, question, services=None, thread_key=None):
    """流式版 answer()（generator）：逐个 yield 事件 dict，调用方序列化为 NDJSON。

    与 answer() 保持一致的回退与记忆语义：
        engine==llm + agent      → _agent_chat_stream；异常先 yield
          {"type":"fallback","error":...} 再接离线流；
        engine==llm 未配 agent   → 非工具纯流式（复用 _LLM_SYSTEM 上下文拼装，
          直推内容增量，无工具）；
        engine==offline          → 规则引擎流（打字机效果）。
    历史记忆：仅 agent 模式在 final 之后把 user+assistant 追加到 thread_key
    （缺省 sid or "global"，与 answer() 一致）；plain / offline 模式不追加。
    """
    question = (question or "").strip()[:MAX_QUESTION]
    bundle = build_bundle(store, sid)
    if engine(cfg) == "llm":
        if agent_enabled(cfg):
            key = thread_key or sid or "global"
            hist_limit = int(getattr(cfg, "coach_history_max", 12) or 12)
            ctx = {"store": store, "cfg": cfg, "sid": sid,
                   "services": services or {}}
            final = None
            try:
                for ev in _agent_chat_stream(cfg, question, bundle, ctx,
                                             _history_get(key, hist_limit)):
                    if ev.get("type") == "final":
                        final = ev
                    yield ev
            except Exception as exc:
                yield {"type": "fallback", "error": _brief_error(exc)}
                for ev in _offline_stream(question, bundle):
                    yield ev
                return
            if final and final.get("answer"):
                _history_append(key, "user", question, hist_limit)
                _history_append(key, "assistant", final["answer"], hist_limit)
            return
        # 未配置 agent：纯问答流式（无工具），逐增量透传，最终一次性收尾
        payload = {
            "model": cfg.llm_model,
            "messages": [
                {"role": "system", "content": _LLM_SYSTEM},
                {"role": "user", "content": "【统计 JSON】%s\n\n【用户问题】%s" % (
                    json.dumps(_llm_context(bundle), ensure_ascii=False), question)},
            ],
            "stream": True,
            "temperature": 0.4,
            "max_tokens": 700,
        }
        try:
            parts = []
            for delta in _http_chat_stream(cfg, payload):
                piece = str(delta.get("content") or "")
                if piece:
                    parts.append(piece)
                    yield {"type": "text", "text": piece}
            text = "".join(parts)[:MAX_ANSWER]
            if text:
                yield _final_event(text, "llm", [], cfg)
                return
        except Exception as exc:
            yield {"type": "fallback", "error": _brief_error(exc)}
    # 离线兜底（engine==offline，或 LLM 空响应/异常）
    for ev in _offline_stream(question, bundle):
        yield ev


# ----------------------------------------------------------------------
# 学习计划（v1.11）：LLM 生成 4-6 条待执行学习计划，失败回退规则引擎；
# 持久化到 data/plan.json（与 settings.json 同一 data 目录）
# ----------------------------------------------------------------------
_PLAN_SYSTEM = (
    "你是「慧眸认知」学习状态系统的学习计划规划师。基于给定的学习统计数据，"
    "生成 4-6 条今天的具体学习计划：每条 text 不超过 36 字、可直接执行，"
    "并引用数据中的具体数字（分数/分钟/次数）；tag 只能取「专注|休息|复盘|弱点|纠错」之一。"
    '只输出 JSON：{"items":[{"text":"...","tag":"专注"}]}，禁止输出任何其他文字。'
)

_PLAN_TAGS = ("专注", "休息", "复盘", "弱点", "纠错")

_PLAN_LOCK = threading.Lock()


def _plan_path():
    """计划落盘路径：data 目录下 plan.json（目录复用 settings.json 所在目录）。"""
    return app_config.DATA_DIR / "plan.json"


def load_plan():
    """读取已保存的学习计划 dict；无文件/损坏/形状不对时返回 None。"""
    try:
        data = json.loads(_plan_path().read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    if isinstance(data, dict) and isinstance(data.get("items"), list):
        return data
    return None


def save_plan(plan):
    """校验并落盘学习计划（服务端保证 id 存在），返回规整后的 plan dict。

    校验失败抛 ValueError（app 层转 400）；文件读写用模块级 Lock 串行化。
    """
    if not isinstance(plan, dict):
        raise ValueError("计划必须是 JSON 对象")
    items = plan.get("items")
    if not isinstance(items, list) or not items:
        raise ValueError("items 必须是非空数组")
    if len(items) > 20:
        raise ValueError("计划项数量不能超过 20")
    clean = []
    for i, it in enumerate(items, 1):
        if not isinstance(it, dict):
            raise ValueError("第 %d 条计划必须是对象" % i)
        text = str(it.get("text") or "").strip()
        if not text:
            raise ValueError("第 %d 条计划 text 不能为空" % i)
        tag = str(it.get("tag") or "专注").strip() or "专注"
        clean.append({"id": str(it.get("id") or "p%d" % i).strip() or "p%d" % i,
                      "text": text[:100], "tag": tag[:10],
                      "done": bool(it.get("done"))})
    created = _f(plan.get("created_at"), 0.0)
    out = {"created_at": created if created > 0 else _now_ts(),
           "items": clean}
    path = _plan_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with _PLAN_LOCK, open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    return out


def clear_plan():
    """删除 plan.json（不存在时静默成功）。删除失败保留旧文件，不致命。"""
    with _PLAN_LOCK, contextlib.suppress(FileNotFoundError, OSError):
        _plan_path().unlink()


def _now_ts():
    return round(time.time(), 3)


def generate_plan(store, cfg, sid=None):
    """生成学习计划并落盘返回：LLM 严格 JSON 优先，异常/失败/未配置走规则兜底。"""
    items = None
    if engine(cfg) == "llm":
        try:
            payload = {
                "model": cfg.llm_model,
                "messages": [
                    {"role": "system", "content": _PLAN_SYSTEM},
                    {"role": "user", "content":
                        "【统计 JSON】%s\n请基于以上数据只输出要求的 JSON 学习计划。"
                        % json.dumps(_llm_context(build_bundle(store, sid)),
                                     ensure_ascii=False)},
                ],
                "temperature": 0.4,
                "max_tokens": 600,
            }
            data = _http_chat(cfg, payload)
            text = (((data.get("choices") or [{}])[0].get("message") or {})
                    .get("content")) or ""
            items = _plan_parse(text)
        except Exception:
            items = None
    if not items:
        items = _rule_plan(store, cfg)
    return save_plan({"created_at": _now_ts(), "items": items})


def _plan_parse(text):
    """宽松解析模型输出 JSON：校验后规整为 4-6 条 items；形状不符返回 None。"""
    t = str(text or "")
    lo, hi = t.find("{"), t.rfind("}")
    if lo < 0 or hi <= lo:
        return None
    try:
        data = json.loads(t[lo:hi + 1])
    except (ValueError, TypeError):
        return None
    raw = data.get("items") if isinstance(data, dict) else None
    if not isinstance(raw, list):
        return None
    items = []
    for it in raw:
        if not isinstance(it, dict):
            continue
        txt = str(it.get("text") or "").strip()
        if not txt:
            continue
        tag = str(it.get("tag") or "专注").strip()
        items.append({"text": txt[:36], "tag": tag if tag in _PLAN_TAGS else "专注"})
    if len(items) < 4:
        return None
    return items[:6]


def _rule_plan(store, cfg=None):
    """规则兜底计划：基于最后一个会话 summary 与今日 analytics，4-6 条带数字项。"""
    bundle = build_bundle(store, None)
    s = _summary(bundle)
    an = bundle.get("analytics") or {}
    today = an.get("today") or {}
    daily = an.get("daily") or []
    items = []
    if s:
        # 分心/低谷分钟 → 复盘并配番茄节奏
        pm = [p for p in (s.get("per_minute") or []) if p.get("avg_score") is not None]
        worst = min(pm, key=lambda p: _f(p.get("avg_score"), 999)) if pm else None
        if worst is not None:
            items.append({"text": "复盘第 %d 分钟低谷（%.0f 分），记录分心诱因"
                          % (int(_f(worst.get("minute"))) + 1, _f(worst.get("avg_score"))),
                          "tag": "复盘"})
        distracted = _f(today.get("focus_minutes"))
        total_min = _f(today.get("minutes"))
        if total_min > 0 and distracted < total_min:
            items.append({"text": "下次学习安排 %.0f 分钟纯专注（今日占比 %.0f%%）"
                          % (max(15.0, total_min * 0.5),
                             100.0 * distracted / total_min), "tag": "专注"})
        fun_min = _f((s.get("desktop") or {}).get("fun_time")) / 60.0
        if fun_min >= 1:
            items.append({"text": "专注期屏蔽娱乐应用，减少 %.0f 分钟娱乐时间" % fun_min,
                          "tag": "纠错"})
        perclos = _f(s.get("perclos_avg")) * 100
        if perclos >= 8:
            items.append({"text": "闭眼占比 %.0f%% 偏高：今晚 %s 前入睡"
                          % (perclos, "23 点" if perclos < 20 else "22 点"),
                          "tag": "弱点"})
    elif daily:
        # 无已结束会话：参考近 14 天表现做补强计划
        scored = [d for d in daily if d.get("avg_score") is not None]
        low = min(scored, key=lambda d: _f(d.get("avg_score"), 999)) if scored else None
        if low is not None:
            items.append({"text": "%s 得 %.0f 分偏低：先用 20 分钟重练当天弱项" % (
                          str(low.get("date") or ""), _f(low.get("avg_score"))),
                          "tag": "复盘"})
    if _f(today.get("sessions")) <= 0:
        items.append({"text": "今天还没开测：先跑 1 段 25 分钟专注学习",
                      "tag": "专注"})
    items.append({"text": "每学习 45 分钟远眺/起身休息 5 分钟", "tag": "休息"})
    if not any(i["tag"] == "弱点" for i in items):
        avg = _f(today.get("avg_score"))
        if avg > 0:
            items.append({"text": "针对今日均分 %.0f 预习薄弱知识点 20 分钟" % avg,
                          "tag": "弱点"})
    if not any(i["tag"] == "纠错" for i in items):
        items.append({"text": "把今天第 1 次分心发生的位置/应用记进分心台账", "tag": "纠错"})
    return items[:6]
