"""AI 教练与学习评价域——由 backend/app.py create_app 拆出。

路由与模板语义与拆分前一致；共享资源经 AppContext 解构注入，
闭包捕获的变量名（cfg/store/manager/...）保持不变。"""

import asyncio
import json
import math
import time
from html import escape as _esc

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse

import config as app_config
from backend import coach, evaluation, pages
from backend.api._ctx import AppContext


def _evaluation_html(rows, latest):
    """AI 评价页：KPI + 最新评价详情（分数环 / 雷达 / 六维 / 三卡）+ 追问教练 + 历史走势与列表。"""
    if not latest:
        body = ('<div class="empty-box">'
                '<p>还没有可评价的会话。</p>'
                '<p class="hint">在仪表盘完成一次学习会话（建议 ≥10 分钟）后，'
                '系统会自动生成多维 AI 评价：六维评分、亮点、待改进项与可执行的下一步动作。</p>'
                '<p><a class="btn" href="/">去仪表盘开始学习 →</a></p></div>')
        return _evaluation_shell("AI 学习评价", "会话结束自动生成 · 规则评价 + 智能体评价", body)

    total = float(latest.get("total_score") or 0)
    grade = latest.get("grade_label") or "--"
    gkey = latest.get("grade") or ""
    gcls = " fair" if gkey == "fair" else (" weak" if gkey == "weak" else "")

    # ---- 历史统计 KPI：次数 / 平均 / 最高 / 近期趋势 ----
    scores = [float(r["total_score"]) for r in (rows or [])
              if r.get("total_score") is not None]
    recent = scores[:3]
    older = scores[3:6]
    if recent and older:
        d = sum(recent) / len(recent) - sum(older) / len(older)
        trend_val = "%+.1f" % d
        trend_foot = ("近 3 次平均高于之前 %.1f 分" % d) if d >= 0 else ("近 3 次平均低于之前 %.1f 分" % -d)
        trend_cls = "" if d >= 0 else " style='color:#fbbf24'"
    elif recent:
        trend_val = "积累中"
        trend_foot = "再完成 %d 次评价即可对比趋势" % max(1, 4 - len(scores))
        trend_cls = " style='font-size:19px'"
    else:
        trend_val = "--"
        trend_foot = "暂无历史"
        trend_cls = ""
    avg_txt = "%.1f" % (sum(scores) / len(scores)) if scores else "--"
    kpis = "".join([
        f'<div class="kpi"><div class="v">{len(rows or [])}</div>'
        f'<div class="l">累计评价次数</div><div class="s">每次会话结束自动生成</div></div>',
        f'<div class="kpi"><div class="v">{avg_txt}</div>'
        f'<div class="l">历史平均总分</div><div class="s">满分 100</div></div>',
        f'<div class="kpi"><div class="v">{"%.1f" % max(scores) if scores else "--"}</div>'
        f'<div class="l">历史最高分</div><div class="s">巅峰表现</div></div>',
        f'<div class="kpi"><div class="v"{trend_cls}>{trend_val}</div>'
        f'<div class="l">近期趋势</div><div class="s">{trend_foot}</div></div>',
    ])

    dims = []
    for d in (latest.get("dimensions") or []):
        sc = float(d.get("score") or 0)
        cls = "" if sc >= 75 else (" mid" if sc >= 55 else " low")
        dims.append(
            '<div class="dim"><span class="dname">%s</span>'
            '<span class="dbar"><i class="%s" style="width:%.1f%%"></i></span>'
            '<span class="dval">%.1f</span>'
            '<span class="ddetail">%s</span></div>'
            % (_esc(str(d.get("label") or d.get("key") or "")), cls, max(0.0, min(100.0, sc)), sc,
               _esc(str(d.get("detail") or ""))))

    def _notes(title, cls, items):
        # 评价文本可能来自大模型输出（可被窗口标题等外部数据间接污染），一律转义
        lis = "".join("<li>%s</li>" % _esc(str(i)) for i in (items or [])) or "<li>—</li>"
        return ('<div class="note"><span class="ntitle %s">%s</span><ul>%s</ul></div>'
                % (cls, _esc(title), lis))

    st = latest.get("stats") or {}
    is_llm = latest.get("engine") == "llm"
    meta = ("会话 %s · 时长 %.0f 分钟 · 均分 %.1f · 专注占比 %.0f%%"
            % (latest.get("session_id") or "--",
               float(st.get("duration") or 0) / 60.0,
               float(st.get("avg_score") or 0),
               float(st.get("focus_ratio") or 0) * 100))
    encourage = ""
    if latest.get("encouragement"):
        encourage = ('<p class="encourage">💪 %s</p>'
                     % _esc(str(latest["encouragement"])))
    weak = min(((float(d.get("score") or 0), str(d.get("label") or "")) for d in latest.get("dimensions") or []),
               default=(0, ""))
    weak_tip = ""
    if weak[0] and weak[0] < 70:
        weak_tip = ('<div class="tip">六维中最薄弱的是 <b>%s</b>（%.0f 分）——'
                    '把它作为下一次学习的改进重点，比追求总分更有效。</div>'
                    % (_esc(weak[1]), weak[0]))
    hero = f"""
<div class="kpis eval-kpis">{kpis}</div>
<div class="hero">
  <div class="ring" style="--p:{max(0.0, min(100.0, total)):.1f}">
    <div class="ring-in"><span>{total:.1f}</span><small>分</small></div>
  </div>
  <div class="hero-meta">
    <span class="grade{gcls}">{_esc(str(grade))}</span>
    <p class="headline">{_esc(str(latest.get('headline') or '--'))}</p>
    <p class="summary">{_esc(str(latest.get('summary') or ''))}</p>
    {encourage}
    <p class="hint">{_esc(meta)} · 评价来源：{'大模型智能体（按需取数）' if is_llm else '离线规则引擎'}</p>
  </div>
</div>
<div class="detail-grid">
  <section class="radar-box"><h3 class="sec-sm">六维能力雷达</h3>{_hex_radar_svg(latest.get('dimensions'))}</section>
  <div class="dims">{''.join(dims)}</div>
</div>
<div class="notes">
  {_notes('亮点', 'ok', latest.get('highlights'))}
  {_notes('待改进', 'warn', latest.get('issues'))}
  {_notes('下一步动作', 'accent', latest.get('actions'))}
</div>
{weak_tip}
<p class="hint">维度分数由可复现的规则口径给出（阈值集中在 config.py），大模型负责把数据讲成
可读的评价与行动建议；两者结合既可解释又有个性化。</p>
<div class="ask">
  <h3 class="sec-sm">追问 AI 教练</h3>
  <p class="hint">对这份评价有疑问？直接追问，例如「为什么专注占比只有这么多？」或「下一次怎么提到 80 分？」</p>
  <div class="ask-row">
    <input id="coachQ" maxlength="200" placeholder="输入你的问题…">
    <button id="coachBtn" onclick="askCoach()">发送</button>
  </div>
  <div class="coach-a" id="coachA" style="display:none"></div>
</div>
<script>
const EVAL_SID = {json.dumps(str(latest.get('session_id') or ''))};
async function askCoach(){{
  const q = document.getElementById('coachQ').value.trim();
  if (!q) return;
  const box = document.getElementById('coachA');
  const btn = document.getElementById('coachBtn');
  btn.disabled = true; box.style.display = 'block';
  box.textContent = '思考中…（未配置大模型时走离线规则引擎，会快很多）';
  try {{
    const r = await fetch('/api/evaluation/ask', {{method: 'POST',
      headers: {{'Content-Type': 'application/json'}},
      body: JSON.stringify({{question: q, session_id: EVAL_SID}})}});
    const d = await r.json();
    box.textContent = d.answer || d.error || '（无返回）';
  }} catch (e) {{ box.textContent = '请求失败：' + e.message; }}
  btn.disabled = false;
}}
document.getElementById('coachQ').addEventListener('keydown', e => {{ if (e.key === 'Enter') askCoach(); }});
</script>
"""

    trs = []
    for r in (rows or []):
        ts = time.strftime("%m-%d %H:%M", time.localtime(float(r.get("created_at") or 0)))
        rs = r.get("stats") or {}
        dur = rs.get("duration")
        dur_txt = ("%.0f 分钟" % (float(dur) / 60.0)) if dur else "-"
        fr = rs.get("focus_ratio")
        fr_txt = ("%.0f%%" % (float(fr) * 100)) if isinstance(fr, (int, float)) else "-"
        eng = "大模型" if r.get("engine") == "llm" else "规则"
        trs.append(
            '<tr><td><a href="/report/%s">%s</a></td><td>%s</td>'
            '<td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td class="hl">%s</td></tr>'
            % (_esc(str(r.get("session_id") or "")), _esc(str(r.get("session_id") or "")), ts,
               ("%.1f" % float(r["total_score"])) if r.get("total_score") is not None else "-",
               _esc(str(r.get("grade_label") or "-")),
               dur_txt, fr_txt, eng,
               _esc((r.get("headline") or "")[:48])))
    table = ("<table class='hist'><thead><tr><th>会话</th><th>生成时间</th><th>总分</th>"
             "<th>等级</th><th>时长</th><th>专注占比</th><th>来源</th><th>总评</th></tr></thead><tbody>%s</tbody></table>"
             % ("".join(trs) or
                "<tr><td colspan='8' class='empty'>暂无历史评价</td></tr>"))
    trend = _score_trend_svg(rows)
    trend_block = ""
    if trend:
        trend_block = ("<h2 class='sec'>历史总分走势</h2>"
                       "<section class='card trend-card'>" + trend + "</section>")

    # ---- 六维趋势：每个维度一条迷你折线（时间正序），并给出首末变化 ----
    chrono = [r for r in reversed(rows or []) if isinstance(r.get("dimensions"), list)]
    dim_rows = []
    if chrono and latest.get("dimensions"):
        for d in latest.get("dimensions") or []:
            key = d.get("key")
            label = str(d.get("label") or key or "")
            vals, sids = [], []
            for r in chrono:
                for x in r["dimensions"]:
                    if x.get("key") == key and x.get("score") is not None:
                        vals.append(float(x["score"]))
                        sids.append(str(r.get("session_id") or ""))
                        break
            if len(vals) >= 2:
                delta = vals[-1] - vals[0]
                dcol = "#4ade80" if delta >= 0 else "#fbbf24"
                dim_rows.append(
                    '<div class="dtrend"><span class="dname">%s</span>%s'
                    '<span class="dd"><b style="color:%s">%+.1f</b> 首末变化</span></div>'
                    % (_esc(label), _mini_spark_svg(vals), dcol, delta))
    dim_trend_block = ""
    if dim_rows:
        dim_trend_block = ("<h2 class='sec'>六维趋势（每维度随会话的变化）</h2>"
                           "<section class='card'><div class='dtrends'>%s</div>"
                           "<p class='legend' style='margin-top:8px'>折线为各维度分数随时间的走势；"
                           "持续下滑的维度值得警惕，稳定的短板则会拖住总分。</p></section>"
                           % "".join(dim_rows))

    # ---- 两次评价对比：内嵌 JSON（转义 </ 防止 </script> 提前闭合）----
    cmp_rows = []
    for r in (rows or []):
        ts = time.strftime("%m-%d %H:%M", time.localtime(float(r.get("created_at") or 0)))
        cmp_rows.append({
            "sid": str(r.get("session_id") or ""),
            "ts": ts,
            "total": r.get("total_score"),
            "dims": [{"key": x.get("key"), "label": x.get("label"), "score": x.get("score")}
                     for x in (r.get("dimensions") or []) if isinstance(x, dict)],
        })
    cmp_json = json.dumps(cmp_rows, ensure_ascii=False).replace("</", "<\\/")
    compare_block = ""
    if len(cmp_rows) >= 2:
        compare_block = f"""
<h2 class='sec'>评价对比（任选两次会话）</h2>
<section class='card'>
<div class="cmp-row">
  <select id="cmpA"></select>
  <span class="cmp-vs">vs</span>
  <select id="cmpB"></select>
</div>
<div id="cmpOut"></div>
<p class="legend" style="margin-top:8px">对比两次会话的六维分数与总分差异，定位「退步在哪个维度」；
配合六维趋势看长期，配合对比看单次。</p>
</section>
<script>
const CMP = {cmp_json};
const escH = s => String(s ?? '').replace(/[&<>"']/g, c => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c]));
function fillCmpSel(){{
  const a = document.getElementById('cmpA'), b = document.getElementById('cmpB');
  const opts = CMP.map((r, i) => `<option value="${{i}}">${{escH(r.sid.slice(-6))}} · ${{escH(r.ts)}} · ${{r.total == null ? '-' : r.total}}分</option>`).join('');
  a.innerHTML = opts; b.innerHTML = opts;
  a.value = 0; b.value = Math.min(1, CMP.length - 1);
  a.onchange = renderCmp; b.onchange = renderCmp;
  renderCmp();
}}
function renderCmp(){{
  const ra = CMP[+document.getElementById('cmpA').value] || {{}};
  const rb = CMP[+document.getElementById('cmpB').value] || {{}};
  const dims = ra.dims || [];
  const dimB = {{}};
  (rb.dims || []).forEach(x => {{ dimB[x.key] = x; }});
  const row = x => {{
    const va = x.score, vb = (dimB[x.key] || {{}}).score;
    const d = (va != null && vb != null) ? (vb - va) : null;
    const dTxt = d == null ? '--' : (d >= 0 ? '+' : '') + d.toFixed(1);
    const dCol = d == null ? 'var(--dim)' : (d >= 0 ? '#4ade80' : '#fbbf24');
    return `<tr><td>${{escH(x.label)}}</td><td>${{va == null ? '-' : va}}</td>` +
      `<td>${{vb == null ? '-' : vb}}</td><td style="color:${{dCol}};font-weight:700">${{dTxt}}</td></tr>`;
  }};
  const tot = (ra.total != null && rb.total != null) ? rb.total - ra.total : null;
  const totTxt = tot == null ? '--' : (tot >= 0 ? '+' : '') + tot.toFixed(1);
  const totCol = tot == null ? 'var(--dim)' : (tot >= 0 ? '#4ade80' : '#fbbf24');
  document.getElementById('cmpOut').innerHTML =
    `<table class='hist' style="margin-top:10px"><thead><tr><th>维度</th>` +
    `<th>${{escH(ra.sid.slice(-6))}}（${{escH(ra.ts)}}）</th>` +
    `<th>${{escH(rb.sid.slice(-6))}}（${{escH(rb.ts)}}）</th><th>变化</th></tr></thead><tbody>` +
    dims.map(row).join('') +
    `<tr><td><b>总分</b></td><td><b>${{ra.total == null ? '-' : ra.total}}</b></td>` +
    `<td><b>${{rb.total == null ? '-' : rb.total}}</b></td>` +
    `<td style="color:${{totCol}};font-weight:800">${{totTxt}}</td></tr></tbody></table>`;
}}
fillCmpSel();
</script>"""

    return _evaluation_shell("AI 学习评价", "会话结束自动生成 · 规则评价 + 智能体评价",
                             hero + trend_block + dim_trend_block + compare_block
                             + "<h2 class='sec'>评价历史</h2>" + table)

