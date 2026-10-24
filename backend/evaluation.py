# -*- coding: utf-8 -*-
"""AI 学习评价：会话结束后自动生成多维评价（规则引擎 + 大模型智能体增强）。

两层结构（对应"感知—决策—执行"中的决策层）：

  第一层 · 规则评价（始终可用、零依赖、毫秒级）
      把一段会话的统计口径（分数分布、状态占比、疲劳/表情/桌面活动、
      目标达成、预测预警）折算成 6 个可解释维度的 0~100 分，并给出：
      总分与等级、一句话结论、亮点、问题、可执行建议、数据依据。
      它的作用是"保证任何环境下都有一份结构化评价"（答辩断网也能演示）。

  第二层 · 智能体评价（配置国产大模型后启用）
      复用 AI 教练的同一套工具层（get_session_detail / get_weekly_comparison /
      get_forecast_model_card ...），让模型自己按需取数，写出自然语言的总评、
      亮点、问题与下一步行动；输出为结构化 JSON，便于界面卡片化渲染。
      失败自动回退第一层，不影响主流程。

生成时机：会话结束（/api/session/stop）后由 SessionManager 调用，
规则评价同步产出（毫秒级），智能体评价在后台线程异步产出（数秒~数十秒），
前端轮询 /api/evaluation/current 即可看到"生成中 → 已完成"的状态流转。
"""
import json
import logging
import re
import threading
import time

from backend.report import svg_charts as svg

# 评价维度定义（key, 名称, 权重）
DIMENSIONS = (
    ("focus", "专注力", 0.24),
    ("stability", "稳定性", 0.16),
    ("endurance", "耐力", 0.16),
    ("emotion", "情绪状态", 0.12),
    ("efficiency", "学习效率", 0.18),
    ("goal", "目标达成", 0.14),
)

DIMENSION_LABELS = {k: label for k, label, _w in DIMENSIONS}

GRADES = (
    (85, "excellent", "优秀", "本次学习状态保持得很好，继续保持这个节奏。"),
    (70, "good", "良好", "整体状态不错，个别环节还有提升空间。"),
    (55, "fair", "待提升", "状态一般，重点在下面的问题项上做调整。"),
    (0, "weak", "需改进", "本次学习状态较弱，建议先调整环境与作息再开始。"),
)

MAX_TEXT = 600


