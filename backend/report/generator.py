"""学习报告生成：总结 + 智能建议 + 内联 SVG 图表 -> 单文件 HTML。"""
import json
import time

from backend import pages
from backend.report import svg_charts as svg


def _sanitize_summary(s):
    """summary 字段级 None 归一化（就地修改）。

    旧版本落库或部分损坏的 summary JSON 里，显式 None 会绕过 .get(k, 默认)
    （默认值只防 key 缺失、不防 None），在建议规则比较 / KPI 格式化 / 图表
    渲染链路炸 TypeError。数据充分性门禁只拦 avg_score is None，其余字段
    在这里统一兜底；avg_score 走到此处必有值，不在白名单内。
    """
    num_keys = (
        "focus_ratio", "blink_rate_avg", "perclos_avg", "trend_slope",
        "yawn_count", "fidget_avg", "too_close_count", "distracted_events",
        "longest_focus_s", "segment_count", "records_count",
        "low_light_ratio", "brightness_avg", "extra_face_events", "fun_events",
        "confusion_avg", "confused_events", "boredom_avg", "input_rate_avg",
        "risk_events", "risk_max", "break_time", "study_time", "p50_score",
        "max_score", "on_screen_ratio", "duration",
    )
    seq_keys = ("per_minute", "curve", "segments", "events", "scatter")
    map_keys = ("state_time", "gaze_zones", "distracted_zones",
                "expression_time", "component_avgs", "desktop", "pomodoro")
    for k in num_keys:
        if s.get(k) is None:
            s[k] = 0.0
    for k in seq_keys:
        if s.get(k) is None:
            s[k] = []
    for k in map_keys:
        if s.get(k) is None:
            s[k] = {}
    # 计数/时长类容器的值 None → 0
    for k in ("state_time", "gaze_zones", "distracted_zones", "expression_time"):
        for vk, vv in list(s[k].items()):
            if vv is None:
                s[k][vk] = 0
    # 桌面活动嵌套
    desk = s["desktop"]
    if desk:
        for k in ("fun_time", "study_time"):
            if desk.get(k) is None:
                desk[k] = 0.0
        ct = desk.get("category_time")
        if ct is None:
            desk["category_time"] = {}
        else:
            for vk, vv in list(ct.items()):
                if vv is None:
                    ct[vk] = 0.0
    # 每分钟桶：数值兜底（brightness 保留 None——brightness_chart 用 is not None 判有效采样）
    for p in s["per_minute"]:
        if isinstance(p, dict):
            for k in ("minute", "avg_score", "distracted_s", "blink_rate", "perclos"):
                if p.get(k) is None:
                    p[k] = 0 if k == "minute" else 0.0
    # 分数曲线元素：缺键/None 全兜（attention_curve 直接索引 score/state）
    for p in s["curve"]:
        if isinstance(p, dict):
            p.setdefault("t", 0.0)
            p.setdefault("state", "normal")
            if p.get("score") is None:
                p["score"] = 0.0
    # 专注片段元素：segments 表直接索引 start/end/duration/avg_score
    for p in s["segments"]:
        if isinstance(p, dict):
            for k in ("start", "end", "duration", "avg_score"):
                if p.get(k) is None:
                    p[k] = 0.0
    return s


