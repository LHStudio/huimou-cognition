# -*- coding: utf-8 -*-
"""注意力周报：近 7 天 vs 上一周对比，亮点/建议 + 可分享页面。

数据复用 analytics.overview（跨会话 summary 聚合），无需明细记录。
"""
import time

from backend import pages
from backend.report import svg_charts as svg


def _agg_days(days):
    """[(avg_score*minutes) 加权平均, 总分钟, 总专注分钟, 学习天数]"""
    mins = sum(d.get("minutes", 0.0) for d in days)
    focus = sum(d.get("focus_minutes", 0.0) for d in days)
    score_sec = sum((d.get("avg_score") or 0.0) * d.get("minutes", 0.0)
                    for d in days if d.get("avg_score") is not None)
    score_min = sum(d.get("minutes", 0.0) for d in days if d.get("avg_score") is not None)
    active_days = sum(1 for d in days if d.get("minutes", 0.0) >= 1.0)
    return {
        "minutes": round(mins, 1),
        "focus_minutes": round(focus, 1),
        "active_days": active_days,
        "avg_score": round(score_sec / score_min, 1) if score_min > 0 else None,
    }


def _streak(days, min_focus=10.0):
    """截至今天（或昨天）连续学习天数（单日专注 ≥ min_focus 分钟）。"""
    seq = list(days)
    if seq and seq[-1].get("focus_minutes", 0.0) < min_focus:
        seq = seq[:-1]
    n = 0
    for d in reversed(seq):
        if d.get("focus_minutes", 0.0) >= min_focus:
            n += 1
        else:
            break
    return n


def _agg_states(days):
    """按日聚合各状态时长（秒）——周报「状态分布」环图用。"""
    out = {"focused": 0.0, "normal": 0.0, "distracted": 0.0, "fatigued": 0.0, "away": 0.0}
    for d in days:
        for k, v in (d.get("state") or {}).items():
            try:
                out[k] = out.get(k, 0.0) + float(v or 0.0)
            except (TypeError, ValueError):
                pass
    return out