def _evaluation_shell(title, sub, body):
    """AI 评价页外壳（与全站顶栏/配色一致）。"""
    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" href="/static/img/favicon.svg" type="image/svg+xml">
{pages.CSS_LINK}
<title>慧眸认知 · {title}</title>
<style>
.kpis {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(170px,1fr)); gap:12px; margin:14px 0 4px; }}
.kpi {{ background:linear-gradient(180deg,var(--card),var(--card-2)); border:1px solid var(--line);
       border-radius:12px; padding:12px 15px; }}
.kpi .v {{ font-size:23px; font-weight:800; color:var(--accent-2); font-variant-numeric:tabular-nums; }}
.kpi .l {{ color:var(--muted); font-size:12.5px; margin-top:2px; }}
.kpi .s {{ color:var(--dim); font-size:11.5px; margin-top:4px; }}
.hero {{ display:flex; gap:22px; align-items:center; margin:16px 0 8px; }}
.ring {{ --p:0; width:126px; height:126px; border-radius:50%; flex:0 0 126px; display:grid; place-items:center;
  background: conic-gradient(var(--accent-2) calc(var(--p) * 1%), var(--card-2) 0); }}
.ring-in {{ width:102px; height:102px; border-radius:50%; background:var(--card); display:grid; place-items:center;
  grid-auto-flow:column; gap:2px; align-content:center; }}