def build_recommendations(summary):
    """基于统计规则的智能学习建议。"""
    if summary.get("empty"):
        return [("info", "会话时长过短，暂无法给出有效建议。")]

    recs = []
    avg = summary.get("avg_score", 0.0)
    focus_ratio = summary.get("focus_ratio", 0.0)
    perclos = summary.get("perclos_avg", 0.0)
    blink = summary.get("blink_rate_avg", 0.0)
    trend = summary.get("trend_slope", 0.0)
    yawns = summary.get("yawn_count", 0)
    fidget = summary.get("fidget_avg", 0.0)
    close_alerts = summary.get("too_close_count", 0)
    distracted_events = summary.get("distracted_events", 0)
    longest = summary.get("longest_focus_s", 0.0)

    # 分心热点分钟
    per_minute = summary.get("per_minute", [])
    hot = None
    if per_minute:
        worst = max(per_minute, key=lambda p: p.get("distracted_s", 0.0))
        if worst.get("distracted_s", 0.0) >= 25.0:
            hot = worst["minute"] + 1

    if avg >= 80 and focus_ratio >= 0.5:
        recs.append((
            "ok",
            "整体表现出色：平均注意力 %.0f 分，专注时长占比 %.0f%%。保持当前的学习节奏和环境。"
            % (avg, focus_ratio * 100),
        ))
    elif avg >= 65:
        recs.append(("ok", "整体状态良好：平均注意力 %.0f 分。可在状态较好的时段安排难度更高的任务。" % avg))
    elif avg >= 45:
        recs.append(("warn", "整体注意力中等（%.0f 分）：建议采用番茄工作法（25 分钟学习 + 5 分钟休息），并在休息时活动身体。" % avg))
    else:
        recs.append(("alert", "整体注意力偏低（%.0f 分）：建议检查学习环境（光线、桌面整洁度、手机干扰），并缩短单次学习时长。" % avg))

    if trend <= -3.0:
        recs.append(("warn", "注意力呈下降趋势（约 %.1f 分/分钟）：建议尽快安排 5-10 分钟休息，避免低效坚持。" % trend))
    elif trend >= 3.0:
        recs.append(("ok", "注意力随时间上升（约 +%.1f 分/分钟）：说明进入状态较快，本轮学习可以在状态高点收尾。" % trend))

    if hot is not None:
        recs.append(("warn", "第 %d 分钟前后分心显著：如果此时段出现疲劳或干扰，可尝试调整任务顺序或短暂休息。" % hot))

    if perclos >= 0.20 or yawns >= 4:
        recs.append((
            "alert",
            "检测到明显疲劳信号（闭眼占比 %.0f%%、哈欠 %d 次）：请优先保证睡眠，并遵循 20-20-20 护眼法则。"
            % (perclos * 100, yawns),
        ))
    elif perclos >= 0.12:
        recs.append(("warn", "出现早期疲劳迹象（闭眼占比 %.0f%%）：建议每小时远眺放松 1-2 次。" % (perclos * 100)))

    if 0 < blink < 8:
        recs.append(("warn", "眨眼频率偏低（%.1f 次/分，正常 12-20）：屏幕注视时记得多眨眼，预防干眼。" % blink))
    elif blink > 27:
        recs.append(("info", "眨眼频率偏高（%.1f 次/分）：可能是眼睛干涩或紧张，注意休息与环境光线。" % blink))

    if fidget >= 0.5:
        recs.append(("info", "坐姿稳定性一般（小动作偏多）：保持椅子支撑、双脚落地，有助于维持专注。"))

    if close_alerts >= 2:
        recs.append(("info", "多次检测到距离屏幕过近：建议保持 50-70cm 阅读距离，保护视力。"))

    if distracted_events >= 8:
        recs.append(("warn", "分心次数较多（%d 次）：建议关闭手机通知，整理桌面，减少视觉干扰。" % distracted_events))

    if longest >= 600:
        recs.append(("ok", "最长连续专注 %.0f 分钟，专注耐力不错。" % (longest / 60.0)))

    # ---- 学习目标 ----
    goal = summary.get("goal")
    if goal:
        tgt = goal.get("target_s", 0.0) / 60.0
        got = goal.get("achieved_s", 0.0) / 60.0
        if goal.get("reached"):
            msg = "学习目标达成：本次专注 %.0f 分钟（目标 %.0f 分钟）。" % (got, tgt)
            if goal.get("target_score"):
                msg += "目标分数 %.0f 分：%s。" % (
                    goal["target_score"],
                    "已达标" if goal.get("score_target_ok") else "未达标，继续加油")
            recs.append(("ok", msg))
        else:
            recs.append(("warn", "目标未完成：本次专注 %.0f 分钟，距目标 %.0f 分钟还差 %.0f 分钟，下次可分两段完成。"
                         % (got, tgt, max(0.0, tgt - got))))

    # ---- 番茄钟 ----
    pom = summary.get("pomodoro") or {}
    if pom.get("used") and pom.get("done", 0) > 0:
        recs.append(("info", "番茄工作法：完成 %d 个专注周期（%.0f 分钟专注 + %.0f 分钟休息），节奏良好。"
                     % (pom["done"], pom.get("focus_min") or 25, pom.get("break_min") or 5)))

    # ---- 环境光线 ----
    low_ratio = summary.get("low_light_ratio", 0.0)
    if low_ratio >= 0.25:
        recs.append(("warn", "本次约 %.0f%% 的时间环境光线偏暗（平均亮度 %.0f/255）：建议提高照明亮度，保护视力。"
                     % (low_ratio * 100, summary.get("brightness_avg", 0.0))))
    elif low_ratio > 0 and summary.get("brightness_avg", 0.0) < 80:
        recs.append(("info", "环境亮度整体偏低（%.0f/255），适当补光有助于保持清醒。"
                     % summary.get("brightness_avg", 0.0)))

    # ---- 他人干扰 ----
    if summary.get("extra_face_events", 0) > 0:
        recs.append(("warn", "检测到他人干扰 %d 次（画面中出现其他人）：独立安静的学习空间是专注的基础。"
                     % summary["extra_face_events"]))

    # ---- 桌面活动（学习/娱乐应用）----
    desk = summary.get("desktop") or {}
    fun_s = desk.get("fun_time", 0.0) if desk else 0.0
    if fun_s >= 300:
        recs.append(("warn", "本次约 %.0f 分钟在使用娱乐类应用（共提醒 %d 次）：学习时建议关闭无关软件，减少注意力切换成本。"
                     % (fun_s / 60.0, summary.get("fun_events", 0))))
    elif fun_s >= 60:
        recs.append(("info", "检测到娱乐应用使用约 %.0f 分钟：注意控制使用节奏，避免打断学习状态。" % (fun_s / 60.0)))

    # ---- 表情 / 困惑 / 无聊 ----
    confusion_avg = summary.get("confusion_avg", 0.0)
    confused_events = summary.get("confused_events", 0)
    bored_avg = summary.get("boredom_avg", 0.0)
    expr_time = summary.get("expression_time") or {}
    if confused_events >= 3 or confusion_avg >= 0.45:
        recs.append(("warn", "检测到困惑表情 %d 次（平均困惑度 %.0f%%）：建议回看难点、放慢节奏或向老师同学求助。"
                     % (confused_events, confusion_avg * 100)))
    if bored_avg >= 0.45 and expr_time.get("bored", 0.0) >= 60:
        recs.append(("warn", "无聊表情占比较高（约 %.0f 分钟）：内容可能过难或过易，建议调整任务难度或更换学习材料。"
                     % (expr_time.get("bored", 0.0) / 60.0)))
    elif expr_time.get("happy", 0.0) >= 300:
        recs.append(("ok", "学习过程中心情愉快（微笑表情约 %.0f 分钟）：保持积极情绪有助于长期坚持。"
                     % (expr_time.get("happy", 0.0) / 60.0)))

    # ---- 键鼠行为融合 ----
    input_avg = summary.get("input_rate_avg", 0.0)
    if 0 < input_avg < 8:
        recs.append(("info", "键鼠操作偏少（平均 %.0f 次/分）：如果正在被动听课可忽略；若在刷题，可能是走神或停滞，建议动笔做笔记。" % input_avg))
    elif input_avg >= 100:
        recs.append(("info", "键鼠操作频繁（平均 %.0f 次/分）：学习类输入有助于保持投入，注意避免频繁切换窗口。" % input_avg))

    # ---- 分心预测预警 ----
    risk_events = summary.get("risk_events", 0)
    risk_max = summary.get("risk_max", 0.0)
    if risk_events >= 3 or risk_max >= 0.85:
        recs.append(("warn", "本次触发分心预警 %d 次（最高风险 %.0f%%）：系统已在你分心前提前提醒，建议把高风险时段安排为休息。"
                     % (risk_events, risk_max * 100)))

    # ---- 分心方向分析 ----
    zones = summary.get("distracted_zones") or {}
    total_dz = sum(zones.values())
    if total_dz >= 20:
        worst, worst_n = max(zones.items(), key=lambda kv: kv[1])
        if worst != "center" and worst_n / total_dz >= 0.4:
            direction = {"left": "左侧", "right": "右侧", "up": "上方", "down": "下方"}.get(worst)
            if direction:
                recs.append(("info", "分心时视线主要偏向%s（占分心时段 %.0f%%）：检查该方向是否有手机、他人或门口等干扰源。"
                             % (direction, worst_n / total_dz * 100)))

    if not recs:
        recs.append(("info", "数据量较少，继续积累会话后可获得更准确的建议。"))
    return recs