def _f(v, d=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return d


def _clamp(v, lo=0.0, hi=100.0):
    return max(lo, min(hi, v))


def _summary_of(store, sid):
    sess = store.get_session(sid) if sid else None
    if sess is None:
        # 回退到最近一次已结束会话
        for s in store.list_sessions_with_summary(20):
            if s.get("duration") and s.get("avg_score") is not None:
                sess = store.get_session(s["id"])
                break
    if sess is None:
        return None, None
    try:
        raw = sess.get("summary")
        if isinstance(raw, dict):
            sm = raw
        else:
            sm = json.loads(raw or "{}")
    except Exception:
        sm = {}
    return sess, sm


# ----------------------------------------------------------------------
# 第一层：规则评价
# ----------------------------------------------------------------------
def _score_dimensions(sm):
    """把会话统计折算成 6 个维度的分数与解读。"""
    dur = _f(sm.get("duration"))
    avg = _f(sm.get("avg_score"))
    st = sm.get("state_time") or {}
    total_state = sum(_f(v) for v in st.values()) or 1.0
    focus_ratio = _f(sm.get("focus_ratio"))
    std = _f(sm.get("score_std"))
    slope = _f(sm.get("trend_slope"))
    perclos = _f(sm.get("perclos_avg"))
    longest = _f(sm.get("longest_focus_s"))
    on_screen = _f(sm.get("on_screen_ratio"))
    expr_time = sm.get("expression_time") or {}
    desk = sm.get("desktop") or {}
    goal = sm.get("goal") or {}

    out = {}

    # ① 专注力：平均分 + 专注占比
    v = 0.55 * avg + 0.45 * (focus_ratio * 100)
    out["focus"] = {
        "score": round(_clamp(v), 1),
        "detail": "平均注意力 %.1f 分，专注状态占比 %.0f%%" % (avg, focus_ratio * 100),
    }

    # ② 稳定性：波动越小越稳；同时看趋势
    v = 100 - std * 1.6
    if slope > 2:
        v += 6
    elif slope < -2:
        v -= 8
    out["stability"] = {
        "score": round(_clamp(v), 1),
        "detail": "分数波动标准差 %.1f，整体趋势%s" % (
            std, "向上" if slope > 3 else ("向下" if slope < -3 else "平稳")),
    }

    # ③ 耐力：最长连续专注 + 疲劳信号
    v = min(100.0, longest / 300.0 * 100)          # 5 分钟连续专注 = 满分
    if perclos >= 0.2:
        v -= 20
    elif perclos >= 0.12:
        v -= 8
    out["endurance"] = {
        "score": round(_clamp(v), 1),
        "detail": "最长连续专注 %s，闭眼占比 %.0f%%" % (svg.fmt_dur(longest), perclos * 100),
    }

    # ④ 情绪状态：按表情时长占比（confused/bored/happy 单位为秒）折算
    conf_s = _f(expr_time.get("confused"))
    bored_s = _f(expr_time.get("bored"))
    happy_s = _f(expr_time.get("happy"))
    e_total = conf_s + bored_s + happy_s
    if e_total > 0:
        conf_p = conf_s / e_total
        bored_p = bored_s / e_total
        happy_p = happy_s / e_total
        v = 100 - conf_p * 55 - bored_p * 40 + happy_p * 15
        detail = ("困惑 %.1f 分钟 · 无聊 %.1f 分钟 · 愉悦 %.1f 分钟"
                  % (conf_s / 60.0, bored_s / 60.0, happy_s / 60.0))
    else:
        v = 78.0
        detail = "本次未采集到明显表情信号（按中性处理）"
    out["emotion"] = {
        "score": round(_clamp(v), 1),
        "detail": detail,
    }

    # ⑤ 学习效率：在屏时长 × (1 - 娱乐占比) × 有效学习时长
    fun_ratio = 0.0
    cat = desk.get("category_time") or {}
    cat_total = sum(_f(v) for v in cat.values()) or 1.0
    fun_ratio = _f(cat.get("fun")) / cat_total
    v = on_screen * 100 * (1.0 - min(0.9, fun_ratio)) * (0.5 + 0.5 * min(1.0, dur / 1800.0))
    out["efficiency"] = {
        "score": round(_clamp(v), 1),
        "detail": "在屏时长占比 %.0f%%，娱乐应用占比 %.0f%%" % (
            on_screen * 100, fun_ratio * 100),
    }

    # ⑥ 目标达成：目标进度 + 是否达成
    ratio = _f(goal.get("ratio"))
    reached = bool(goal.get("reached"))
    v = ratio * 100 if goal else 0.0
    if reached:
        v = max(v, 92.0)
    out["goal"] = {
        "score": round(_clamp(v), 1),
        "detail": ("目标已达成（时长与分数双条件）" if reached
                   else ("未设目标" if not goal else "目标完成度 %.0f%%" % (ratio * 100))),
    }
    return out


def _grade(score):
    for limit, key, label, desc in GRADES:
        if score >= limit:
            return key, label, desc
    return "weak", "需改进", GRADES[-1][3]


def _highlights(sm, dims):
    """亮点：从数据里挑出做得好的地方（每条都带数字）。"""
    items = []
    st = sm.get("state_time") or {}
    focus_ratio = _f(sm.get("focus_ratio"))
    avg = _f(sm.get("avg_score"))
    longest = _f(sm.get("longest_focus_s"))
    if focus_ratio >= 0.45:
        items.append("专注状态占比 %.0f%%，保持在有效学习区间" % (focus_ratio * 100))
    if longest >= 600:
        items.append("最长连续专注 %s，抗干扰能力不错" % svg.fmt_dur(longest))
    if avg >= 80:
        items.append("平均注意力 %.1f 分，状态稳定" % avg)
    if _f(sm.get("trend_slope")) > 2:
        items.append("注意力整体呈上升趋势（+%.1f 分/分钟）" % _f(sm.get("trend_slope")))
    desk = sm.get("desktop") or {}
    cat = desk.get("category_time") or {}
    cat_total = sum(_f(v) for v in cat.values()) or 1.0
    if cat_total > 0 and _f(cat.get("study")) / cat_total >= 0.8:
        items.append("%.0f%% 的桌面时间在学习类软件上，目标感明确"
                     % (_f(cat.get("study")) / cat_total * 100))
    if _f(sm.get("risk_events")) == 0 and _f(sm.get("duration")) > 300:
        items.append("全程没有触发分心预警，学习连贯性好")
    if (sm.get("goal") or {}).get("reached"):
        items.append("达成学习目标（时长 + 分数双条件）")
    if not items:
        items.append("完成了本次学习并生成了完整记录，坚持本身就是进步")
    return items[:4]


def _issues(sm, dims):
    """问题：定位最需要改善的环节（按维度得分升序 + 关键事件）。

    顺序即优先级：分心 > 目标未达成 > 疲劳 > 娱乐应用 > 他人干扰 > 光线 > 趋势 > 表情。
    """
    items = []
    st = sm.get("state_time") or {}
    total = sum(_f(v) for v in st.values()) or 1.0
    if _f(st.get("distracted")) / total >= 0.15:
        items.append("分心状态累计 %s，占比 %.0f%%，是本次最大的失分点"
                     % (svg.fmt_dur(_f(st.get("distracted"))),
                        _f(st.get("distracted")) / total * 100))
    goal = sm.get("goal") or {}
    if goal.get("target_s") and not goal.get("reached"):
        items.append("学习目标未达成（完成度 %.0f%%）" % (_f(goal.get("ratio")) * 100))
    if _f(sm.get("perclos_avg")) >= 0.15:
        items.append("闭眼占比 %.0f%%，存在疲劳迹象，注意力下降可能不是态度问题"
                     % (_f(sm.get("perclos_avg")) * 100))
    desk = sm.get("desktop") or {}
    if _f(desk.get("fun_time")) >= 60:
        apps = desk.get("top_apps") or []
        app = ("（%s 等）" % apps[0].get("app")) if apps else ""
        items.append("约 %.0f 分钟停留在娱乐类应用%s" % (_f(desk.get("fun_time")) / 60.0, app))
    if int(_f(sm.get("extra_face_events"))) >= 1:
        items.append("画面中出现他人干扰 %d 次，存在环境分心" % int(_f(sm.get("extra_face_events"))))
    if _f(sm.get("low_light_ratio")) >= 0.2:
        items.append("约 %.0f%% 的时间环境光线偏暗，容易诱发疲劳" % (_f(sm.get("low_light_ratio")) * 100))
    if _f(sm.get("trend_slope")) < -2:
        items.append("注意力随时间下滑（%.1f 分/分钟），后半段状态变差" % _f(sm.get("trend_slope")))
    expr_time = sm.get("expression_time") or {}
    bored_s = _f(expr_time.get("bored"))
    if bored_s >= 120:
        items.append("无聊表情累计约 %.0f 分钟，可能内容难度或节奏不合适" % (bored_s / 60.0))
    if not items:
        items.append("未发现明显问题，可以适当提高难度或延长单次学习时长")
    return items[:4]


def _actions(sm, dims):
    """可执行建议：每条都给出具体动作 + 依据。"""
    acts = []
    st = sm.get("state_time") or {}
    total = sum(_f(v) for v in st.values()) or 1.0
    if _f(st.get("distracted")) / total >= 0.12:
        acts.append("把高风险时段（注意力低谷分钟）安排成休息或换科目，单次专注控制在 25-40 分钟")
    if _f(sm.get("perclos_avg")) >= 0.15:
        acts.append("今晚保证 7 小时以上睡眠，疲劳状态下硬撑只会拉低均分")
    desk = sm.get("desktop") or {}
    if _f(desk.get("fun_time")) >= 60:
        acts.append("学习时段关闭娱乐类应用（本次有 %.0f 分钟娱乐时长），"
                    "改用「学习小组」排名互相监督" % (_f(desk.get("fun_time")) / 60.0))
    if int(_f(sm.get("extra_face_events"))) >= 1:
        acts.append("找一个独立安静的学习空间，减少他人入镜带来的干扰")
    if _f(sm.get("low_light_ratio")) >= 0.2:
        acts.append("把学习位补光到 300-500lux，避免昏暗环境下提前疲劳")
    if dims.get("stability", {}).get("score", 100) < 70:
        acts.append("尝试开启番茄钟（25/5），用固定节奏替代凭感觉切换")
    if dims.get("emotion", {}).get("score", 100) < 70:
        acts.append("遇到困惑/无聊时主动停下来复述一遍要点，比硬看下去更有效")
    if not acts:
        acts.append("保持当前节奏：固定学习时段 + 25/5 番茄节奏，连续 3 天即可看到周画像变化")
    return acts[:3]


def build_rule_evaluation(store, sid=None):
    """规则评价（第一层）：不依赖任何外部服务。"""
    sess, sm = _summary_of(store, sid)
    if sess is None or not sm or sm.get("empty"):
        return None
    dims = _score_dimensions(sm)
    total = sum(dims[k]["score"] * w for k, _label, w in DIMENSIONS)
    gkey, glabel, gdesc = _grade(total)
    return {
        "session_id": sess.get("id"),
        "engine": "rule",
        "generated_at": int(time.time()),
        "total_score": round(total, 1),
        "grade": gkey,
        "grade_label": glabel,
        "grade_desc": gdesc,
        "headline": "本次学习综合 %s 分（%s）：%s" % (round(total, 1), glabel, gdesc),
        "dimensions": [
            {"key": k, "label": label, "score": dims[k]["score"],
             "detail": dims[k]["detail"], "weight": w}
            for k, label, w in DIMENSIONS
        ],
        "highlights": _highlights(sm, dims),
        "issues": _issues(sm, dims),
        "actions": _actions(sm, dims),
        "stats": {
            "duration": round(_f(sm.get("duration")), 1),
            "avg_score": round(_f(sm.get("avg_score")), 1),
            "focus_ratio": round(_f(sm.get("focus_ratio")), 3),
            "study_time": round(_f(sm.get("study_time")), 1),
            "break_time": round(_f(sm.get("break_time")), 1),
            "risk_events": int(_f(sm.get("risk_events"))),
        },
    }


# ----------------------------------------------------------------------
# 第二层：智能体评价（国产大模型 + 工具调用）
# ----------------------------------------------------------------------
_AGENT_SYSTEM = (
    "你是「慧眸认知」系统的 AI 学习评价助手，负责为学生本人写一份**本次学习会话的评价**。"
    "规则：① 只依据给出的统计数据与工具返回的数据，禁止编造数字；"
    "② 需要更细的数据可调用工具查询；"
    "③ 输出必须是严格 JSON（不要 markdown 代码块、不要多余文字），字段为："
    'headline（不超过 30 字的总体评价）、summary（80-150 字的总体点评）、'
    'highlights（2-3 条亮点，每条不超过 40 字）、issues（2-3 条问题，每条不超过 40 字）、'
    'actions（3 条可执行的下一步动作，每条不超过 45 字，必须具体可执行）、'
    'encouragement（一句话鼓励，不超过 30 字）；'
    "④ 语气专业、具体、友善，简体中文。"
)

_AGENT_TOOLS = [
    {"type": "function", "function": {
        "name": "get_session_detail",
        "description": "获取某次会话的详细统计（状态分布/最低谷分钟/疲劳/桌面应用/事件/目标）；"
                       "session_id 省略时取最近一次",
        "parameters": {"type": "object", "properties": {
            "session_id": {"type": "string", "description": "会话 ID，可省略"}},
            "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "get_weekly_comparison",
        "description": "获取近 7 天与前 7 天的对比（学习天数/总时长/加权均分/专注时长）",
        "parameters": {"type": "object", "properties": {}, "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "get_forecast_model_card",
        "description": "获取分心预测模型信息（架构/训练样本/回测命中率）",
        "parameters": {"type": "object", "properties": {}, "additionalProperties": False}}},
]


def _parse_json(text):
    """从模型输出里稳健地提取 JSON（容忍 ```json 包裹与前后多余文字）。"""
    if not text:
        return None
    t = text.strip()
    t = re.sub(r"^```(?:json)?|```$", "", t, flags=re.S).strip()
    t = t.strip("`").strip()
    try:
        return json.loads(t)
    except Exception:
        pass
    m = re.search(r"\{.*\}", t, flags=re.S)
    if m:
        try:
            return json.loads(m.group(0))
        except Exception:
            return None
    return None


def _agent_review(cfg, rule_eval, ctx):
    """调用大模型生成结构化评价；返回 (dict, 工具调用记录) 或 (None, [])。"""
    from backend import coach  # 延迟导入，避免循环依赖
    if not coach.agent_enabled(cfg):
        return None, []
    payload = {
        "model": cfg.llm_model,
        "messages": [
            {"role": "system", "content": _AGENT_SYSTEM},
            {"role": "user", "content": "【本次会话统计】%s\n【规则评价草稿】%s\n\n"
                                        "请生成 JSON 格式的学习评价。"
             % (json.dumps(rule_eval.get("stats") or {}, ensure_ascii=False),
                json.dumps({k: rule_eval.get(k) for k in
                            ("total_score", "grade_label", "dimensions",
                             "highlights", "issues", "actions")},
                           ensure_ascii=False))},
        ],
        "tools": _AGENT_TOOLS,
        "tool_choice": "auto",
        "temperature": 0.3,
        "max_tokens": 900,
    }
    tools_used = []
    for _ in range(3):
        data = coach._http_chat(cfg, payload)
        msg = (data.get("choices") or [{}])[0].get("message") or {}
        calls = msg.get("tool_calls") or []
        if not calls:
            obj = _parse_json(msg.get("content") or "")
            if not obj:
                return None, tools_used
            return obj, tools_used
        payload["messages"].append({"role": "assistant", "content": msg.get("content") or "",
                                    "tool_calls": calls})
        for call in calls[:3]:
            fn = (call.get("function") or {})
            name = str(fn.get("name") or "")
            try:
                args = json.loads(fn.get("arguments") or "{}")
                if not isinstance(args, dict):
                    args = {}
            except Exception:
                args = {}
            try:
                result = coach._run_tool(name, args, ctx)
                ok = True
            except Exception:
                result, ok = {"error": "工具执行失败"}, False
            tools_used.append({"name": name, "ok": ok})
            payload["messages"].append({
                "role": "tool", "tool_call_id": str(call.get("id") or ""),
                "content": json.dumps(result, ensure_ascii=False, default=str)[:2000],
            })
    return None, tools_used


def _as_list(v, limit=3, maxlen=60):
    if v is None:
        return []
    if isinstance(v, str):
        v = [v]
    out = []
    for x in v:
        s = str(x).strip()
        if s:
            out.append(s[:maxlen])
    return out[:limit]


def merge_agent(rule_eval, agent_obj, tools_used):
    """把智能体文案合并进规则评价（维度分数仍以规则为准，保证可解释与可复现）。"""
    if not rule_eval or not agent_obj:
        return rule_eval
    out = dict(rule_eval)
    out["engine"] = "llm"
    out["agent_tools"] = tools_used or []
    headline = str(agent_obj.get("headline") or "").strip()[:60]
    summary = str(agent_obj.get("summary") or "").strip()[:MAX_TEXT]
    if headline:
        out["headline"] = headline
    if summary:
        out["summary"] = summary
    hl = _as_list(agent_obj.get("highlights"), 3, 80)
    if hl:
        out["highlights"] = hl
    iss = _as_list(agent_obj.get("issues"), 3, 80)
    if iss:
        out["issues"] = iss
    act = _as_list(agent_obj.get("actions"), 3, 90)
    if act:
        out["actions"] = act
    enc = str(agent_obj.get("encouragement") or "").strip()[:60]
    if enc:
        out["encouragement"] = enc
    return out


# ----------------------------------------------------------------------
# 持久化 + 异步生成
# ----------------------------------------------------------------------
def _save(store, sid, payload):
    try:
        store.save_evaluation(sid, payload)
    except Exception:
        pass


def _load(store, sid):
    try:
        return store.get_evaluation(sid)
    except Exception:
        return None


def generate(store, cfg, sid=None, services=None, use_agent=True):
    """生成评价：规则部分同步返回；智能体部分（若启用）在后台线程续写。"""
    rule = build_rule_evaluation(store, sid)
    if rule is None:
        return None
    sid = rule["session_id"]
    _save(store, sid, rule)
    if use_agent:
        _spawn_agent(store, cfg, sid, rule, services)
    return rule


def _spawn_agent(store, cfg, sid, rule, services):
    """后台线程生成智能体评价（失败静默，保留规则评价）。"""
    from backend import coach

    if not coach.agent_enabled(cfg):
        return

    def _work():
        ctx = {"store": store, "cfg": cfg, "sid": sid, "services": services or {}}
        try:
            obj, tools_used = _agent_review(cfg, rule, ctx)
            merged = merge_agent(rule, obj, tools_used)
            if merged:
                _save(store, sid, merged)
        except Exception:
            pass

    t = threading.Thread(target=_work, name="huimou-eval-agent", daemon=True)
    t.start()


def regenerate(store, cfg, sid, services=None, timeout_s=45.0):
    """手动重新生成（含智能体，等待其返回，超时回退规则评价）。"""
    rule = build_rule_evaluation(store, sid)
    if rule is None:
        return None
    _save(store, rule["session_id"], rule)
    from backend import coach
    if not coach.agent_enabled(cfg):
        return rule
    ctx = {"store": store, "cfg": cfg, "sid": rule["session_id"], "services": services or {}}
    # 智能体最多 3 轮 × LLM 超时，最坏 ~90s；限时 timeout_s 避免请求端无限转圈
    import concurrent.futures
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
            fut = ex.submit(_agent_review, cfg, rule, ctx)
            try:
                obj, tools_used = fut.result(timeout=max(1.0, float(timeout_s)))
            except concurrent.futures.TimeoutError:
                logging.exception("智能体评价超时（%.0fs），保留规则评价", timeout_s)
                return rule
        merged = merge_agent(rule, obj, tools_used)
        if merged:
            _save(store, rule["session_id"], merged)
            return merged
    except Exception:
        logging.exception("智能体评价失败，保留规则评价")
    return rule


def current(store, sid=None):
    """取当前（或最近一次）会话的评价。"""
    if sid:
        return _load(store, sid)
    for s in store.list_sessions_with_summary(20):
        if s.get("duration") and s.get("avg_score") is not None:
            ev = _load(store, s["id"])
            if ev:
                return ev
            return None
    return None
