"""报告与数据域（报告列表/分析/模型卡片/周报/成就/通知）——由 backend/app.py create_app 拆出。

路由与模板语义与拆分前一致；共享资源经 AppContext 解构注入，
闭包捕获的变量名（cfg/store/manager/...）保持不变。"""

import asyncio
import time
from contextlib import suppress
from html import escape as _esc

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse

from backend import achievements as achievements_mod
from backend import analytics, pages
from backend.api._ctx import AppContext
from backend.report import generator
from backend.report import svg_charts as svg
from backend.report import weekly as weekly_mod


def _heatmap_svg(daily, cell=17, gap=4):
    """GitHub 风格日历热力图：颜色深浅=当日专注分钟数，纯 SVG。"""
    if not daily:
        return '<p class="hint">暂无数据</p>'
    try:
        import datetime as _dt
    except Exception:
        return ""
    dmap = {str(d.get("date")): d for d in daily if d.get("date")}
    if not dmap:
        return '<p class="hint">暂无数据</p>'
    first = _dt.date.fromisoformat(str(daily[0]["date"]))
    # 让第一列从周一开始（周=一~日）
    offset = first.weekday()
    start = first - _dt.timedelta(days=offset)
    last = _dt.date.fromisoformat(str(daily[-1]["date"]))
    n_weeks = ((last - start).days // 7) + 1
    pad_l = 30
    W = pad_l + n_weeks * (cell + gap) + 8
    H = cell + 4 + 7 * (cell + gap) + 26

    def color(v):
        if v <= 0:
            return "var(--line-soft)"
        if v < 15:
            return "rgba(34,211,238,.25)"
        if v < 40:
            return "rgba(34,211,238,.45)"
        if v < 80:
            return "rgba(34,211,238,.7)"
        return "#2dd4bf"

    cells = []
    for w in range(n_weeks):
        for r in range(7):
            day = start + _dt.timedelta(days=w * 7 + r)
            if day > last:
                continue
            d = dmap.get(day.isoformat())
            fm = float((d or {}).get("focus_minutes") or 0.0)
            sc = (d or {}).get("avg_score")
            tip = f"{day.isoformat()} · 专注 {fm:.0f} 分钟" + (f" · 均分 {sc}" if sc is not None else "")
            cells.append(
                f'<rect x="{pad_l + w * (cell + gap)}" y="{4 + r * (cell + gap)}" '
                f'width="{cell}" height="{cell}" rx="4" fill="{color(fm)}">'
                f'<title>{_esc(tip)}</title></rect>')
    wlabels = "".join(
        f'<text x="2" y="{4 + r * (cell + gap) + 12}" font-size="9.5" fill="var(--dim)">{t}</text>'
        for r, t in enumerate(["一", "二", "三", "四", "五", "六", "日"]))
    months = ""
    seen = set()
    for w in range(n_weeks):
        day = start + _dt.timedelta(days=w * 7)
        m = day.month
        if m not in seen:
            seen.add(m)
            months += (f'<text x="{pad_l + w * (cell + gap)}" y="{H - 6}" '
                       f'font-size="9.5" fill="var(--dim)">{m}月</text>')
    legend = ('<g>' + "".join(
        f'<rect x="{W - 150 + i * 22}" y="{H - 16}" width="13" height="13" rx="3" fill="{c}"/>'
        for i, c in enumerate(["var(--line-soft)", "rgba(34,211,238,.25)",
                               "rgba(34,211,238,.45)", "rgba(34,211,238,.7)", "#2dd4bf"])
    ) + f'<text x="{W - 160}" y="{H - 5}" font-size="9.5" fill="var(--dim)">专注</text></g>')
    return (f'<svg viewBox="0 0 {W} {H}" style="width:100%;height:auto;min-width:520px">'
            + wlabels + months + "".join(cells) + legend + "</svg>")
def _badges_html(ach):
    """成就徽章区块（游戏化：连续学习 / 深度专注 / 周目标）。"""
    if not ach or not ach.get("badges"):
        return ""
    cards = []
    for b in ach["badges"]:
        pct = int(round(float(b["progress"]) * 100))
        cls = "badge-card earned" if b["earned"] else "badge-card"
        cards.append(
            f'<div class="{cls}"><div class="bn">{"★ " if b["earned"] else ""}{b["name"]}</div>'
            f'<div class="bd">{b["desc"]}</div>'
            f'<div class="bproc"><i style="width:{pct}%"></i></div>'
            f'<div class="bs">{b["value"]:g} / {b["target"]:g} {b["unit"]}</div></div>')
    week = ach.get("week") or {}
    return (
        '<section class="card"><h2>成就徽章 · 已解锁 %d / %d · 连续学习 %d 天 · '
        '本周专注 %.0f / %.0f 分钟</h2><div class="badges">%s</div></section>'
        % (ach["earned"], ach["total"], ach["streak_days"],
           float(week.get("focus_minutes") or 0.0), float(week.get("goal_minutes") or 0.0),
           "".join(cards)))
def _analytics_tip(data):
    totals = data.get("totals") or {}
    daily = data.get("daily") or []
    if not totals.get("sessions"):
        return "还没有已完成的会话。回到仪表盘点击「开始会话」，积累几段学习记录后，这里会显示你的专注趋势与黄金时段。"
    tips = []
    if totals.get("best_hour") is not None:
        tips.append("你的最佳学习时段约在 <b>%02d:00 - %02d:00</b>，可以把最难的任务安排在这个区间。"
                    % (totals["best_hour"], totals["best_hour"] + 1))
    active_days = sum(1 for d in daily if d.get("sessions"))
    tips.append("最近 7 天有 <b>%d 天</b>进行过专注学习。" % active_days)
    fm = totals.get("focus_minutes") or 0.0
    if fm >= 600:
        tips.append("累计专注 %.1f 小时，保持节奏！" % (fm / 60.0))
    else:
        tips.append("累计专注 %.0f 分钟，坚持每日积累效果更佳。" % fm)
    return " ".join(tips)


def _analytics_html(data, ach=None, days=7):
    """跨会话学习画像页面（服务端渲染，复用 SVG 图表库）。"""
    today = data.get("today") or {}
    totals = data.get("totals") or {}
    daily = data.get("daily") or []
    hourly = data.get("hourly") or []

    def fmt_min(v):
        v = float(v or 0.0)
        if v < 60:
            return f"{v:.0f} 分钟"
        return f"{v / 60.0:.1f} 小时"

    best_hour = totals.get("best_hour")
    best_txt = f"{best_hour:02d}:00 - {best_hour + 1:02d}:00" if best_hour is not None else "数据不足"

    # 近 7 天状态分布（秒）→ 环图
    state7 = {"focused": 0.0, "normal": 0.0, "distracted": 0.0, "fatigued": 0.0, "away": 0.0}
    for d in daily:
        for k, v in (d.get("state") or {}).items():
            with suppress(TypeError, ValueError):
                state7[k] = state7.get(k, 0.0) + float(v or 0.0)
    total_state_s = sum(state7.values())
    distract_pct = (state7.get("distracted", 0.0) / total_state_s * 100.0) if total_state_s > 0 else None

    # 工作日 vs 周末（按日期求星期，分钟加权平均分）
    wd = {"minutes": 0.0, "focus": 0.0, "score_sum": 0.0, "days": 0}
    we = {"minutes": 0.0, "focus": 0.0, "score_sum": 0.0, "days": 0}
    for d in daily:
        try:
            wday = time.strptime(str(d.get("date") or ""), "%Y-%m-%d").tm_wday
        except (TypeError, ValueError):
            continue
        grp = we if wday >= 5 else wd
        mins = float(d.get("minutes") or 0.0)
        grp["minutes"] += mins
        grp["focus"] += float(d.get("focus_minutes") or 0.0)
        if d.get("avg_score") is not None and mins >= 1.0:
            grp["score_sum"] += float(d["avg_score"]) * mins
            grp["days"] += 1

    def _grp_txt(g, name):
        if g["minutes"] <= 0:
            return (f'<div class="wcol"><b>{name}</b><span class="wv">暂无数据</span>'
                    f'<span class="wl">在学 0 分钟</span></div>')
        avg = g["score_sum"] / g["minutes"] if g["minutes"] > 0 else None
        avg_txt = ("%.1f" % avg) if avg is not None else "--"
        return (f'<div class="wcol"><b>{name}</b>'
                f'<span class="wv">{fmt_min(g["focus"])}</span>'
                f'<span class="wl">专注时长 · {g["minutes"]:.0f} 分钟在学</span>'
                f'<span class="wl">平均注意力 {avg_txt} 分</span></div>')

    max_focus_day = max(daily, key=lambda d: float(d.get("focus_minutes") or 0.0), default=None)
    longest_day_txt = "--"
    if max_focus_day and float(max_focus_day.get("focus_minutes") or 0.0) > 0:
        longest_day_txt = f'{max_focus_day.get("label", "")} · {fmt_min(max_focus_day["focus_minutes"])}'

    kpis = "".join([
        f'<div class="kpi"><div class="value accent">{fmt_min(today.get("focus_minutes"))}</div>'
        f'<div class="label">今日专注时长</div><div class="foot">{today.get("sessions", 0)} 个会话</div></div>',
        f'<div class="kpi"><div class="value accent">{fmt_min(totals.get("focus_minutes"))}</div>'
        f'<div class="label">累计专注时长</div><div class="foot">共 {totals.get("sessions", 0)} 个会话</div></div>',
        f'<div class="kpi"><div class="value">{totals.get("avg_score") if totals.get("avg_score") is not None else "--"}</div>'
        f'<div class="label">历史平均注意力</div><div class="foot">满分 100 · 全量统计</div></div>',
        f'<div class="kpi"><div class="value" style="font-size:19px">{best_txt}</div>'
        f'<div class="label">最佳学习时段</div><div class="foot">'
        + (f'平均 {totals.get("best_hour_score"):.1f} 分' if best_hour is not None else "继续积累会话") +
        "</div></div>",
        f'<div class="kpi"><div class="value">{("%.0f%%" % distract_pct) if distract_pct is not None else "--"}</div>'
        f'<div class="label">分心时间占比</div><div class="foot">近 7 天 · 越低越好</div></div>',
        f'<div class="kpi"><div class="value" style="font-size:19px">{longest_day_txt.split(" · ")[0] if longest_day_txt != "--" else "--"}</div>'
        f'<div class="label">最长单日专注</div><div class="foot">{longest_day_txt if longest_day_txt != "--" else "暂无记录"}</div></div>',
    ])

    wd_avg = wd["score_sum"] / wd["minutes"] if wd["minutes"] > 0 else None
    we_avg = we["score_sum"] / we["minutes"] if we["minutes"] > 0 else None
    if wd_avg is not None and we_avg is not None:
        up = wd_avg >= we_avg
        wd_hint = ("你在工作日的平均注意力比周末%s（%.1f vs %.1f）——%s"
                   % ("高" if up else "低", wd_avg, we_avg,
                      "课程时段更聚焦，周末可安排轻松的复习节奏保持手感。" if up
                      else "周末干扰更多，试试把周末学习也放进固定时段。"))
    else:
        wd_hint = "积累更多会话后，这里会对比工作日与周末的学习表现差异。"
    goal_min = 600.0
    if ach and isinstance(ach.get("week"), dict) and ach["week"].get("goal_minutes"):
        goal_min = float(ach["week"]["goal_minutes"])
    week_focus = float((ach.get("week") or {}).get("focus_minutes") or 0.0) if ach else 0.0
    goal_editor = f"""
<section class="card"><h2>每周专注目标</h2>
<div class="goal-row">
  <input id="goalInput" type="number" min="60" max="3000" step="30" value="{goal_min:.0f}">
  <span class="goal-unit">分钟 / 周</span>
  <button onclick="saveGoal()">保存目标</button>
  <span class="goal-msg" id="goalMsg"></span>
</div>
<div class="goalbar"><i style="width:{min(100.0, week_focus / max(1.0, goal_min) * 100.0):.1f}%"></i></div>
<p class="hint" style="margin-top:8px">本周已专注 {week_focus:.0f} 分钟 · 目标即时生效于成就徽章「周目标达成」、
学习小组周目标卡与每日日报。达成后别忘了奖励自己。</p>
</section>
<script>
async function saveGoal(){{
  const v = parseInt(document.getElementById('goalInput').value || '0', 10);
  const msg = document.getElementById('goalMsg');
  if (!(v >= 60)) {{ msg.textContent = '目标至少 60 分钟'; msg.style.color = '#fbbf24'; return; }}
  try {{
    const r = await fetch('/api/settings', {{method: 'POST',
      headers: {{'Content-Type': 'application/json'}},
      body: JSON.stringify({{weekly_goal_minutes: v}})}});
    if (!r.ok) throw new Error('HTTP ' + r.status);
    msg.textContent = '已保存 ✓（成就与小组卡即时生效）';
    msg.style.color = '#4ade80';
  }} catch (e) {{ msg.textContent = '保存失败：' + e.message; msg.style.color = '#fca5a5'; }}
}}
</script>"""

    weekday_block = (
        '<div class="wrow">%s%s</div><p class="hint" style="margin-top:8px">%s</p>'
        % (_grp_txt(wd, "工作日（周一至周五）"), _grp_txt(we, "周末（周六/周日）"), wd_hint))

    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" href="/static/img/favicon.svg" type="image/svg+xml">
{pages.CSS_LINK}
<title>慧眸认知 · 学习画像分析</title>
<style>
.kpis {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(200px,1fr)); gap:12px; margin:18px 0; }}
.card h2 {{ font-size:15.5px; margin:0 0 10px; }}
.hint {{ color:var(--muted); font-size:13.5px; line-height:1.9; }}
.tip {{ background:var(--card-2); border-left:3px solid var(--accent); border-radius:10px; padding:10px 14px;
       font-size:13.5px; color:var(--text); margin-top:10px; line-height:1.8; }}