def _kpi_card(label, value, sub="", tone="normal"):
    return (
        f'<div class="kpi {tone}"><div class="kpi-value">{svg.esc(value)}</div>'
        f'<div class="kpi-label">{svg.esc(label)}</div>'
        f'<div class="kpi-sub">{svg.esc(sub)}</div></div>'
    )


def _desktop_section(desk):
    """桌面活动分布板块（学习/娱乐应用时长与常用应用）。"""
    if not desk:
        return ""
    cat_labels = {"study": "学习类应用", "fun": "娱乐类应用", "neutral": "其他应用",
                  "idle": "挂机 / 离开", "unknown": "未知"}
    cat_time = desk.get("category_time") or {}
    total_t = max(1e-6, sum(cat_time.values()))
    rows = "".join(
        f'<tr><td>{cat_labels.get(k, k)}</td><td>{svg.fmt_dur(v)}</td><td>{v / total_t * 100:.0f}%</td></tr>'
        for k, v in sorted(cat_time.items(), key=lambda kv: kv[1], reverse=True)
    ) or '<tr><td colspan="3" class="empty">暂无数据</td></tr>'
    apps = desk.get("top_apps") or []
    app_txt = "、".join(f'{svg.esc(a["app"])}（{svg.fmt_dur(a["s"])}）' for a in apps[:6]) or "暂无"
    return f"""
    <section class="card wide">
      <h2>桌面活动分布（学习 / 娱乐应用识别）</h2>
      <table><thead><tr><th>类别</th><th>时长</th><th>占比</th></tr></thead>
      <tbody>{rows}</tbody></table>
      <p class="overview" style="margin-top:12px">最常用应用：{app_txt}</p>
      <p class="empty" style="margin-top:6px">仅统计前台窗口标题与应用名（本机处理），不截屏、不上传任何内容。</p>
    </section>
    """


_COACH_HTML = """
    <section class="card wide" id="coach-card">
      <h2>AI 学习教练 · 对话解读 <span class="badge" id="coach-engine">检测中…</span></h2>
      <p class="empty">基于本次会话与近 14 天统计作答，可问「我为什么这段时间分心？」「和上周比怎么样？」「如何改进？」</p>
      <div id="coach-msgs"></div>
      <div class="coach-row">
        <input id="coach-input" maxlength="200" placeholder="向 AI 教练提问…">
        <button id="coach-send">发送</button>
      </div>
      <div class="coach-chips">
        <button data-q="我为什么这段时间分心？">我为什么分心？</button>
        <button data-q="和上周比怎么样？">和上周比？</button>
        <button data-q="如何改进？">如何改进？</button>
        <button data-q="疲劳情况如何？">疲劳情况？</button>
      </div>
    </section>
"""

_COACH_JS = """
(function(){
  var sid = __SESSION_ID__;
  var msgs = document.getElementById('coach-msgs');
  var input = document.getElementById('coach-input');
  var sendBtn = document.getElementById('coach-send');
  var engineEl = document.getElementById('coach-engine');
  if (!msgs) return;
  var busy = false;
  fetch('/api/coach/status').then(function(r){ return r.json(); }).then(function(st){
    engineEl.textContent = st.engine === 'llm' ? ('云端模型 · ' + (st.model || '')) : '本地规则引擎';
  }).catch(function(){ engineEl.textContent = '本地规则引擎'; });
  function bubble(role, text, src){
    var d = document.createElement('div');
    d.className = 'coach-msg ' + role;
    d.textContent = text;
    if (src) { var s = document.createElement('span'); s.className = 'src'; s.textContent = src; d.appendChild(s); }
    msgs.appendChild(d);
    d.scrollIntoView({ block: 'nearest' });
    return d;
  }
  function ask(q){
    q = (q || '').trim();
    if (!q || busy) return;
    busy = true; sendBtn.disabled = true; input.value = '';
    bubble('user', q);
    var pending = bubble('bot pending', '思考中…');
    fetch('/api/coach/chat', { method:'POST', headers:{ 'Content-Type':'application/json' },
      body: JSON.stringify({ question: q, session_id: sid }) })
      .then(function(r){ return r.json(); })
      .then(function(res){
        msgs.removeChild(pending);
        if (res && res.ok) {
          var srcLabel = res.source === 'llm' ? ('云端大模型' + (res.model ? ' · ' + res.model : '')) : '本地规则引擎';
          bubble('bot', res.answer || '(空回复)', srcLabel);
        } else {
          bubble('bot', '回答失败：' + ((res && res.error) || '未知错误'));
        }
      })
      .catch(function(){
        msgs.removeChild(pending);
        bubble('bot', '网络异常，请稍后重试。');
      })
      .then(function(){ busy = false; sendBtn.disabled = false; input.focus(); });
  }
  sendBtn.addEventListener('click', function(){ ask(input.value); });
  input.addEventListener('keydown', function(e){ if (e.key === 'Enter') { e.preventDefault(); ask(input.value); } });
  Array.prototype.forEach.call(document.querySelectorAll('.coach-chips button'), function(b){
    b.addEventListener('click', function(){ ask(b.getAttribute('data-q')); });
  });
})();
"""


def _coach_section(sid):
    # json.dumps 默认不转义 HTML 元字符，sid 若含 `</script>` 可提前闭合内联
    # 脚本并注入任意 JS。把 < > & 一律转成 \uXXXX（JS/JSON 标准转义，求值后
    # 值完全不变），内联脚本里便不可能出现 `</script`、`<!--` 或 `<script>`。
    sid_literal = (json.dumps(sid or "")
                   .replace("<", "\\u003c")
                   .replace(">", "\\u003e")
                   .replace("&", "\\u0026"))
    script = _COACH_JS.replace("__SESSION_ID__", sid_literal)
    return _COACH_HTML + "<script>" + script + "</script>"