def build_weekly(store, now=None):
    """返回周报数据（本周 7 天 + 上周 7 天对比 + 亮点与建议）。"""
    from backend import analytics

    now = now or time.time()
    cur14 = analytics.overview(store, days=14, now=now)
    daily14 = cur14.get("daily") or []
    this_week = daily14[-7:]
    prev_week = daily14[:-7]

    wk = _agg_days(this_week)
    pv = _agg_days(prev_week)

    valid = [d for d in this_week if d.get("avg_score") is not None and d.get("minutes", 0) >= 1]
    best_day = max(valid, key=lambda d: d["avg_score"], default=None)
    most_focus = max(this_week, key=lambda d: d.get("focus_minutes", 0.0), default=None)
    if most_focus is not None and most_focus.get("focus_minutes", 0.0) <= 0:
        most_focus = None
    streak = _streak(this_week)

    best_hour = (cur14.get("totals") or {}).get("best_hour")
    hourly = cur14.get("hourly") or []
    this_state = _agg_states(this_week)
    prev_state = _agg_states(prev_week)

    def _state_ratio(st, key):
        total = sum(st.values()) or 1.0
        return st.get(key, 0.0) / total

    # 分心占比对比（较上周变化，写进总结句）
    dr_now = _state_ratio(this_state, "distracted")
    dr_prev = _state_ratio(prev_state, "distracted")
    state_delta = None
    if sum(prev_state.values()) > 60.0:
        state_delta = round((dr_now - dr_prev) * 100.0, 1)

    # ---- 周报正文（数据驱动的一句话总结）----
    def _pct(cur_v, prev_v):
        if not prev_v:
            return None
        return round((cur_v - prev_v) / prev_v * 100.0, 0)

    sentence = (
        f'本周学习 <b>{wk["minutes"]:.0f}</b> 分钟（专注 {wk["focus_minutes"]:.0f} 分钟），'
        f'共 <b>{wk["active_days"]}</b> 天有学习记录。'
    )
    if wk["avg_score"] is not None:
        avg_txt = f'平均注意力 <b>{wk["avg_score"]:.1f}</b> 分'
        if pv["avg_score"] is not None:
            d = round(wk["avg_score"] - pv["avg_score"], 1)
            avg_txt += f'（较上周{"提升" if d >= 0 else "下降"} {abs(d)} 分）'
        sentence += avg_txt + "。"
    sentences = [sentence]
    if best_day is not None:
        sentences.append(
            f'最佳表现：<b>{best_day["label"]}</b>（平均 {best_day["avg_score"]:.1f} 分，'
            f'{best_day["minutes"]:.0f} 分钟）。')
    if most_focus is not None:
        sentences.append(
            f'最投入的一天：<b>{most_focus["label"]}</b>（专注 {most_focus["focus_minutes"]:.0f} 分钟）。')
    if streak >= 2:
        sentences.append(f'已连续学习 <b>{streak}</b> 天，保持节奏！')
    if state_delta is not None and abs(state_delta) >= 1.0:
        sentences.append(
            f'分心时段占比{"下降" if state_delta < 0 else "上升"}了 '
            f'<b>{abs(state_delta):.0f}%</b>（现 {dr_now * 100:.0f}%）。')
    if pv["minutes"] > 0:
        pct = _pct(wk["minutes"], pv["minutes"])
        if pct is not None:
            sentences.append(f'学习时长较上周{"增加" if pct >= 0 else "减少"} <b>{abs(pct):.0f}%</b>。')

    # ---- 建议（可解释规则）----
    tips = []
    if wk["active_days"] <= 2:
        tips.append(("warn", "本周学习天数偏少，建议制定固定学习时段（如每天 19:30 开始）。"))
    if wk["avg_score"] is not None and wk["avg_score"] < 65:
        tips.append(("warn", "平均注意力低于 65 分：试试番茄钟（25+5），并减少手机干扰。"))
    elif wk["avg_score"] is not None and wk["avg_score"] >= 80:
        tips.append(("ok", "平均注意力 80+，状态很好，可以尝试延长单次学习时长。"))
    if wk["minutes"] > 0 and wk["focus_minutes"] / max(1.0, wk["minutes"]) < 0.4:
        tips.append(("warn", "专注时长占比偏低：把手机放到视线外，每 25 分钟后主动休息。"))
    if best_hour is not None:
        tips.append(("info", f"你在 {best_hour:02d}:00 前后注意力最好，重要任务可安排在这个时段。"))
    if not tips:
        tips.append(("ok", "本周表现平稳，继续保持当前节奏。"))
    hour_tip = (f"{best_hour:02d}:00 前后是你的黄金时段" if best_hour is not None else "暂未形成稳定时段规律")

    return {
        "ok": True,
        "generated_at": now,
        "week": wk,
        "prev": pv,
        "delta_minutes": round(wk["minutes"] - pv["minutes"], 1),
        "daily": this_week,
        "best_day": best_day,
        "most_focus_day": most_focus,
        "streak_days": streak,
        "best_hour": best_hour,
        "hour_tip": hour_tip,
        "sentences": sentences,
        "tips": tips,
        # ---- 状态分布 / 时段画像（新增板块）----
        "state": {"this": this_state, "prev": prev_state, "delta_pct": state_delta},
        "hourly": hourly,
        "prev_daily": prev_week,
    }