.badges {{ display:grid; grid-template-columns:repeat(auto-fill,minmax(185px,1fr)); gap:10px; }}
.badge-card {{ background:var(--card-2); border:1px solid var(--line); border-radius:12px; padding:12px 14px; opacity:.55;
              transition:opacity .2s, border-color .2s; }}
.badge-card.earned {{ opacity:1; border-color:rgba(45,212,191,.4); box-shadow:0 0 0 1px rgba(45,212,191,.15) inset; }}
.badge-card .bn {{ font-size:14px; font-weight:600; }}
.badge-card.earned .bn {{ color:var(--accent-2); }}
.badge-card .bd {{ font-size:12px; color:var(--muted); margin-top:3px; min-height:32px; line-height:1.6; }}
.bproc {{ height:5px; background:var(--line-soft); border-radius:4px; margin-top:8px; overflow:hidden; }}
.bproc i {{ display:block; height:100%; background:linear-gradient(90deg,#22d3ee,var(--accent-2)); border-radius:4px; }}
.badge-card .bs {{ font-size:11.5px; color:var(--dim); margin-top:5px; }}
.split {{ display:grid; grid-template-columns:300px 1fr; gap:20px; align-items:start; }}
.wrow {{ display:grid; grid-template-columns:1fr 1fr; gap:12px; }}
.wcol {{ background:var(--card-2); border:1px solid var(--line); border-radius:12px; padding:12px 14px; }}
.wcol b {{ font-size:13px; color:var(--text); }}
.wv {{ display:block; font-size:22px; font-weight:800; color:var(--accent-2); margin-top:4px;
      font-variant-numeric:tabular-nums; }}
.wl {{ display:block; font-size:12px; color:var(--muted); margin-top:2px; }}
@media (max-width:820px) {{ .split {{ grid-template-columns:1fr; }} }}
.actions .btn.on {{ background:var(--accent-2); color:#06121a; border-color:transparent; font-weight:700; }}
.goal-row {{ display:flex; align-items:center; gap:10px; flex-wrap:wrap; }}
.goal-row input {{ width:110px; background:var(--card-2); border:1px solid var(--line); color:var(--text);
                  border-radius:10px; padding:9px 12px; font-size:15px; outline:none; }}
.goal-row input:focus {{ border-color:#22d3ee; }}
.goal-row button {{ background:linear-gradient(135deg,#22d3ee,var(--accent-2)); color:#06121a; font-weight:700;
                   border:none; border-radius:10px; padding:9px 18px; cursor:pointer; font-family:inherit; }}
.goal-unit {{ color:var(--muted); font-size:13px; }}
.goal-msg {{ font-size:12.5px; }}
.goalbar {{ height:10px; background:var(--card-2); border:1px solid var(--line); border-radius:6px;
           overflow:hidden; margin-top:12px; }}
.goalbar i {{ display:block; height:100%; background:linear-gradient(90deg,#22d3ee,var(--accent-2));
             border-radius:6px; transition:width .4s; }}
</style></head><body>
{pages.topbar("analytics")}
<div class="page">
<div class="page-head">
    <div><h1>学习画像分析</h1><p class="meta">跨会话统计：今日数据、近 {days} 日趋势、24 小时时段画像与状态分布</p></div>
  <div class="actions">
    <a class="btn sm{' on' if days == 7 else ''}" href="/analytics?days=7">近 7 天</a>
    <a class="btn sm{' on' if days == 14 else ''}" href="/analytics?days=14">近 14 天</a>
    <a class="btn sm{' on' if days == 30 else ''}" href="/analytics?days=30">近 30 天</a>
    <a class="btn sm" href="/reports">历史报告</a><a class="btn sm" href="/weekly">注意力周报</a>
  </div>
</div>
<div class="kpis">{kpis}</div>
{_badges_html(ach)}
<section class="card"><h2>专注日历（颜色越深=当日专注越久）</h2>
<div style="overflow-x:auto">{_heatmap_svg(daily)}</div></section>
<section class="card"><h2>近 7 天学习趋势（柱=平均注意力，线=专注分钟）</h2>
{svg.daily_bars(daily)}</section>
<section class="card"><h2>24 小时时段画像（找到你的黄金学习时段）</h2>
{svg.hourly_bars(hourly)}</section>
<section class="card"><h2>状态分布（近 {days} 天 · 专注/一般/分心/疲劳/离开）</h2>
<div class="split">{svg.state_donut(state7)}
<div><p class="hint">环图为各状态的时间占比。分心占比 {("%.0f%%" % distract_pct) if distract_pct is not None else "--"}
—— 低于 20% 说明整体投入良好；若偏高，可结合 24 小时画像定位分心多发的时段，
并在该时段前主动开启番茄钟。</p></div></div></section>
<section class="card"><h2>工作日 vs 周末</h2>
{weekday_block}</section>
{goal_editor}
<section class="card"><h2>解读与建议</h2>
<p class="hint">柱状图为该时段/日期的平均注意力分数；绿色越高代表状态越好。线/浅色柱为专注分钟数。</p>
<div class="tip">{_analytics_tip(data)}</div>
</section>
</div></body></html>"""

def _model_card_html(data):
    """模型卡片页：特征权重条形图 + 训练样本/准确率 + 近 7 天预警回测。"""
    feats = data.get("features") or []
    bt = data.get("backtest_7d") or {}
    trained = bool(data.get("trained"))
    src_label = "已训练（增量重训）" if trained else "启发式标定（样本积累中）"
    acc = data.get("accuracy")
    acc_txt = f"{float(acc) * 100:.1f}%" if isinstance(acc, (int, float)) else "--"
    hit_rate = bt.get("hit_rate")
    hit_txt = f"{float(hit_rate) * 100:.0f}%" if isinstance(hit_rate, (int, float)) else "--"
    updated = data.get("updated_at")
    updated_txt = time.strftime("%Y-%m-%d %H:%M", time.localtime(updated)) if updated else "--"

    max_abs = max([abs(float(f.get("w") or 0.0)) for f in feats] + [1e-6])
    rows = []
    for f in sorted(feats, key=lambda x: -abs(float(x.get("w") or 0.0))):
        w = float(f.get("w") or 0.0)
        hw = float(f.get("heuristic_w") or 0.0)
        pct = abs(w) / max_abs * 100.0
        hpct = abs(hw) / max_abs * 100.0
        color = "#f59e0b" if w >= 0 else "#22c55e"
        # 已训练模型叠加启发式权重参考刻度（蓝色竖线），直观看出「学到的」与「人工标定」的差异
        marker = (f'<u style="left:{min(100.0, hpct):.1f}%" title="启发式权重 {hw:+.2f}"></u>'
                  if trained and abs(hw) > 1e-6 else "")
        rows.append(
            f'<div class="frow"><div class="fname">{f.get("label")}'
            f'<span class="fkey">{f.get("key")}</span></div>'
            f'<div class="fbar"><i style="width:{pct:.1f}%;background:{color}"></i>{marker}</div>'
            f'<div class="fval" style="color:{color}">{w:+.2f}</div></div>')
    bars_html = "".join(rows) or '<p class="hint">暂无特征权重</p>'
    bars_legend = ('<p class="legend">橙色/绿色条=当前模型权重（正=提高分心风险，负=降低）；'
                   '<span style="color:#93c5fd">蓝色竖线</span>=人工标定的启发式权重参考，'
                   '两者差距越大说明模型从你的历史数据里学到的个性化模式越多。</p>' if trained else "")

    if bt.get("predictions"):
        bt_html = (
            "近 %d 天覆盖 <b>%d</b> 次会话：触发预警 <b>%d</b> 次，其中 <b>%d</b> 次在预警后 "
            "%d 秒内确实出现分心 —— 命中率 <b>%.0f%%</b>（虚警 %d 次）。"
            % (bt.get("days", 7), bt.get("sessions", 0), bt.get("predictions", 0),
               bt.get("hits", 0), int(bt.get("horizon_s") or 30),
               float(bt.get("hit_rate") or 0.0) * 100,
               bt.get("predictions", 0) - bt.get("hits", 0)))
    else:
        bt_html = (
            "近 %d 天没有触发过达到阈值（风险 ≥ %.0f%%）的高风险预警，或样本量不足；"
            "继续积累会话后这里会显示真实回测命中率。"
            % (bt.get("days", 7), float(bt.get("threshold") or 0.65) * 100))

    kpis = "".join([
        f'<div class="kpi"><div class="v" style="font-size:19px">{src_label}</div>'
        f'<div class="l">模型来源</div><div class="s">更新于 {updated_txt}</div></div>',
        f'<div class="kpi"><div class="v">{data.get("samples", 0)}</div>'
        f'<div class="l">训练样本数</div><div class="s">窗口 {data.get("window_s")}s · '
        f'正样本率 {("%.0f%%" % (float(data.get("pos_rate")) * 100)) if isinstance(data.get("pos_rate"), (int, float)) else "--"}</div></div>',
        f'<div class="kpi"><div class="v">{acc_txt}</div>'
        f'<div class="l">训练集准确率</div><div class="s">训练后回放参考值</div></div>',
        f'<div class="kpi"><div class="v">{hit_txt}</div>'
        f'<div class="l">近 7 天预警命中率</div><div class="s">'
        f'{bt.get("predictions", 0)} 次预警 / {bt.get("hits", 0)} 次命中</div></div>',
        f'<div class="kpi"><div class="v">{float(data.get("warn_threshold") or 0.65) * 100:.0f}%</div>'
        f'<div class="l">预警风险阈值</div><div class="s">提前 {int(data.get("horizon_s") or 30)} 秒预警</div></div>',
    ])

    # ---- 双模型选型对比（逻辑回归 vs 时序模型：1D-CNN 或 LSTM，config 选择）----
    comp = data.get("comparison") or {}
    t_arch = str((data.get("temporal") or {}).get("arch") or "")
    t_name = ("LSTM（自研）" if "lstm" in t_arch else "时序卷积 1D-CNN（自研）")
    cmp_html = '<p class="hint">样本量不足，尚未进行双模型对比；继续积累会话后这里会显示'
    cmp_html += "时序模型与逻辑回归在同一时间切分上的回测结果。</p>"
    if comp.get("logistic") and comp.get("temporal"):
        def _m(d, k):
            v = (d or {}).get(k)
            return ("%.1f%%" % (float(v) * 100)) if isinstance(v, (int, float)) else "--"
        lrow, trow = comp["logistic"], comp["temporal"]
        erow = comp.get("ensemble") or {}
        active = comp.get("active")
        active_badge = '<span style="color:var(--accent-2)">✔ 在线推理中</span>'
        cmp_html = f"""
<table class="cmp">
<thead><tr><th>指标（时间 {comp.get("split", "time_70_30")} 切分，测试 {comp.get("test_samples", 0)} 条）</th>
<th>逻辑回归（基线）</th><th>{t_name}</th><th>集成（校准后平均）</th></tr></thead>
<tbody>
<tr><td>准确率 Accuracy</td><td>{_m(lrow, "accuracy")}</td><td>{_m(trow, "accuracy")}</td><td>{_m(erow, "accuracy")}</td></tr>
<tr><td>命中率 Precision</td><td>{_m(lrow, "precision")}</td><td>{_m(trow, "precision")}</td><td>{_m(erow, "precision")}</td></tr>
<tr><td>召回率 Recall</td><td>{_m(lrow, "recall")}</td><td>{_m(trow, "recall")}</td><td>{_m(erow, "recall")}</td></tr>
<tr><td>F1</td><td>{_m(lrow, "f1")}</td><td>{_m(trow, "f1")}</td><td>{_m(erow, "f1")}</td></tr>
<tr><td>虚警率 False-Alarm</td><td>{_m(lrow, "false_alarm_rate")}</td><td>{_m(trow, "false_alarm_rate")}</td><td>{_m(erow, "false_alarm_rate")}</td></tr>
<tr><td>判定阈值</td><td>{float(comp.get("threshold") or 0.65):.2f}</td>
<td>{float(comp.get("temporal_threshold") or 0.65):.2f}（验证集按虚警率标定）</td>
<td>{float(comp.get("threshold") or 0.65):.2f}（同基线口径）</td></tr>
</tbody></table>
<p class="legend">选型规则：{comp.get("rule", "--")} —— 预警系统宁可漏报也不误报，
因此虚警率是硬约束。当前在线推理模型：<b>{active}</b> {active_badge}。
时序模型（{t_arch or "conv1d"}）共 {((data.get("temporal") or {}).get("params") or 0)} 个参数、
纯 NumPy 前向推理、权重以 JSON 落盘，训练耗时
{((data.get("temporal") or {}).get("trained_s") or 0)} 秒；
推理前经 Platt 概率校准，使两个模型的概率处于同一尺度，
下游阈值规则（预警事件、自适应番茄钟）才可互换使用。</p>"""

    # ---- 表情自训练分类头 ----
    eh = data.get("expression_head") or {}
    eh_labels = eh.get("labels") or ["neutral", "thinking", "confused", "bored", "happy"]
    eh_cn = {"neutral": "中性", "thinking": "思索", "confused": "困惑",
             "bored": "无聊", "happy": "愉悦"}
    real_eval = eh.get("real_eval") or {}
    dis_eval = eh.get("distill_eval") or {}
    eh_rows = ""
    cm = real_eval.get("confusion") or eh.get("confusion")
    if cm:
        for i, name in enumerate(eh_labels):
            row = cm[i] if i < len(cm) else []
            cells = "".join(
                f'<td style="{"background:#14532d;color:#bbf7d0" if j == i else ("background:#7f1d1d;color:#fecaca" if v else "")}">{v}</td>'
                for j, v in enumerate(row))
            eh_rows += (f'<tr><td>{eh_cn.get(name, name)}</td>{cells}</tr>')
    eh_table = ("<table class='cmp'><thead><tr><th>真实 / 预测</th>"
                + "".join("<th>%s</th>" % eh_cn.get(n, n) for n in eh_labels)
                + "</tr></thead><tbody>" + eh_rows + "</tbody></table>") if eh_rows else \
        "<p class='hint'>混淆矩阵：尚未积累真实样本（摄像头模式使用一段时间后自动出现）。</p>"
    # 混淆矩阵 → 各类别 精确率/召回率/F1（行=真实，列=预测）
    pr_table = ""
    if cm and eh_rows:
        n_cls = len(eh_labels)
        col_sums = [0.0] * n_cls
        pr_rows = []
        for i in range(min(n_cls, len(cm))):
            row = cm[i] or []
            row_sum = sum(float(v or 0.0) for v in row)
            tp = float(row[i]) if i < len(row) else 0.0
            for j in range(min(n_cls, len(row))):
                col_sums[j] += float(row[j] or 0.0)
            rec = tp / row_sum if row_sum > 0 else None
            pr_rows.append((i, tp, rec))
        cells = []
        for i, tp, rec in pr_rows:
            prec = tp / col_sums[i] if col_sums[i] > 0 else None
            f1 = (2 * prec * rec / (prec + rec)) if (prec and rec and (prec + rec) > 0) else None

            def _pct3(v):
                return "%.0f%%" % (float(v) * 100) if v is not None else "--"
            cells.append(f'<tr><td>{eh_cn.get(eh_labels[i], eh_labels[i])}</td>'
                         f'<td>{_pct3(prec)}</td><td>{_pct3(rec)}</td><td>{_pct3(f1)}</td></tr>')
        pr_table = ("<table class='cmp' style='margin-top:10px'><thead><tr><th>类别</th>"
                    "<th>精确率 Precision</th><th>召回率 Recall</th><th>F1</th></tr></thead><tbody>"
                    + "".join(cells) + "</tbody></table>"
                    + '<p class="legend">精确率=判成该表情时真的是该表情的比例；召回率=该表情被正确识别的比例。'
                    '哪一行召回率低，就重点补充哪个表情的人工标注样本。</p>')
    eh_html = f"""
<p class="hint">表情识别采用「规则公式 + 自训练分类头」双路融合（各占 50%）：
规则公式保证可解释与开箱即用，分类头从 12 维 blendshape 特征上学习，
支持规则采样与人工标注的增量训练。</p>
<div class="kpis" style="margin:12px 0">
  <div class="kpi"><div class="v">{eh.get("source") or "未训练"}</div>
    <div class="l">分类头来源</div><div class="s">蒸馏 / 在线 / 人工</div></div>
  <div class="kpi"><div class="v">{eh.get("samples", 0)}</div>
    <div class="l">样本库条数</div><div class="s">其中人工标注 {eh.get("human", 0)} 条</div></div>
  <div class="kpi"><div class="v">{("%.1f%%" % (float(eh.get("val_acc")) * 100)) if isinstance(eh.get("val_acc"), (int, float)) else "--"}</div>
    <div class="l">留出集准确率</div><div class="s">真实样本优先，缺失时为蒸馏自洽性</div></div>
</div>
{eh_table}
{pr_table}
<p class="legend">说明：蒸馏样本上的留出集准确率
{("%.1f%%" % (float(dis_eval.get("accuracy")) * 100)) if isinstance(dis_eval.get("accuracy"), (int, float)) else "--"}
反映的是「网络能否复现规则口径」的自洽性检查；真实泛化能力以真实采集/人工标注样本的
混淆矩阵为准（行=真实表情，列=模型预测，对角线为正确）。</p>"""

    n_samples = int(data.get("samples") or 0)
    min_n = int(data.get("min_samples") or 60)
    if trained:
        train_tip = (f'训练样本已达阈值（{n_samples} / {min_n} 条），每次会话结束会用 SQLite 历史记录'
                     f'自动增量重训，模型随使用越来越懂你。')
    else:
        need = max(0, min_n - n_samples)
        train_tip = (f'样本进度 <b>{n_samples} / {min_n}</b> 条 —— 再积累 <b>{need}</b> 条即可自动开始增量训练。'
                     f'正常使用摄像头学习（会话结束后自动积累），无需任何手动操作。')
    train_tip = f'<div class="tip">{train_tip}</div>'

    # ---- 实时推理沙盒：拖动滑杆看逻辑回归风险如何变化（w/b 来自当前在线模型）----
    bias = float(data.get("bias") or 0.0)
    warn_thr = float(data.get("warn_threshold") or 0.65)
    sliders = "".join(
        f'<div class="sb-row"><span class="sb-name">{f.get("label")}'
        f'<span class="fkey">{f.get("key")} · w={float(f.get("w") or 0.0):+.2f}</span></span>'
        f'<input type="range" min="-3" max="3" step="0.1" value="0" data-w="{float(f.get("w") or 0.0):.4f}" '
        f'oninput="sbox()"><span class="sb-val" id="v_{f.get("key")}">0.0</span></div>'
        for f in sorted(feats, key=lambda x: -abs(float(x.get("w") or 0.0))))
    sandbox = f"""
<section class="card"><h2>实时推理沙盒（拖动滑杆，看模型如何判定风险）</h2>
<p class="hint">滑杆为<b>标准化特征值</b>（0=个人历史平均水平，正=比平时更糟）。风险由当前在线模型的
w·x + b 经 sigmoid 计算，与真实推理同公式 —— 直观理解「哪些特征最能把你推向分心」。</p>
<div class="sb-grid">{sliders}</div>
<div class="sb-out">
  <div class="sb-bar"><i id="sbFill" style="width:0%"></i>
    <u style="left:{warn_thr * 100:.0f}%" title="预警阈值"></u></div>
  <div class="sb-read"><span>分心风险 <b id="sbRisk">0%</b></span>
    <span id="sbVerdict" class="sb-ok">安全区</span></div>
</div>
<p class="legend">黑色竖线为在线预警阈值（{warn_thr * 100:.0f}%）——超过它系统就会提前 30 秒提醒你。
试着把「分数斜率」拉高或「闭眼占比」拉大，看风险怎么飙升；再把它们归零看模型如何回到安全区。</p>
</section>
<script>
const SB_BIAS = {bias:.4f}, SB_WARN = {warn_thr:.4f};
function sbox(){{
  let z = SB_BIAS;
  document.querySelectorAll('.sb-grid input[type=range]').forEach(r => {{
    z += parseFloat(r.dataset.w) * parseFloat(r.value);
  }});
  document.querySelectorAll('.sb-row').forEach(row => {{
    const r = row.querySelector('input[type=range]');
    row.querySelector('.sb-val').textContent = parseFloat(r.value).toFixed(1);
  }});
  const p = 1 / (1 + Math.exp(-z));
  document.getElementById('sbRisk').textContent = Math.round(p * 100) + '%';
  document.getElementById('sbFill').style.width = (p * 100).toFixed(1) + '%';
  const v = document.getElementById('sbVerdict');
  if (p >= SB_WARN) {{ v.textContent = '高风险区 → 会触发预警'; v.className = 'sb-bad'; }}
  else if (p >= SB_WARN * 0.6) {{ v.textContent = '临界区 → 注意状态'; v.className = 'sb-mid'; }}
  else {{ v.textContent = '安全区'; v.className = 'sb-ok'; }}
}}
sbox();
</script>"""

    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" href="/static/img/favicon.svg" type="image/svg+xml">
{pages.CSS_LINK}
<title>慧眸认知 · 分心预测模型卡片</title>
<style>
.kpis {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(185px,1fr)); gap:12px; margin:18px 0; }}
.kpi {{ background:linear-gradient(180deg,var(--card),var(--card-2)); border:1px solid var(--line);
       border-radius:12px; padding:14px 16px; }}
.kpi .v {{ font-size:23px; font-weight:800; color:var(--accent-2); font-variant-numeric:tabular-nums; }}
.kpi .l {{ color:var(--muted); font-size:13px; margin-top:2px; }}
.kpi .s {{ color:var(--dim); font-size:12px; margin-top:4px; }}
.card h2 {{ font-size:15.5px; margin:0 0 10px; }}
.hint {{ color:var(--muted); font-size:13.5px; line-height:1.9; margin:0; }}
.frow {{ display:grid; grid-template-columns:170px 1fr 64px; align-items:center; gap:12px; margin:8px 0; }}
.fname {{ font-size:13.5px; color:var(--text); }}
.fkey {{ display:block; color:var(--dim); font-size:11px; }}
.fbar {{ height:12px; background:var(--card-2); border:1px solid var(--line); border-radius:6px;
        overflow:hidden; position:relative; }}
.fbar i {{ display:block; height:100%; border-radius:6px; }}
.fbar u {{ position:absolute; top:0; bottom:0; width:2px; background:#93c5fd; }}
.fval {{ font-size:13px; text-align:right; font-family:var(--mono); }}
.legend {{ color:var(--dim); font-size:12.5px; margin-top:10px; line-height:1.8; }}
.tip {{ background:var(--card-2); border-left:3px solid var(--accent); border-radius:10px; padding:10px 14px;
       font-size:13.5px; color:var(--text); margin-top:10px; line-height:1.8; }}
.cmp {{ width:100%; border-collapse:collapse; margin-top:12px; font-size:13.5px; }}
.cmp th, .cmp td {{ padding:8px 10px; border-bottom:1px solid var(--line-soft); text-align:center; }}
.cmp th:first-child, .cmp td:first-child {{ text-align:left; color:var(--muted); }}
.cmp th {{ color:var(--text); font-weight:600; background:var(--card-2); }}
.sb-grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(280px,1fr)); gap:4px 22px; margin:10px 0; }}
.sb-row {{ display:grid; grid-template-columns:150px 1fr 40px; align-items:center; gap:10px; padding:4px 0; }}
.sb-name {{ font-size:12.5px; }}
.sb-row input[type=range] {{ width:100%; accent-color:#2dd4bf; cursor:pointer; }}
.sb-val {{ font-size:12px; text-align:right; font-family:var(--mono); color:var(--muted); }}
.sb-out {{ margin-top:10px; }}
.sb-bar {{ position:relative; height:16px; background:var(--card-2); border:1px solid var(--line);
          border-radius:8px; overflow:hidden; }}
.sb-bar i {{ display:block; height:100%; background:linear-gradient(90deg,#22d3ee,#f59e0b,#ef4444);
            border-radius:8px; transition:width .15s; }}
.sb-bar u {{ position:absolute; top:0; bottom:0; width:2px; background:#fff; opacity:.85; }}
.sb-read {{ display:flex; justify-content:space-between; align-items:baseline; margin-top:6px; font-size:13.5px; }}
.sb-read b {{ font-size:20px; color:var(--accent-2); }}
.sb-ok {{ color:#86efac; }}
.sb-mid {{ color:#fcd34d; }}
.sb-bad {{ color:#fca5a5; font-weight:700; }}
</style></head><body>
{pages.topbar("model")}
<div class="page">
<div class="page-head">
  <div><h1>分心预测模型卡片</h1>
  <p class="meta">逻辑回归（基线）+ 时序模型（1D-CNN / LSTM 同接口可选，自研纯 NumPy，零额外依赖）·
  特征权重、训练样本量、双模型回测对比与近 7 天预警回测</p></div>
</div>
<div class="kpis">{kpis}</div>
<section class="card"><h2>双模型选型对比（逻辑回归 vs 时序模型）</h2>
{cmp_html}
</section>
<section class="card"><h2>特征权重（正=提高分心风险，负=降低风险）</h2>
{bars_html}
{bars_legend}
<p class="legend">权重基于标准化特征；每次会话结束后用 SQLite 历史记录增量重训，
样本不足 {min_n} 条时使用人工标定的启发式权重。</p>
{train_tip}
</section>
<section class="card"><h2>近 7 天预警回测</h2>
<p class="hint">{bt_html}</p>
<div class="tip">回测口径与在线预警完全一致：滑窗提前 {int(data.get("horizon_s") or 30)} 秒推理，
风险 ≥ {float(data.get("warn_threshold") or 0.65) * 100:.0f}% 记一次预警；
预警后 {int(data.get("horizon_s") or 30)} 秒内出现「分心状态或分数 &lt; 45」记一次命中。</div>
</section>
<section class="card"><h2>表情自训练分类头（规则 + 神经网络双路融合）</h2>
{eh_html}
</section>
{sandbox}
<section class="card"><h2>工作原理</h2>
<p class="hint">① 特征：最近 {data.get("window_s")} 秒的十维统计（分数均值/方差/斜率、闭眼占比、
眨眼频率、坐姿波动、视线偏离、离开占比、哈欠、休息阶段）；<br>
② 标签：该窗口之后 {int(data.get("horizon_s") or 30)} 秒内是否出现分心；<br>
③ 训练：梯度下降 + L2 正则 + 类别不平衡加权，会话结束自动增量重训（历史样本全量回放）；
时序模型另用逐帧 8 维信号训练 1D-CNN 或 LSTM（config.predict_temporal_model 选择），
并在时间切分上与逻辑回归做回测对比；<br>
④ 推理：每 {float(data.get("interval_s") or 2.0):g} 秒一次，风险超阈值即触发实时预警事件，并写入学习报告。</p>
</section>
</div></body></html>"""

def _reports_list_html(sessions, limit=60):
    """历史报告列表：统计条 + 搜索/过滤/排序 + 多选批量删除 + 列表导出。"""
    rows = []
    total_dur = 0.0
    scored = []
    for s in sessions:
        sid = _esc(str(s["id"]))
        started = time.strftime("%Y-%m-%d %H:%M", time.localtime(s["started_at"] or 0))
        dur = s["duration"] or 0.0
        total_dur += float(dur)
        dur_txt = f"{int(dur // 60)}分{int(dur % 60):02d}秒"
        avg = f"{s['avg_score']:.1f}" if s["avg_score"] is not None else "-"
        if s["avg_score"] is not None:
            scored.append((float(s["avg_score"]), str(s["id"]), dur))
        sm = s.get("summary") or {}
        fr = sm.get("focus_ratio")
        fr_txt = f"{float(fr) * 100:.0f}%" if isinstance(fr, (int, float)) else "-"
        risk_n = int(sm.get("risk_events") or 0)
        mode = "演示" if s["mode"] == "demo" else "摄像头"
        rows.append(
            f'<tr data-sid="{sid}" data-mode="{s["mode"]}" data-score="{avg}">'
            f'<td class="ck"><input type="checkbox" class="pick" data-sid="{sid}"></td>'
            f'<td><a href="/report/{sid}">{sid}</a></td>'
            f"<td>{started}</td><td class='num'>{dur_txt}</td>"
            f"<td class='num'>{avg}</td><td class='num'>{fr_txt}</td>"
            f"<td class='num'>{risk_n or '-'}</td><td>{mode}</td>"
            f'<td class="ops">'
            f'<a class="btn sm" href="/api/session/{sid}/export.csv" title="导出该会话逐秒指标（Excel 兼容）">CSV</a> '
            f'<button class="del" data-sid="{sid}" title="删除该会话及其全部数据">删除</button></td></tr>'
        )
    body = "".join(rows) or '<tr><td colspan="9" class="empty">暂无历史会话</td></tr>'

    n = len(sessions)
    best = max(scored, default=None)
    best_html = ('<a href="/report/%s">%s（%.1f 分）</a>' % (_esc(best[1]), _esc(best[1]), best[0])
                 if best else "--")
    stats = "".join([
        f'<div class="kpi"><div class="value accent">{n}</div><div class="label">会话总数</div>'
        f'<div class="foot">本次加载 {limit} 条上限</div></div>',
        f'<div class="kpi"><div class="value accent">{int(total_dur // 3600)}h{int(total_dur % 3600 // 60):02d}m</div>'
        f'<div class="label">累计学习时长</div><div class="foot">列表内合计</div></div>',
        f'<div class="kpi"><div class="value">{len(scored)}</div><div class="label">有效评分会话</div>'
        f'<div class="foot">已生成学习报告</div></div>',
        f'<div class="kpi"><div class="value" style="font-size:17px">{best_html}</div>'
        f'<div class="label">最佳会话</div><div class="foot">按平均注意力</div></div>',
    ])
    more_link = ""
    if n >= limit and limit < 300:
        more_link = (f'<a class="btn sm" href="/reports?limit={min(300, limit + 120)}" '
                     f"style=\"margin-left:10px\">加载更早的会话（已到 {limit} 条上限）</a>")

    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" href="/static/img/favicon.svg" type="image/svg+xml">
{pages.CSS_LINK}
<title>慧眸认知 · 历史报告</title>
<style>
td.ops {{ white-space: nowrap; }}
td.ck, th.ck {{ width:30px; text-align:center; }}
.kpis {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(190px,1fr)); gap:12px; margin:18px 0; }}
.kpi {{ background:linear-gradient(180deg,var(--card),var(--card-2)); border:1px solid var(--line);
       border-radius:12px; padding:14px 16px; }}
.kpi .value {{ font-size:24px; font-weight:800; color:var(--accent-2); font-variant-numeric:tabular-nums; }}
.kpi .label {{ color:var(--muted); font-size:13px; margin-top:2px; }}
.kpi .foot {{ color:var(--dim); font-size:12px; margin-top:4px; }}
.kpi .value a {{ color:inherit; font-size:15px; }}
.filters {{ display:flex; flex-wrap:wrap; gap:8px; align-items:center; margin:0 0 12px; }}
.filters input {{ flex:1; min-width:150px; background:var(--card-2); border:1px solid var(--line);
                 color:var(--text); border-radius:10px; padding:8px 12px; font-size:13px; outline:none; }}
.filters input:focus {{ border-color:#22d3ee; }}
.filters select {{ background:var(--card-2); border:1px solid var(--line); color:var(--text);
                  border-radius:10px; padding:8px 10px; font-size:13px; outline:none; cursor:pointer; }}
.filters .bulk {{ background:var(--card-hover); border:1px solid var(--line); color:var(--text);
                 border-radius:10px; padding:8px 12px; font-size:13px; cursor:pointer; }}
.filters .bulk:hover {{ border-color:#f87171; color:#f87171; }}
.filters .bulk:disabled {{ opacity:.4; cursor:default; }}
.pick {{ accent-color: #2dd4bf; }}
tr.sel td {{ background: rgba(45, 212, 191, .06); }}
</style></head><body>
{pages.topbar("reports")}
<div class="page narrow">
<div class="page-head">
  <div><h1>历史报告</h1>
  <p class="meta">点击会话编号查看完整学习报告；CSV 可导出逐秒指标；「删除」连同记录/事件/评价一并清除（隐私清理）</p></div>
  <div class="actions"><a class="btn sm" href="/api/sessions/export.csv" title="一行一次会话的汇总表，删除前建议先备份">导出列表 CSV</a>
  <a class="btn sm" href="/analytics">学习画像</a><a class="btn sm" href="/weekly">周报</a></div>
</div>
<div class="kpis">{stats}</div>
<div class="filters">
  <input id="q" placeholder="搜索会话 ID…">
  <select id="modeSel">
    <option value="">全部模式</option>
    <option value="camera">摄像头</option>
    <option value="demo">演示</option>
  </select>
  <select id="sortSel">
    <option value="time">最近优先</option>
    <option value="score">分数最高</option>
    <option value="dur">时长最长</option>
  </select>
  <button class="bulk" id="bulkDel" disabled>删除选中（0）</button>
</div>
<table class="card" style="padding:6px 10px">
<thead><tr><th class="ck"><input type="checkbox" id="pickAll" title="全选/反选"></th>
<th>会话</th><th>开始时间</th><th class="num">时长</th><th class="num">平均注意力</th>
<th class="num">专注占比</th><th class="num">预警</th><th>模式</th><th></th></tr></thead>
<tbody id="rows">{body}</tbody></table>
<div class="hint" style="margin-top:12px">共 {_esc(str(n))} 个会话（按 {limit} 条上限加载）。删除操作不可恢复，批量删除前建议先「导出列表 CSV」备份。{more_link}</div></div>
<script>
const tbody = document.getElementById('rows');
const q = document.getElementById('q'), modeSel = document.getElementById('modeSel'),
      sortSel = document.getElementById('sortSel');
function applyFilters() {{
  const kw = q.value.trim().toLowerCase();
  const mode = modeSel.value, sort = sortSel.value;
  const trs = [...tbody.querySelectorAll('tr[data-sid]')];
  trs.forEach(tr => {{
    const okKw = !kw || (tr.dataset.sid || '').toLowerCase().includes(kw);
    const okMode = !mode || tr.dataset.mode === mode;
    tr.style.display = (okKw && okMode) ? '' : 'none';
  }});
  if (sort === 'score' || sort === 'dur') {{
    trs.sort((a, b) => {{
      if (sort === 'score') return (parseFloat(b.dataset.score) || 0) - (parseFloat(a.dataset.score) || 0);
      const pa = a.children[3], pb = b.children[3]; // 时长列文本 "X分YY秒"
      const toS = t => {{ const m = /([0-9]+)分([0-9]+)秒/.exec(t.textContent); return m ? (+m[1]) * 60 + (+m[2]) : 0; }};
      return toS(pb) - toS(pa);
    }});
    trs.forEach(tr => tbody.appendChild(tr));
  }}
}}
q.addEventListener('input', applyFilters);
modeSel.addEventListener('change', applyFilters);
sortSel.addEventListener('change', applyFilters);

// ---- 多选批量删除 ----
const bulkBtn = document.getElementById('bulkDel');
function picked() {{ return [...tbody.querySelectorAll('input.pick:checked')]; }}
function syncBulk() {{
  const n = picked().length;
  bulkBtn.disabled = !n;
  bulkBtn.textContent = '删除选中（' + n + '）';
}}
tbody.addEventListener('change', e => {{
  if (!e.target.classList.contains('pick')) return;
  e.target.closest('tr').classList.toggle('sel', e.target.checked);
  syncBulk();
}});
document.getElementById('pickAll').addEventListener('change', e => {{
  const on = e.target.checked;
  tbody.querySelectorAll('tr[data-sid]').forEach(tr => {{
    if (tr.style.display === 'none') return;   // 只选当前可见行
    tr.querySelector('input.pick').checked = on;
    tr.classList.toggle('sel', on);
  }});
  syncBulk();
}});
bulkBtn.addEventListener('click', async () => {{
  const ids = picked().map(i => i.dataset.sid);
  if (!ids.length) return;
  if (!confirm('确定删除选中的 ' + ids.length + ' 个会话？此操作不可恢复，建议先导出备份。')) return;
  bulkBtn.disabled = true;
  let ok = 0, fail = 0;
  for (const sid of ids) {{
    try {{
      const res = await fetch('/api/session/' + encodeURIComponent(sid), {{ method: 'DELETE' }});
      if (res.ok) {{
        ok++;
        const tr = tbody.querySelector('tr[data-sid="' + sid.replace(/"/g, '\\\\"') + '"]');
        if (tr) tr.remove();
      }} else fail++;
    }} catch (e) {{ fail++; }}
  }}
  alert('批量删除完成：成功 ' + ok + ' 个' + (fail ? '，失败 ' + fail + ' 个' : ''));
  syncBulk();
}});

document.getElementById('rows').addEventListener('click', async (ev) => {{
  const btn = ev.target.closest('button.del');
  if (!btn) return;
  const sid = btn.dataset.sid || '';
  if (!confirm('确定删除会话 ' + sid + ' 的全部数据？此操作不可恢复。')) return;
  btn.disabled = true;
  try {{
    const res = await fetch('/api/session/' + encodeURIComponent(sid), {{ method: 'DELETE' }});
    if (res.ok) {{
      const tr = btn.closest('tr');
      if (tr) tr.remove();
    }} else {{
      const d = await res.json().catch(() => ({{}}));
      alert('删除失败：' + (d.detail || res.status));
      btn.disabled = false;
    }}
  }} catch (e) {{
    alert('删除失败：' + e.message);
    btn.disabled = false;
  }}
}});
</script>
</body></html>"""

def register(ctx: "AppContext") -> APIRouter:
    """挂载本域全部路由（源自 app.py 闭包，行为不变）。"""
    router = APIRouter()
    cfg = ctx.cfg
    store = ctx.store
    manager = ctx.manager
    notifier = ctx.notifier

    def _model_card_payload():
        p = manager.predictor.card()
        p["backtest_7d"] = manager.predictor.backtest(store, 7)
        # 表情自训练分类头状态（模型卡片页展示）
        p["expression_head"] = ctx.expression_head_payload()
        return p

    @router.get("/reports", response_class=HTMLResponse)
    async def reports_page(limit: int = 60):
        # 带 summary 一次取齐：列表页直接显示专注占比/预警次数，避免逐会话二次查询
        limit = max(20, min(300, int(limit or 60)))
        sessions = await asyncio.to_thread(store.list_sessions_with_summary, limit)
        return HTMLResponse(_reports_list_html(sessions, limit))

    @router.get("/report/{sid}", response_class=HTMLResponse)
    async def report_page(sid: str):
        sess = store.get_session(sid)
        if sess is None:
            raise HTTPException(status_code=404, detail="会话不存在")
        prev = store.previous_session(sid)
        ev = store.get_evaluation(sid)
        # 报告渲染需全量加载会话记录（长会话上万行），放工作线程避免阻塞事件循环
        html = await asyncio.to_thread(
            generator.build_report, sess, prev, store.get_chapters(sid), ev)
        return HTMLResponse(html)

    @router.get("/analytics", response_class=HTMLResponse)
    async def analytics_page(days: int = 7):
        """学习画像：?days=7/14/30 可切换统计范围。"""
        days = max(7, min(30, int(days or 7)))

        def _build():
            data = analytics.overview(store, days=days)
            ach = achievements_mod.overview(store, cfg)
            return _analytics_html(data, ach, days=days)
        return HTMLResponse(await asyncio.to_thread(_build))

    @router.get("/api/analytics/overview")
    async def analytics_overview(days: int = 7):
        return await asyncio.to_thread(analytics.overview, store, days)

    @router.get("/model", response_class=HTMLResponse)
    async def model_page():
        """模型卡片：特征权重、样本量、近 7 天预警回测（答辩展示用）。"""
        payload = await asyncio.to_thread(_model_card_payload)
        return HTMLResponse(_model_card_html(payload))

    @router.get("/api/model/card")
    async def model_card_api():
        return await asyncio.to_thread(_model_card_payload)

    @router.get("/weekly", response_class=HTMLResponse)
    async def weekly_page():
        """注意力周报：近 7 天 vs 上一周 + 最佳会话/下周目标/成就徽章。"""
        def _build():
            data = weekly_mod.build_weekly(store)
            ach = achievements_mod.overview(store, cfg)
            return weekly_mod.build_weekly_html(data, ach)
        return HTMLResponse(await asyncio.to_thread(_build))

    @router.get("/api/weekly")
    async def weekly_api():
        return await asyncio.to_thread(weekly_mod.build_weekly, store)

    @router.get("/api/achievements")
    async def achievements_api():
        return achievements_mod.overview(store, cfg)

    @router.get("/api/report/daily")
    async def daily_report(day: str = ""):
        return notifier.build_report(day or None)

    @router.post("/api/report/daily/send")
    async def daily_send(request: Request):
        channel = "auto"
        try:
            body = await request.json()
        except Exception:
            body = {}
        if isinstance(body, dict) and body.get("channel"):
            channel = str(body["channel"])
        try:
            return await asyncio.to_thread(notifier.send, None, channel)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/report/weekly/send")
    async def weekly_send(request: Request):
        """把注意力周报（近 7 天 vs 上一周）发送到已配置的邮箱 / Webhook。"""
        channel = "auto"
        try:
            body = await request.json()
        except Exception:
            body = {}
        if isinstance(body, dict) and body.get("channel"):
            channel = str(body["channel"])
        try:
            return await asyncio.to_thread(
                lambda: notifier.send(report=notifier.build_weekly_report(), channel=channel))
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/api/notify/status")
    async def notify_status():
        return notifier.status()

    return router