def _chapter_section(summary, chapters, duration):
    """课程低谷定位：每分钟低谷时段 → 已打点章节，形成「注意力-课程内容」对齐表。"""
    pm = [p for p in (summary.get("per_minute") or []) if p.get("avg_score") is not None]
    chapters = chapters or []

    marks_html = ""
    if chapters:
        chips = "".join(
            f'<span class="mark-chip">{svg.fmt_mmss(ch["t"])} 《{svg.esc(ch["title"])}》'
            + (f' · 视频 {svg.fmt_mmss(ch["course_pos"])}' if ch.get("course_pos") is not None
               else "")
            + "</span>"
            for ch in chapters[:20]
        )
        marks_html = f'<div class="marks-line">已打点章节：{chips}</div>'

    # 低谷检测：低于「会话均分与 25 分位中值」的分钟段，相邻分钟合并
    valleys = []
    if len(pm) >= 3:
        vals = sorted(p["avg_score"] for p in pm)
        q25 = vals[max(0, int(len(vals) * 0.25) - 1)]
        avg = summary.get("avg_score", 0.0) or 0.0
        thr = min(75.0, (avg + q25) / 2.0)
        groups = []
        for p in pm:
            if p["avg_score"] > thr:
                continue
            if groups and p["minute"] - groups[-1][-1]["minute"] <= 1:
                groups[-1].append(p)
            else:
                groups.append([p])
        groups.sort(key=lambda g: sum(x["avg_score"] for x in g) / len(g))
        for grp in groups[:5]:
            grp.sort(key=lambda x: x["minute"])
            valleys.append({
                "t0": grp[0]["minute"] * 60.0,
                "span": len(grp),
                "avg": sum(x["avg_score"] for x in grp) / len(grp),
                "distracted_s": sum(x.get("distracted_s", 0.0) for x in grp),
            })
        valleys.sort(key=lambda v: v["t0"])

    def _chapter_at(t_sec):
        hit = None
        for ch in chapters:
            if ch.get("t", 0.0) <= t_sec:
                hit = ch
            else:
                break
        return hit

    if valleys:
        rows = []
        for v in valleys:
            ch = _chapter_at(v["t0"])
            if ch is None:
                course = "未打点（课程位置未知）"
            else:
                course = f'《{svg.esc(ch["title"])}》'
                if ch.get("course_pos") is not None:
                    est = ch["course_pos"] + (v["t0"] - ch["t"])
                    course += f'（视频约 {svg.fmt_mmss(est)}）'
            if v["avg"] < 50:
                sug = "可能疲劳：建议休息 5 分钟后回看该片段"
            elif v["distracted_s"] >= 20:
                sug = "分心较集中：回看后做题巩固"
            else:
                sug = "建议回看该片段"
            span_txt = (f'{svg.fmt_mmss(v["t0"])} - {svg.fmt_mmss(v["t0"] + v["span"] * 60)}'
                        if v["span"] > 1 else svg.fmt_mmss(v["t0"]))
            rows.append(
                f'<tr><td>{span_txt}</td><td>{v["span"]} 分钟</td>'
                f'<td>{v["avg"]:.1f}</td><td>{v["distracted_s"]:.0f}s</td>'
                f"<td>{course}</td><td>{sug}</td></tr>")
        table = (
            "<table><thead><tr><th>低谷时段</th><th>持续</th><th>平均注意力</th>"
            "<th>分心时长</th><th>对应课程内容</th><th>建议</th></tr></thead>"
            f'<tbody>{"".join(rows)}</tbody></table>')
    else:
        table = '<p class="empty">本次会话未检测到明显注意力低谷（各分钟均分高于阈值）。</p>'

    hint = ""
    if not chapters:
        hint = ('<p class="empty">尚未打点课程章节：在 <a href="/embed">/embed</a> '
                '嵌入示例播放时点击「打点本章」，即可把课程内容与注意力曲线对齐。</p>')

    return f"""
    <section class="card wide">
      <h2>课程低谷定位（注意力低谷 → 课程内容）</h2>
      {marks_html}
      {table}
      {hint}
    </section>
    """


def _evaluation_section(ev):
    """报告页的「AI 学习评价」板块：总分 + 六维 + 亮点/待改进/下一步。"""
    if not ev:
        return ""
    dims = "".join(
        f'<div class="ev-dim"><span class="ev-dname">{svg.esc(d.get("label") or d.get("key"))}</span>'
        f'<span class="ev-dbar"><i style="width:{max(0.0, min(100.0, float(d.get("score") or 0))):.1f}%"></i></span>'
        f'<span class="ev-dval">{float(d.get("score") or 0):.1f}</span>'
        f'<span class="ev-ddetail">{svg.esc(d.get("detail") or "")}</span></div>'
        for d in (ev.get("dimensions") or []))

    def _ul(items):
        lis = "".join(f"<li>{svg.esc(i)}</li>" for i in (items or [])) or "<li>—</li>"
        return f"<ul>{lis}</ul>"

    total = float(ev.get("total_score") or 0)
    is_llm = ev.get("engine") == "llm"
    src = "大模型智能体评价（按需取数）" if is_llm else "离线规则引擎评价"
    summary = ev.get("summary") or ""
    return f"""
    <section class="card wide ev-card">
      <h2>AI 学习评价</h2>
      <div class="ev-head">
        <div class="ev-score"><span class="ev-total">{total:.1f}</span><small>分</small></div>
        <div class="ev-meta">
          <span class="ev-grade">{svg.esc(ev.get("grade_label") or "")}</span>
          <p class="overview">{svg.esc(ev.get("headline") or "")}</p>
          {f'<p class="ev-summary">{svg.esc(summary)}</p>' if summary else ''}
          <p class="hint">评价来源：{src} · 维度分数由可复现的规则口径给出</p>
        </div>
      </div>
      <div class="ev-dims">{dims}</div>
      <div class="ev-notes">
        <div class="ev-note"><h3>亮点</h3>{_ul(ev.get('highlights'))}</div>
        <div class="ev-note"><h3>待改进</h3>{_ul(ev.get('issues'))}</div>
        <div class="ev-note"><h3>下一步动作</h3>{_ul(ev.get('actions'))}</div>
      </div>
    </section>
    """