def build_weekly_html(payload):
    wk = payload.get("week") or {}
    pv = payload.get("prev") or {}
    gen = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(payload.get("generated_at") or time.time()))

    # 状态分布对比说明（分心占比较上周变化）
    st_block = payload.get("state") or {}
    st_this = st_block.get("this") or {}
    st_total = sum(st_this.values())
    dr_now = (st_this.get("distracted", 0.0) / st_total * 100.0) if st_total > 0 else 0.0
    st_delta = st_block.get("delta_pct")
    if st_delta is not None and abs(st_delta) >= 0.5:
        state_txt = ("分心时段占比%s %.0f%%（现 %.0f%%）"
                     % ("下降" if st_delta < 0 else "上升", abs(st_delta), dr_now))
    elif st_delta is not None:
        state_txt = "分心时段占比与上周基本持平（现 %.0f%%）" % dr_now
    else:
        state_txt = "上周暂无数据，无法对比"

    def kpi(label, value, sub="", tone="normal"):
        return (f'<div class="kpi {tone}"><div class="kpi-value">{value}</div>'
                f'<div class="kpi-label">{label}</div>'
                f'<div class="kpi-sub">{sub}</div></div>')

    def delta_sub(cur_v, prev_v, unit=""):
        if prev_v is None or cur_v is None:
            return "上周暂无数据"
        d = cur_v - prev_v
        word = "较上周 +" if d >= 0 else "较上周 "
        return f'{word}{d:.0f}{unit}' if abs(d) >= 0.05 else "与上周持平"

    kpis = "".join([
        kpi("本周学习时长", f'{wk.get("minutes", 0):.0f} 分',
            delta_sub(wk.get("minutes"), pv.get("minutes"), " 分"), "primary"),
        kpi("专注时长", f'{wk.get("focus_minutes", 0):.0f} 分',
            delta_sub(wk.get("focus_minutes"), pv.get("focus_minutes"), " 分")),
        kpi("平均注意力", f'{wk.get("avg_score") if wk.get("avg_score") is not None else "--"}',
            delta_sub(wk.get("avg_score"), pv.get("avg_score"), " 分"),
            "good" if (wk.get("avg_score") or 0) >= 75 else "normal"),
        kpi("学习天数", f'{wk.get("active_days", 0)} 天',
            f'连续学习 {payload.get("streak_days", 0)} 天'),
    ])

    sentences = "".join(f"<li>{s}</li>" for s in payload.get("sentences", []))
    tips = "".join(f'<li class="{tone}">{svg.esc(msg)}</li>'
                   for tone, msg in payload.get("tips", []))

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" href="/static/img/favicon.svg" type="image/svg+xml">
{pages.CSS_LINK}
<title>慧眸认知 · 注意力周报</title>
<style>
  :root {{ --bg:var(--bg); --card:var(--card); --line:var(--line); --text:var(--text);
           --muted:var(--muted); --accent:#22d3ee; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; background:var(--bg); color:var(--text);
         font-family:"Microsoft YaHei","PingFang SC",ui-sans-serif,system-ui,sans-serif; }}
  .page {{ max-width:1080px; margin:0 auto; padding:28px 20px 60px; }}
  header h1 {{ font-size:24px; margin:0; }}
  .meta {{ color:var(--muted); font-size:13px; margin-top:6px; }}
  .kpis {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(160px,1fr)); gap:12px;
           margin:18px 0; }}
  .kpi {{ background:var(--card); border:1px solid var(--line); border-radius:14px;
          padding:14px 16px; }}
  .kpi-value {{ font-size:26px; font-weight:700; color:var(--accent); }}
  .kpi.primary .kpi-value {{ color:var(--accent-2); }}
  .kpi.good .kpi-value {{ color:#22c55e; }}
  .kpi-label {{ color:var(--muted); font-size:13px; margin-top:2px; }}
  .kpi-sub {{ color:var(--dim); font-size:12px; margin-top:4px; }}
  .card {{ background:var(--card); border:1px solid var(--line); border-radius:16px;
           padding:18px 20px; margin-top:16px; overflow-x:auto; }}
  .card h2 {{ font-size:16px; margin:0 0 10px; }}
  ul.sum {{ margin:0; padding-left:20px; line-height:2.1; color:var(--text); font-size:14px; }}
  ul.sum b {{ color:var(--accent); }}
  ul.recs {{ list-style:none; margin:0; padding:0; }}
  ul.recs li {{ padding:9px 12px; margin:6px 0; border-radius:10px; background:var(--card-2);
               border-left:3px solid var(--muted); font-size:14px; color:var(--text); }}
  ul.recs li.ok {{ border-color:#22c55e; }}
  ul.recs li.warn {{ border-color:#f59e0b; }}
  ul.recs li.info {{ border-color:#38bdf8; }}
  a {{ color:var(--accent); }}
  footer {{ margin-top:30px; color:var(--dim); font-size:12px; line-height:1.9; }}
</style>
</head>
<body>
{pages.topbar("weekly")}
<div class="page">
  <header>
    <h1>注意力周报</h1>
    <div class="meta">近 7 天 vs 上一周 · 生成于 {gen} · {svg.esc(payload.get("hour_tip", ""))}</div>
  </header>

  <div class="kpis">{kpis}</div>

  <section class="card">
    <h2>本周总结</h2>
    <ul class="sum">{sentences}</ul>
  </section>

  <section class="card">
    <h2>每日注意力与专注分钟</h2>
    {svg.daily_bars(payload.get("daily") or [])}
  </section>

  <section class="card">
    <h2>本周 vs 上周（每日平均注意力）</h2>
    {svg.weekly_compare_bars(payload.get("daily") or [], payload.get("prev_daily") or [])}
  </section>

  <section class="card">
    <h2>状态分布（本周 · 专注/一般/分心/疲劳/离开）</h2>
    {svg.state_donut(st_this)}
    <p class="meta" style="margin-top:6px">{svg.esc(state_txt)}</p>
  </section>

  <section class="card">
    <h2>24 小时时段画像（找到你的黄金学习时段）</h2>
    {svg.hourly_bars(payload.get("hourly") or [])}
  </section>

  <section class="card">
    <h2>行动建议</h2>
    <ul class="recs">{tips}</ul>
  </section>

  <footer>
    数据说明：基于本机已完成的会话 summary 聚合（不包含画面数据）。
    慧眸认知 v{pages.VERSION} · <a href="/">返回仪表盘</a> · <a href="/analytics">学习画像</a> · <a href="/reports">历史报告</a> · <a href="/weekly">刷新周报</a>
  </footer>
</div>
</body>
</html>"""