.ring-in span {{ font-size:36px; font-weight:800; color:var(--accent-2); }}
.ring-in small {{ font-size:12px; color:var(--muted); align-self:end; padding-bottom:6px; }}
.hero-meta {{ min-width:0; }}
.grade {{ display:inline-block; font-size:13px; font-weight:700; padding:2px 12px; border-radius:999px;
  color:#04121a; background:linear-gradient(135deg,#22d3ee,var(--accent-2)); margin-bottom:8px; }}
.grade.fair {{ background:linear-gradient(135deg,#fbbf24,#f59e0b); }}
.grade.weak {{ background:linear-gradient(135deg,#fb7185,#ef4444); }}
.headline {{ margin:0 0 6px; font-size:15px; font-weight:600; line-height:1.6; }}
.summary {{ margin:0 0 6px; font-size:13.5px; color:var(--text); opacity:.88; line-height:1.85; }}
.encourage {{ margin:0 0 6px; font-size:13.5px; color:#86efac; line-height:1.8; }}
.hint {{ color:var(--muted); font-size:12.5px; line-height:1.85; }}
.detail-grid {{ display:grid; grid-template-columns:270px 1fr; gap:18px; align-items:start; margin:14px 0 4px; }}
.radar-box {{ background:linear-gradient(180deg,var(--card),var(--card-2)); border:1px solid var(--line);
             border-radius:14px; padding:12px; }}
.sec-sm {{ font-size:13.5px; margin:0 0 6px; color:var(--text); }}
.dims {{ display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:10px 22px; margin:0; }}
.dim {{ display:grid; grid-template-columns:66px 1fr 46px; align-items:center; gap:10px; }}
.dname {{ font-size:13px; }}
.dbar {{ height:9px; border-radius:5px; background:var(--card-2); border:1px solid var(--line); overflow:hidden; }}
.dbar i {{ display:block; height:100%; border-radius:5px; background:linear-gradient(90deg,#16a34a,#4ade80); }}
.dbar i.mid {{ background:linear-gradient(90deg,#d97706,#fbbf24); }}
.dbar i.low {{ background:linear-gradient(90deg,#dc2626,#f87171); }}
.dval {{ font-size:13px; text-align:right; font-variant-numeric:tabular-nums; }}
.ddetail {{ grid-column:1/-1; font-size:11.5px; color:var(--dim); margin:-2px 0 4px 76px; }}
.notes {{ display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:12px; margin:18px 0 10px; }}
.note {{ background:linear-gradient(180deg,var(--card),var(--card-2)); border:1px solid var(--line); border-radius:14px; padding:12px 14px; }}
.ntitle {{ display:inline-block; font-size:12px; font-weight:700; padding:2px 10px; border-radius:999px; margin-bottom:7px; }}
.ntitle.ok {{ color:#86efac; background:rgba(34,197,94,.14); }}
.ntitle.warn {{ color:#fcd34d; background:rgba(245,158,11,.14); }}
.ntitle.accent {{ color:#7dd3fc; background:rgba(56,189,248,.14); }}
.note ul {{ margin:0; padding-left:17px; }}
.note li {{ font-size:13px; line-height:1.8; margin-bottom:4px; }}
.tip {{ background:var(--card-2); border-left:3px solid var(--accent); border-radius:10px; padding:10px 14px;
       font-size:13.5px; margin:10px 0; line-height:1.8; }}
.ask {{ background:linear-gradient(180deg,var(--card),var(--card-2)); border:1px solid var(--line);
       border-radius:14px; padding:14px 16px; margin:16px 0 8px; }}
.ask-row {{ display:flex; gap:8px; margin-top:8px; }}
.ask-row input {{ flex:1; background:var(--card-2); border:1px solid var(--line); color:var(--text);
                 border-radius:10px; padding:9px 12px; font-size:13.5px; outline:none; }}
.ask-row input:focus {{ border-color:#22d3ee; }}
.ask-row button {{ background:linear-gradient(135deg,#22d3ee,var(--accent-2)); color:#06121a; font-weight:700;
                  border:none; border-radius:10px; padding:9px 18px; cursor:pointer; font-family:inherit; }}
.ask-row button:disabled {{ opacity:.5; cursor:default; }}
.coach-a {{ margin-top:10px; background:var(--card-2); border:1px solid var(--line); border-radius:10px;
           padding:11px 13px; font-size:13.5px; line-height:1.9; white-space:pre-wrap; }}
.sec {{ font-size:16px; margin:24px 0 8px; }}
.trend-card {{ padding:14px 16px; }}
.dtrends {{ display:grid; grid-template-columns:repeat(auto-fill,minmax(230px,1fr)); gap:10px; }}
.dtrend {{ background:var(--card-2); border:1px solid var(--line); border-radius:12px; padding:10px 12px;
          display:grid; grid-template-columns:64px 1fr; gap:6px; align-items:center; }}
.dtrend .dname {{ font-size:12.5px; color:var(--muted); }}
.dtrend .dd {{ grid-column:1/-1; font-size:11.5px; color:var(--dim); }}
.cmp-row {{ display:flex; align-items:center; gap:10px; flex-wrap:wrap; }}
.cmp-row select {{ background:var(--card-2); border:1px solid var(--line); color:var(--text);
                  border-radius:10px; padding:8px 10px; font-size:13px; outline:none; max-width:280px; }}
.cmp-row select:focus {{ border-color:#22d3ee; }}
.cmp-vs {{ color:var(--accent-2); font-weight:800; }}
td.hl {{ color:var(--text); }}
@media (max-width:820px) {{ .detail-grid {{ grid-template-columns:1fr; }} .dims, .notes {{ grid-template-columns:1fr; }} }}
</style></head><body>
{pages.topbar("evaluation")}
<div class="page">
<div class="page-head">
  <div><h1>{title}</h1><p class="meta">{sub}</p></div>
</div>
{body}
</div></body></html>"""

def _hex_radar_svg(dims):
    """六维能力雷达（AI 评价页）：dims=[{label, score}]，纯 SVG 无 JS 依赖。"""
    pts = [d for d in (dims or []) if isinstance(d, dict)][:6]
    if len(pts) < 3:
        return ""
    cx = cy = 95.0
    r = 62.0
    n = len(pts)

    def _xy(i, frac):
        ang = -math.pi / 2 + 2 * math.pi * i / n
        return cx + r * frac * math.cos(ang), cy + r * frac * math.sin(ang)

    rings = "".join(
        '<polygon points="%s" fill="none" stroke="var(--line)" stroke-width="1"/>' %
        " ".join("%.1f,%.1f" % _xy(i, frac) for i in range(n))
        for frac in (0.25, 0.5, 0.75, 1.0))
    axes = "".join(
        '<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="var(--line)" stroke-width="1"/>'
        % (cx, cy, _xy(i, 1.0)[0], _xy(i, 1.0)[1]) for i in range(n))
    poly, dots, labels = [], [], []
    for i, d in enumerate(pts):
        v = max(0.0, min(100.0, float(d.get("score") or 0.0)))
        p = _xy(i, max(0.07, v / 100.0))
        poly.append("%.1f,%.1f" % p)
        dots.append('<circle cx="%.1f" cy="%.1f" r="2.6" fill="#2dd4bf"/>' % p)
        lx, ly = _xy(i, 1.24)
        anchor = "middle" if abs(lx - cx) <= 8 else ("end" if lx < cx else "start")
        color = "#4ade80" if v >= 75 else ("#fbbf24" if v >= 55 else "#f87171")
        labels.append(
            '<text x="%.1f" y="%.1f" text-anchor="%s" font-size="10.5" fill="var(--muted)">%s</text>'
            '<text x="%.1f" y="%.1f" text-anchor="%s" font-size="10.5" font-weight="700" fill="%s">%.0f</text>'
            % (lx, ly, anchor, _esc(str(d.get("label") or "")),
               lx, ly + 12, anchor, color, v))
    value = '<polygon points="%s" fill="rgba(45,212,191,.18)" stroke="#2dd4bf" stroke-width="2" stroke-linejoin="round"/>' % " ".join(poly)
    return ('<svg viewBox="0 0 190 190" style="width:230px;max-width:100%;display:block;margin:0 auto">'
            + rings + axes + value + "".join(dots) + "".join(labels) + "</svg>")

def _mini_spark_svg(values, w=150, h=34, color="#2dd4bf"):
    """无坐标轴迷你折线（维度趋势用），样本 <2 返回空串。"""
    seq = [float(v) for v in (values or []) if v is not None]
    if len(seq) < 2:
        return ""
    lo, hi = min(seq), max(seq)
    span = max(1e-6, hi - lo)
    pts = []
    for i, v in enumerate(seq):
        x = 3 + (w - 6) * i / (len(seq) - 1)
        y = 3 + (h - 6) * (1 - (v - lo) / span)
        pts.append("%.1f,%.1f" % (x, y))
    return (f'<svg viewBox="0 0 {w} {h}" width="{w}" height="{h}">'
            f'<polyline points="{" ".join(pts)}" fill="none" stroke="{color}" '
            f'stroke-width="2" stroke-linejoin="round"/></svg>')

def _score_trend_svg(rows, w=640, h=120):
    """评价历史总分走势（按时间正序的迷你面积图），样本 <2 条返回空。"""
    seq = [float(r["total_score"]) for r in reversed(rows or [])
           if r.get("total_score") is not None]
    if len(seq) < 2:
        return ""
    lo, hi = min(seq), max(seq)
    pad = max(4.0, (hi - lo) * 0.18)
    lo_p = max(0.0, lo - pad)
    span = max(1e-6, (hi + pad) - lo_p)
    pts = []
    for i, v in enumerate(seq):
        x = 10 + (w - 20) * i / (len(seq) - 1)
        y = 10 + (h - 44) * (1 - (v - lo_p) / span)
        pts.append((x, y))
    line = " ".join("%.1f,%.1f" % p for p in pts)
    area = ("M%.1f,%.1f " % (pts[0][0], h - 26)
            + " ".join("L%.1f,%.1f" % p for p in pts)
            + " L%.1f,%.1f Z" % (pts[-1][0], h - 26))
    dots = "".join('<circle cx="%.1f" cy="%.1f" r="3" fill="#0b1220" stroke="#2dd4bf" stroke-width="2"/>' % p
                   for p in pts)
    first, last = seq[0], seq[-1]
    best = max(seq)
    return f"""<svg viewBox="0 0 {w} {h}" style="width:100%;height:auto">
<polygon points="{area}" fill="rgba(45,212,191,.12)"/>
<polyline points="{line}" fill="none" stroke="#2dd4bf" stroke-width="2.2" stroke-linejoin="round"/>
{dots}
<text x="{pts[0][0]:.1f}" y="{h - 10}" text-anchor="start" font-size="11" fill="var(--dim)">首次 {first:.1f}</text>
<text x="{w - 10:.1f}" y="{h - 10}" text-anchor="end" font-size="11" fill="var(--accent-2)">最新 {last:.1f}</text>
<text x="{(pts[0][0] + pts[-1][0]) / 2:.1f}" y="{h - 10}" text-anchor="middle" font-size="11" fill="var(--dim)">最高 {best:.1f}</text>
</svg>"""

def register(ctx: "AppContext") -> APIRouter:
    """挂载本域全部路由（源自 app.py 闭包，行为不变）。"""
    router = APIRouter()
    cfg = ctx.cfg
    store = ctx.store
    manager = ctx.manager

    @router.get("/api/coach/status")
    async def coach_status():
        return coach.status(cfg)

    @router.post("/api/coach/chat")
    async def coach_chat(request: Request):
        body = {}
        try:
            b = await request.json()
            if isinstance(b, dict):
                body = b
        except Exception:
            pass
        question = str(body.get("question") or body.get("message") or "").strip()[:300]
        if not question:
            return {"ok": False, "error": "请输入问题"}
        sid = str(body.get("session_id") or "").strip()
        # 智能体服务注入：实时状态 / 动作执行 / 模型卡片
        res = await asyncio.to_thread(coach.answer, store, cfg, sid, question,
                                      ctx.agent_services())
        return {"ok": True, **res}

    @router.post("/api/coach/reset")
    async def coach_reset(request: Request):
        """清空教练的多轮对话记忆（body 可带 session_id，缺省清空全部）。"""
        sid = ""
        try:
            b = await request.json()
            if isinstance(b, dict):
                sid = str(b.get("session_id") or "").strip()
        except Exception:
            pass
        coach.reset_history(sid or None)
        return {"ok": True}

    @router.post("/api/coach/chat/stream")
    async def coach_chat_stream(request: Request):
        """流式教练问答：NDJSON（每行一个 json 事件），同步 generator 在
        starlette 线程池迭代；answer 内部负责异常回退与历史追加的收尾语义。"""
        body = {}
        try:
            b = await request.json()
            if isinstance(b, dict):
                body = b
        except Exception:
            pass
        question = str(body.get("question") or body.get("message") or "").strip()[:300]
        sid = str(body.get("session_id") or "").strip()
        # 教练多轮记忆键：thread_id 优先，缺省回退 session_id or "global"
        thread_id = str(body.get("thread_id") or "").strip() or sid or "global"

        def _ndjson(events):
            for ev in events:
                yield json.dumps(ev, ensure_ascii=False) + "\n"

        if not question:
            return StreamingResponse(
                _ndjson([{"type": "error", "error": "请输入问题"}]),
                media_type="application/x-ndjson")

        def _events():
            return coach.answer_stream(store, cfg, sid, question, ctx.agent_services(),
                                       thread_key=thread_id)

        return StreamingResponse(_ndjson(_events()),
                                 media_type="application/x-ndjson")

    @router.get("/api/coach/plan")
    async def coach_plan_get():
        """读取持久化的学习计划（无则为 null）。"""
        plan = await asyncio.to_thread(coach.load_plan)
        return {"ok": True, "plan": plan}

    @router.post("/api/coach/plan/generate")
    async def coach_plan_generate():
        """生成学习计划：LLM 优先，失败回退规则引擎；生成即落盘。"""
        plan = await asyncio.to_thread(coach.generate_plan, store, cfg, "")
        return {"ok": True, "plan": plan}

    @router.put("/api/coach/plan")
    @router.post("/api/coach/plan")  # 同路径 POST 别名（前端兼容）
    async def coach_plan_put(request: Request):
        """保存学习计划（body {items:[{id?,text,tag,done}]}）；非法 body 400。"""
        try:
            body = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail="请求体必须是 JSON") from exc
        try:
            plan = await asyncio.to_thread(coach.save_plan, body if isinstance(body, dict) else {})
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "plan": plan}

    @router.delete("/api/coach/plan")
    async def coach_plan_delete():
        """删除学习计划（plan.json）。"""
        await asyncio.to_thread(coach.clear_plan)
        return {"ok": True}

    @router.get("/coach", response_class=HTMLResponse)
    async def coach_page():
        """AI 教练工作台：优先返回已构建静态页；未构建时给标准化降级提示页。"""
        index = app_config.STATIC_DIR / "coach" / "index.html"
        if index.is_file():
            return FileResponse(index)
        return HTMLResponse(
            """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" href="/static/img/favicon.svg" type="image/svg+xml">
""" + pages.CSS_LINK + """
<title>慧眸认知 · AI 教练</title>
<style>
body { margin:0; background:var(--bg); color:var(--text); font-family:"Microsoft YaHei",sans-serif; }
.page { max-width:760px; margin:0 auto; padding:28px 20px 60px; }
.card { background:var(--card); border:1px solid var(--line); border-radius:16px; padding:20px 24px; margin-top:16px; line-height:1.8; }
.card h2 { font-size:18px; margin:0 0 10px; }
.card code { background:var(--card-2); border:1px solid var(--line); border-radius:6px; padding:2px 6px; }
.card a { color:#22d3ee; }
</style></head>
<body>""" + pages.topbar(active="coach") + """
<div class="page"><div class="card">
<h2>AI 教练工作台尚未构建</h2>
<p>前端静态产物 <code>static/coach/index.html</code> 还不存在。请在项目根目录执行：</p>
<p><code>cd frontend &amp;&amp; npm install &amp;&amp; npm run build</code></p>
<p>构建完成后刷新本页即可使用 AI 教练工作台（流式对话 / 学习计划 / 快捷提问）。</p>
<p>当前仍可通过 <a href="/evaluation">AI 评价</a> 查看每次学习的评价报告。</p>
</div></div></body></html>""")

    @router.get("/evaluation", response_class=HTMLResponse)
    async def evaluation_page():
        """AI 评价页：最近一次评价详情 + 历史评价列表。"""
        rows = await asyncio.to_thread(store.list_evaluations, 30)
        latest = await asyncio.to_thread(evaluation.current, store, None)
        return HTMLResponse(_evaluation_html(rows, latest))

    @router.get("/api/evaluation/current")
    async def evaluation_current():
        """当前（无则最近一次）会话的 AI 评价。"""
        sid = manager.session_id
        if not sid:
            rows = store.list_sessions(1)
            sid = rows[0]["id"] if rows else None
        ev = await asyncio.to_thread(evaluation.current, store, sid)
        return {"ok": True, "evaluation": ev, "session_id": sid}

    @router.get("/api/evaluation/{sid}")
    async def evaluation_detail(sid: str):
        ev = await asyncio.to_thread(evaluation.current, store, sid)
        if ev is None:
            raise HTTPException(status_code=404, detail="该会话暂无评价")
        return {"ok": True, "evaluation": ev}

    @router.get("/api/evaluation")
    async def evaluation_list():
        """最近的评价列表（历史）。"""
        rows = await asyncio.to_thread(store.list_evaluations, 30)
        return {"ok": True, "evaluations": rows}

    @router.post("/api/evaluation/generate")
    async def evaluation_generate(request: Request):
        """手动重新生成评价（等待智能体返回）。"""
        body = {}
        try:
            b = await request.json()
            if isinstance(b, dict):
                body = b
        except Exception:
            pass
        sid = str(body.get("session_id") or "").strip() or manager.session_id or None
        ev = await asyncio.to_thread(evaluation.regenerate, store, cfg, sid,
                                     ctx.agent_services())
        if ev is None:
            return {"ok": False, "error": "暂无可评价的已结束会话"}
        return {"ok": True, "evaluation": ev}

    @router.post("/api/evaluation/ask")
    async def evaluation_ask(request: Request):
        """基于本次评价追问 AI 教练（走同一套智能体工具链）。"""
        body = {}
        try:
            b = await request.json()
            if isinstance(b, dict):
                body = b
        except Exception:
            pass
        question = str(body.get("question") or "").strip()[:300]
        if not question:
            return {"ok": False, "error": "请输入问题"}
        sid = str(body.get("session_id") or "").strip() or manager.session_id or ""
        res = await asyncio.to_thread(coach.answer, store, cfg, sid, question,
                                      ctx.agent_services())
        return {"ok": True, **res}

    return router