def build_report(session, prev=None, chapters=None, evaluation=None):
    """session: dict(id, started_at, ended_at, duration, mode, summary)；prev 为上一次会话（对比用）。

    evaluation: 可选的 AI 学习评价 dict（backend/evaluation.py 生成），有则在报告顶部展示。
    """
    raw_summary = session.get("summary")
    s = raw_summary if isinstance(raw_summary, dict) else {}
    sid = session.get("id", "-")
    mode = "演示模式" if session.get("mode") == "demo" else "摄像头模式"
    started = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(session.get("started_at") or time.time()))
    generated = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
    dur = s.get("duration", 0.0) or 0.0

    # 数据充分性门禁：summary 缺失/损坏、显式 empty、或 avg_score 为 None 一律
    # 走「数据不足」早退——否则下面 KPI 全用 .get(k, 0) 兜 0，会把空会话或
    # 落库失败的会话渲染成「平均注意力 0.0 分」的假报告（v1.7.4 回归旁路）。
    if not s or s.get("empty") or s.get("avg_score") is None:
        return _wrap_html(
            sid, started, mode,
            f'<p class="empty">该会话数据不足（时长 {dur:.0f} 秒），无法生成分析。请重新进行一次较长的学习会话。</p>',
            generated,
        )

    # 门禁通过后再做字段级 None 归一化（防旧版本/损坏 summary 在渲染链炸 TypeError）
    s = _sanitize_summary(s)

    events = s.get("events", [])
    recs = build_recommendations(s)

    # ---- KPI ----
    focus_ratio = s.get("focus_ratio", 0.0)
    pom = s.get("pomodoro") or {}
    goal = s.get("goal")
    low_ratio = s.get("low_light_ratio", 0.0)
    goal_val, goal_sub, goal_tone = "未设置", "开始会话时可设定目标", "normal"
    if goal:
        goal_val = f'{goal.get("ratio", 0) * 100:.0f}%'
        goal_sub = f'专注 {goal.get("achieved_s", 0) / 60:.0f}/{goal.get("target_s", 0) / 60:.0f} 分钟'
        goal_tone = "good" if goal.get("reached") else "warn"
    pom_val = f'{pom.get("done", 0)}' if pom.get("used") else "--"
    kpis = "".join([
        _kpi_card("平均注意力", f'{s.get("avg_score", 0):.1f}', "满分 100", "primary"),
        _kpi_card("专注时长占比", f'{focus_ratio * 100:.0f}%',
                  f'共 {svg.fmt_dur(s.get("state_time", {}).get("focused", 0))}',
                  "good" if focus_ratio >= 0.4 else "warn"),
        _kpi_card("最长连续专注", svg.fmt_dur(s.get("longest_focus_s", 0)),
                  f'共 {s.get("segment_count", 0)} 段专注片段'),
        _kpi_card("分心事件", f'{s.get("distracted_events", 0)}', "次",
                  "warn" if s.get("distracted_events", 0) >= 8 else "normal"),
        _kpi_card("平均眨眼频率", f'{s.get("blink_rate_avg", 0):.1f}', "次/分 · 正常 12-20",
                  "normal" if 10 <= s.get("blink_rate_avg", 0) <= 24 else "warn"),
        _kpi_card("平均闭眼占比", f'{s.get("perclos_avg", 0) * 100:.0f}%', "PERCLOS",
                  "alert" if s.get("perclos_avg", 0) >= 0.2 else "normal"),
        _kpi_card("打哈欠次数", f'{s.get("yawn_count", 0)}', "次",
                  "warn" if s.get("yawn_count", 0) >= 4 else "normal"),
        _kpi_card("当前会话时长", svg.fmt_dur(dur), f'{s.get("records_count", 0)} 条采样 · {mode}'),
        _kpi_card("番茄钟完成", pom_val, "个专注周期" if pom.get("used") else "未启用番茄钟",
                  "good" if pom.get("done", 0) >= 2 else "normal"),
        _kpi_card("学习目标达成", goal_val, goal_sub, goal_tone),
        _kpi_card("平均环境亮度", f'{s.get("brightness_avg", 0):.0f}', "0-255 · 阈值 55",
                  "warn" if low_ratio >= 0.25 else "normal"),
        _kpi_card("他人干扰", f'{s.get("extra_face_events", 0)}', "次",
                  "warn" if s.get("extra_face_events", 0) > 0 else "normal"),
        _kpi_card("困惑提醒", f'{s.get("confused_events", 0)}', "次 · 表情识别（blendshapes）",
                  "warn" if s.get("confused_events", 0) >= 3 else "normal"),
        _kpi_card("分心预警", f'{s.get("risk_events", 0)}', "次 · 提前 15 秒预测",
                  "warn" if s.get("risk_events", 0) >= 3 else "normal"),
        _kpi_card("键鼠活跃度", f'{s.get("input_rate_avg", 0):.0f}', "次/分 · 行为融合",
                  "normal"),
    ])
    desk = s.get("desktop") or {}
    if desk:
        fun_min = desk.get("fun_time", 0.0) / 60.0
        kpis += _kpi_card("娱乐应用时长", f"{fun_min:.0f}", "分钟 · 桌面活动监控",
                          "warn" if fun_min >= 5 else "normal")

    # ---- 趋势描述 ----
    # 少于 2 个分钟桶时 timeseries 给的 slope=0.0 只是「样本不足」，不是「测得平稳」，
    # 不能输出「保持平稳」误导；此时趋势不可用，文案与括号数值一并省略。
    slope = s.get("trend_slope", 0.0)
    trend_available = len(s.get("per_minute") or []) >= 2
    if not trend_available:
        trend_txt = "采样时长不足，趋势暂不可用"
    elif slope > 3:
        trend_txt = "整体呈上升趋势"
    elif slope < -3:
        trend_txt = "整体呈下降趋势"
    else:
        trend_txt = "整体保持平稳"
    extra_bits = []
    if pom.get("used") and s.get("break_time", 0) > 0:
        extra_bits.append(
            f'番茄钟：专注阶段 {svg.fmt_dur(s.get("study_time", dur))}、休息 {svg.fmt_dur(s.get("break_time", 0))}')
    if desk:
        study_desk_s = (desk.get("category_time") or {}).get("study", 0.0)
        extra_bits.append(
            f'桌面应用：学习类 {svg.fmt_dur(study_desk_s)}、娱乐类 {svg.fmt_dur(desk.get("fun_time", 0.0))}')
    expr_time = s.get("expression_time") or {}
    if expr_time:
        k, v = max(expr_time.items(), key=lambda kv: kv[1])
        label = {"neutral": "中性", "thinking": "思考", "confused": "困惑",
                 "bored": "无聊", "happy": "愉悦"}.get(k, k)
        extra_bits.append(f'表情以「{label}」为主（{svg.fmt_dur(v)}）')
    if prev is not None:
        p_avg = (prev.get("summary") or {}).get("avg_score")
        if p_avg is not None:
            delta = s.get("avg_score", 0.0) - p_avg
            word = "提升" if delta >= 0 else "下降"
            extra_bits.append(f'与上一次会话（{p_avg:.1f} 分）相比，平均注意力{word}了 <b>{abs(delta):.1f}</b> 分')
    extra_txt = ("　" + "；".join(extra_bits) + "。") if extra_bits else ""

    slope_txt = f'（约 {slope:+.1f} 分/分钟）' if trend_available else ''
    overview = (
        f'本次会话共 <b>{svg.fmt_dur(dur)}</b>，平均注意力 <b>{s.get("avg_score", 0):.1f}</b> 分，'
        f'中位数 {s.get("p50_score", 0):.1f} 分，最高 {s.get("max_score", 0):.1f} 分。'
        f'专注 {svg.fmt_dur(s.get("state_time", {}).get("focused", 0))}、'
        f'一般 {svg.fmt_dur(s.get("state_time", {}).get("normal", 0))}、'
        f'分心 {svg.fmt_dur(s.get("state_time", {}).get("distracted", 0))}、'
        f'疲劳 {svg.fmt_dur(s.get("state_time", {}).get("fatigued", 0))}、'
        f'离开 {svg.fmt_dur(s.get("state_time", {}).get("away", 0))}。{trend_txt}{slope_txt}'
        f'。看屏率 {s.get("on_screen_ratio", 0) * 100:.0f}%。{extra_txt}'
    )

    # ---- 智能建议 ----
    tone_icon = {"ok": "✓", "warn": "!", "alert": "▲", "info": "·"}
    rec_html = "".join(
        f'<li class="{tone}"><span class="dot">{tone_icon.get(tone, "·")}</span>{svg.esc(msg)}</li>'
        for tone, msg in recs
    )

    # ---- 图表 ----
    chapters = chapters or []
    charts = f"""
    <section class="card wide">
      <h2>注意力曲线（状态色带）</h2>
      {svg.attention_curve(s.get("curve", []), dur, chapters)}
    </section>
    <section class="card">
      <h2>状态时间分布</h2>
      {svg.state_donut(s.get("state_time", {}))}
    </section>
    <section class="card">
      <h2>多模态能力雷达</h2>
      {svg.components_radar(s.get("component_avgs", {}))}
    </section>
    <section class="card wide">
      <h2>每分钟注意力 / 分心分布</h2>
      {svg.per_minute_bars(s.get("per_minute", []))}
    </section>
    <section class="card wide">
      <h2>眨眼频率与 PERCLOS（疲劳指标）</h2>
      {svg.blink_perclos_chart(s.get("per_minute", []))}
    </section>
    <section class="card">
      <h2>头部姿态分布（颜色=当期分数）</h2>
      {svg.pose_scatter(s.get("scatter", []))}
    </section>
    <section class="card">
      <h2>视线方位分布</h2>
      {svg.gaze_donut(s.get("gaze_zones", {}), note="低头向下含阅读/记笔记姿态（已按阅读姿态识别减罚）")}
    </section>
    <section class="card wide">
      <h2>环境光线曲线</h2>
      {svg.brightness_chart(s.get("per_minute", []))}
    </section>
    {_desktop_section(desk)}
    """

    # ---- 专注片段表 ----
    segs = s.get("segments", [])
    if segs:
        rows = "".join(
            f'<tr><td>{svg.fmt_mmss(x["start"])}</td><td>{svg.fmt_mmss(x["end"])}</td>'
            f'<td>{x["duration"]:.0f}s</td><td>{x["avg_score"]:.1f}</td></tr>'
            for x in segs[:40]
        )
        seg_table = (
            '<table><thead><tr><th>开始</th><th>结束</th><th>时长</th><th>平均分</th></tr></thead>'
            f"<tbody>{rows}</tbody></table>"
        )
    else:
        seg_table = '<p class="empty">本次会话未形成完整专注片段（≥10 秒）。</p>'

    # ---- 事件表 ----
    level_label = {"ok": "专注", "warn": "提示", "alert": "警示", "info": "信息"}
    if events:
        rows = "".join(
            f'<tr class="lv-{e.get("level", "info")}">'
            f'<td>{svg.fmt_mmss(e.get("t", 0))}</td>'
            f'<td>{level_label.get(e.get("level", "info"), "信息")}</td>'
            f'<td>{svg.esc(e.get("msg", ""))}</td></tr>'
            for e in events[:200]
        )
        ev_table = (
            '<table><thead><tr><th>时间</th><th>级别</th><th>事件</th></tr></thead>'
            f"<tbody>{rows}</tbody></table>"
        )
    else:
        ev_table = '<p class="empty">本次会话无事件记录。</p>'

    body = f"""
    <div class="kpis">{kpis}</div>

    {_coach_section(sid)}

    {_evaluation_section(evaluation)}

    <section class="card wide">
      <h2>综合评估</h2>
      <p class="overview">{overview}</p>
      <h3>智能学习建议</h3>
      <ul class="recs">{rec_html}</ul>
    </section>

    {charts}

    {_chapter_section(s, chapters, dur)}

    <section class="card wide">
      <h2>专注片段（≥10s 且均分 ≥65）</h2>
      {seg_table}
    </section>

    <section class="card wide">
      <h2>事件时间线</h2>
      {ev_table}
    </section>
    """
    return _wrap_html(sid, started, mode, body, generated)


def _wrap_html(sid, started, mode, body, generated):
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" href="/static/img/favicon.svg" type="image/svg+xml">
{pages.CSS_LINK}
<title>慧眸认知 · 学习状态报告 {svg.esc(sid)}</title>
<style>
   /* 全站令牌由 pages.css 统一提供（唯一权威来源）；此处只声明报告版式局部令牌，
      值全部引用全局语义令牌，随 html[data-theme] 自动切换，无需第二套覆盖。 */
   :root {{ --panel:var(--card-2); --panel-2:color-mix(in srgb, var(--accent) 16%, var(--card-2)); --text-2:var(--muted); --dim2:var(--dim); }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; background:var(--bg); color:var(--text);
         font-family:var(--font-sans); }}
  .page {{ max-width:1180px; margin:0 auto; padding:28px 20px 60px; }}
  header {{ display:flex; flex-wrap:wrap; align-items:baseline; gap:12px; margin-bottom:6px; }}
  header h1 {{ font-size:24px; margin:0; }}
  header .meta {{ color:var(--muted); font-size:13px; }}
  .badge {{ display:inline-block; padding:2px 10px; border-radius:var(--r-pill); font-size:12px;
            border:1px solid var(--line); color:var(--accent); }}
  .kpis {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(150px,1fr)); gap:12px;
           margin:18px 0; }}
  .kpi {{ background:linear-gradient(180deg,var(--card),var(--card-2)); border:1px solid var(--line); border-radius:var(--radius); padding:var(--sp-4) var(--sp-5); }}
  .kpi-value {{ font-size:26px; font-weight:700; color:var(--accent); }}
  .kpi.primary .kpi-value {{ color:var(--accent-2); }}
  .kpi.good .kpi-value {{ color:var(--ok); }}
  .kpi.warn .kpi-value {{ color:var(--warn); }}
  .kpi.alert .kpi-value {{ color:var(--alert); }}
  .kpi-label {{ color:var(--muted); font-size:13px; margin-top:2px; }}
  .kpi-sub {{ color:var(--dim2); font-size:12px; margin-top:4px; }}
  .grid, .page > section {{ margin-top:16px; }}
  .card {{ background:linear-gradient(180deg,var(--card),var(--card-2)); border:1px solid var(--line); border-radius:var(--radius);
           padding:var(--sp-4) var(--sp-5); overflow-x:auto; }}
  .page {{ display:block; }}
  .card h2 {{ font-size:16px; margin:0 0 10px; color:var(--text); }}
  .card h3 {{ font-size:14px; margin:18px 0 8px; }}
  .overview {{ color:var(--text-2); line-height:1.9; font-size:14px; margin:0; }}
  ul.recs {{ list-style:none; margin:0; padding:0; }}
  ul.recs li {{ display:flex; gap:10px; padding:9px 12px; margin:6px 0; border-radius:var(--radius-sm);
                background:var(--panel); border-left:3px solid var(--muted); font-size:14px;
                color:var(--text-2); line-height:1.7; }}
  ul.recs li.ok {{ border-color:var(--ok); }}
  ul.recs li.warn {{ border-color:var(--warn); }}
  ul.recs li.alert {{ border-color:var(--alert); }}
  ul.recs li.info {{ border-color:var(--info); }}
  .dot {{ flex:0 0 18px; color:var(--muted); }}
  ul.recs li.ok .dot {{ color:var(--ok); }}
  ul.recs li.warn .dot {{ color:var(--warn); }}
  ul.recs li.alert .dot {{ color:var(--alert); }}
  table {{ width:100%; border-collapse:collapse; font-size:13px; }}
  th, td {{ text-align:left; padding:8px 10px; border-bottom:1px solid var(--line); }}
  th {{ color:var(--muted); font-weight:500; }}
  tr.lv-warn td:nth-child(2) {{ color:var(--warn); }}
  tr.lv-alert td:nth-child(2) {{ color:var(--alert); }}
  tr.lv-ok td:nth-child(2) {{ color:var(--ok); }}
  .empty {{ color:var(--muted); }}
  /* ---- AI 学习评价板块 ---- */
  .ev-head {{ display:flex; gap:18px; align-items:center; margin-bottom:14px; }}
  .ev-score {{ display:flex; align-items:baseline; gap:2px; flex:0 0 auto; }}
  .ev-total {{ font-size:38px; font-weight:800; color:var(--accent-2); }}
  .ev-score small {{ font-size:12px; color:var(--muted); }}
  .ev-meta {{ min-width:0; }}
  .ev-grade {{ display:inline-block; font-size:var(--fs-sm); font-weight:700; padding:2px 11px;
    border-radius:var(--r-pill); color:var(--on-accent); background:var(--grad-info);
    margin-bottom:6px; }}
  .ev-summary {{ color:var(--text-2); font-size:var(--fs-base); line-height:1.85; margin:6px 0 0; }}
  .hint {{ color:var(--dim2); font-size:12px; margin:6px 0 0; }}
  .ev-dims {{ display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:8px 20px; }}
  .ev-dim {{ display:grid; grid-template-columns:70px 1fr 44px; align-items:center; gap:10px; }}
  .ev-dname {{ font-size:13px; color:var(--text-2); }}
  .ev-dbar {{ height:8px; border-radius:5px; background:var(--panel); border:1px solid var(--line); overflow:hidden; }}
  .ev-dbar i {{ display:block; height:100%; border-radius:5px;
    background:var(--grad-ok); }}
  .ev-dval {{ font-size:13px; text-align:right; }}
  .ev-ddetail {{ grid-column:1/-1; font-size:11.5px; color:var(--dim2); margin:-2px 0 4px 80px; }}
  .ev-notes {{ display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:12px; margin-top:16px; }}
  .ev-note {{ background:var(--panel); border:1px solid var(--line); border-radius:var(--r-md); padding:11px 13px; }}
  .ev-note h3 {{ margin:0 0 6px; font-size:13px; color:var(--muted); }}
  .ev-note ul {{ margin:0; padding-left:17px; }}
  .ev-note li {{ font-size:13px; color:var(--text-2); line-height:1.75; margin-bottom:3px; }}
  @media (max-width:760px) {{ .ev-dims, .ev-notes {{ grid-template-columns:1fr; }} }}
  #coach-msgs {{ display:flex; flex-direction:column; gap:8px; margin:10px 0 2px; }}
  .coach-msg {{ max-width:88%; padding:10px 12px; border-radius:var(--r-md); font-size:14px;
               line-height:1.8; white-space:pre-wrap; word-break:break-word; }}
  .coach-msg.user {{ align-self:flex-end; background:var(--panel-2); }}
  .coach-msg.bot {{ align-self:flex-start; background:var(--panel); border:1px solid var(--line); }}
  .coach-msg.pending {{ color:var(--muted); }}
  .coach-msg .src {{ display:block; color:var(--dim2); font-size:12px; margin-top:6px; }}
  .coach-row {{ display:flex; gap:8px; margin-top:10px; }}
  #coach-input {{ flex:1; background:var(--panel); border:1px solid var(--line); color:var(--text);
                 border-radius:var(--radius-sm); padding:10px 12px; font-size:14px; outline:none; }}
  #coach-input:focus {{ border-color:var(--accent); }}
  #coach-send {{ background:var(--accent); color:var(--on-accent); border:none; border-radius:var(--radius-sm);
                padding:10px 20px; font-size:14px; cursor:pointer; }}
  #coach-send:disabled {{ opacity:.6; cursor:default; }}
  .coach-chips {{ margin-top:10px; display:flex; gap:8px; flex-wrap:wrap; }}
  .coach-chips button {{ background:var(--panel); color:var(--info); border:1px solid var(--line);
                        border-radius:var(--r-pill); padding:6px 12px; font-size:13px; cursor:pointer; }}
  .coach-chips button:hover {{ border-color:var(--accent); }}
  .marks-line {{ color:var(--text-2); font-size:13px; line-height:2.1; margin:0 0 8px; }}
  .mark-chip {{ display:inline-block; padding:1px 10px; border-radius:var(--r-pill); margin:2px 6px 2px 0;
               border:1px solid color-mix(in srgb, var(--warn) 33%, transparent); color:var(--warn); font-size:var(--fs-sm); }}
  footer {{ margin-top:34px; color:var(--dim2); font-size:12px; line-height:1.9;
            border-top:1px solid var(--line); padding-top:14px; }}
  .report-head-row {{ display:flex; justify-content:space-between; align-items:flex-start; gap:14px; flex-wrap:wrap; }}
  .report-actions {{ display:flex; gap:8px; flex:none; }}
  .ract {{ display:inline-block; padding:7px 14px; border-radius:var(--radius-sm); font-size:var(--fs-sm);
           border:1px solid var(--line); color:var(--text); background:var(--panel); }}
  .ract:hover {{ border-color:var(--accent); text-decoration:none; }}
  svg .svg-g {{ fill:var(--cv-grid); stroke:var(--cv-grid); }}
  svg .svg-t {{ fill:var(--cv-text); }}
  svg .svg-ts {{ fill:var(--cv-ts); }}
  svg .svg-a {{ fill:var(--accent-2); stroke:var(--accent-2); stop-color:var(--accent-2); }}
  svg .svg-warn {{ fill:var(--warn); stroke:var(--warn); }}
  a {{ color:var(--accent); }}
</style>
{pages.THEME_BOOT}
</head>
<body>
{pages.topbar("reports")}
<div class="page">
  <header>
    <div class="report-head-row">
      <div>
        <h1>慧眸认知 · 学习状态分析报告</h1>
        <span class="badge">{svg.esc(mode)}</span>
        <div class="meta">会话编号 {svg.esc(sid)} · 开始于 {svg.esc(started)} · 生成于 {svg.esc(generated)}</div>
      </div>
      <div class="report-actions">
        <a class="ract" href="/api/session/{svg.esc(sid)}/export.csv">导出 CSV</a>
        <a class="ract" href="/reports">返回列表</a>
      </div>
    </div>
  </header>
  {body}
  <footer>
    数据隐私：所有视频帧分析均在本地完成，仅保存数值化指标，不保存原始画面。<br>
    指标说明：注意力分数 = [视线聚焦(34%) + 头部朝向(18%) + 姿态稳定(14%) + 清醒程度(11%) + 键鼠投入(8%) + 表情状态(5%) + 身体姿态(10%)] × 视线门控 × 干扰折扣，1.2 秒指数平滑；PERCLOS 为 60 秒窗口内闭眼时间占比；<br>
    阅读姿态识别：向下注视 12° 内免罚（看资料/记笔记）；他人干扰：检测到第二张人脸时注意力按 0.72 折扣并提示；环境光线：画面平均亮度低于 55/255 持续 5 秒触发护眼提醒。<br>
    表情识别：基于 MediaPipe Blendshapes 的皱眉/抿嘴/嘴角/眯眼等系数计算困惑、无聊与微笑强度；分心预测：基于最近 30 秒多模态特征的无依赖逻辑回归模型，提前 15 秒预警注意力下滑。<br>
    桌面活动监控：仅读取前台窗口标题与应用名并做分类统计（本机完成，不截屏、不上传）；娱乐应用持续 15 秒触发提醒；键鼠活跃度仅统计操作频次，不记录任何按键内容。<br>
    隐私保护：支持一键打码模式（人脸模糊/骨架化），画面打码不影响指标计算；所有数据本机处理，不留存原始画面。<br>
    慧眸认知 v{pages.VERSION} · 基于视觉注意力估计与多模态行为分析的智能学习状态感知系统 ·
    <a href="/">返回仪表盘</a> · <a href="/reports">历史报告</a> · <a href="/analytics">学习画像</a> · <a href="/weekly">注意力周报</a> · <a href="/model">模型卡片</a> · <a href="/group">学习小组</a> · <a href="/classroom">课堂模式</a> · <a href="/screen">数据大屏</a> · <a href="/m">家长端</a>
  </footer>
</div>
</body>
</html>"""
