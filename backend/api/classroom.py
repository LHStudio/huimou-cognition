"""课堂大屏域——由 backend/app.py create_app 拆出。

路由与模板语义与拆分前一致；共享资源经 AppContext 解构注入，
闭包捕获的变量名（cfg/store/manager/...）保持不变。"""

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from backend import pages
from backend.api._ctx import AppContext


def _classroom_html():
    """教师端课堂模式页面：多脸逐人注意力分布（实时轮询）。"""
    return """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" href="/static/img/favicon.svg" type="image/svg+xml">""" + pages.CSS_LINK + """
<title>慧眸认知 · 课堂模式（教师端）</title>
<style>
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font-family:"Microsoft YaHei",system-ui,sans-serif;
     padding:0}
.page{max-width:1180px;margin:0 auto;padding:26px 20px 0}
h1{font-size:22px;margin:0 0 4px}
.meta{color:var(--muted);font-size:13px;line-height:1.8}
a{color:#22d3ee;text-decoration:none}
.controls{display:flex;flex-wrap:wrap;gap:10px;align-items:center;margin:16px 0}
button{background:var(--card-hover);color:var(--text);border:1px solid var(--line);border-radius:10px;
       padding:9px 16px;font-size:13px;cursor:pointer}
button:hover{border-color:#22d3ee;color:#22d3ee}
button.primary{background:#0ea5b7;border-color:#0ea5b7;color:#fff}
button.primary:hover{background:#22d3ee;color:#062a33}
button:disabled{opacity:.45;cursor:default}
input{width:64px;background:var(--card-2);border:1px solid var(--line);color:var(--text);border-radius:10px;
      padding:9px 10px;font-size:13px;outline:none}
#status{color:var(--muted);font-size:13px}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin:14px 0}
.kpi{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:14px 16px}
.kpi-value{font-size:26px;font-weight:700;color:var(--accent-2)}
.kpi-label{color:var(--muted);font-size:13px;margin-top:2px}
.card{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:16px 18px;margin-bottom:14px}
.card h2{font-size:15px;margin:0 0 10px}
.distbar{display:flex;height:18px;border-radius:999px;overflow:hidden;background:var(--card-2)}
.distbar i{height:100%;transition:width .4s}
.legend{display:flex;gap:14px;flex-wrap:wrap;margin-top:8px;color:var(--muted);font-size:12.5px}
.legend b{color:var(--text);font-weight:600}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(250px,1fr));gap:12px}
.podium{text-align:center;background:var(--card-2);border:1px solid var(--line);border-radius:10px;
       padding:7px 0;letter-spacing:10px;color:var(--muted);font-size:13px;margin-bottom:14px}
.seat-row{display:grid;grid-template-columns:56px repeat(3,1fr);gap:12px;margin-bottom:12px;align-items:stretch}
.row-tag{color:var(--dim);font-size:12px;display:flex;align-items:center}
.att{width:100%;border-collapse:collapse;font-size:13px;margin-top:6px}
.att th,.att td{padding:8px 10px;border-bottom:1px solid var(--line);text-align:left}
.att th{color:var(--muted);font-weight:500;font-size:12.5px}
.att td.on{color:var(--accent-2)}
.att td.off{color:var(--dim)}
.seat{background:var(--card-2);border:1px solid var(--line);border-radius:14px;padding:14px}
.tline{width:100%;height:110px;display:block}
.risk-list{display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:10px}
.risk-item{background:var(--card-2);border:1px solid #ef444455;border-radius:12px;padding:10px 13px;font-size:13px}
.risk-item b{font-size:14px}
.risk-item .why{color:#fca5a5;margin-top:4px;line-height:1.7}
.risk-item.ok{border-color:#22c55e66}
.risk-item.ok .why{color:#86efac}
.summary-line{color:var(--muted);font-size:12.5px;margin-top:8px;line-height:1.8}
.logbox{max-height:220px;overflow-y:auto;font-size:12.5px;line-height:1.9}
.logbox .lg{display:flex;gap:8px;padding:5px 8px;border-bottom:1px dashed var(--line)}
.logbox .lg .t{color:var(--dim);flex:none}
.logbox .lg.act{color:#fca5a5}
.logbox .lg.rec{color:#86efac}
.seat.risk{border-color:#ef444488;box-shadow:0 0 0 1px #ef444433 inset}
.seat .top{display:flex;justify-content:space-between;align-items:baseline}
.seat .name{font-size:15px;font-weight:600}
.seat .seatid{color:var(--dim);font-size:12px}
.seat .score{font-size:30px;font-weight:700;margin:6px 0 2px}
.seat .row{display:flex;justify-content:space-between;color:var(--muted);font-size:12.5px;margin-top:4px}
.chip{display:inline-block;padding:2px 10px;border-radius:999px;font-size:12px;
      border:1px solid var(--line)}
.chip.focused{color:#22c55e;border-color:#22c55e88}
.chip.normal{color:#38bdf8;border-color:#38bdf888}
.chip.distracted{color:#f59e0b;border-color:#f59e0b88}
.chip.fatigued{color:#a78bfa;border-color:#a78bfa88}
.chip.away{color:var(--dim)}
.chip.off{color:var(--dim);border-style:dashed}
.spark{margin-top:8px}
.empty{color:var(--muted);font-size:13.5px;line-height:2}
</style></head><body>""" + pages.topbar("classroom") + """<div class="page">
<h1>课堂模式 · 教师端</h1>
<p class="meta">多脸逐人注意力统计：演示模式为 6 人教室模拟（每人独立剧本、同一套真实评分链路）；
摄像头模式逐人统计同框人脸（主脸 + 检测到的其他人脸）。数据仅数值汇总，不含画面。</p>

<div class="controls">
  <span>课堂人数</span><input id="seats" type="number" min="1" max="9" value="6">
  <button class="primary" id="startBtn" onclick="startClass()">开始课堂</button>
  <button id="stopBtn" onclick="stopClass()">结束课堂</button>
  <span id="status">未开始</span>
</div>

<div class="kpis">
  <div class="kpi"><div class="kpi-value" id="kPresent">--</div><div class="kpi-label">在场人数</div></div>
  <div class="kpi"><div class="kpi-value" id="kAvg">--</div><div class="kpi-label">班级平均注意力</div></div>
  <div class="kpi"><div class="kpi-value" id="kFocus">--</div><div class="kpi-label">专注率（当前专注人数占比）</div></div>
  <div class="kpi"><div class="kpi-value" id="kRisk">--</div><div class="kpi-label">需关注人数</div></div>
  <div class="kpi"><div class="kpi-value" id="kArrived">--</div><div class="kpi-label">到课人数（累计签到）</div></div>
  <div class="kpi"><div class="kpi-value" id="kDur">--</div><div class="kpi-label">课堂时长</div></div>
</div>

<section class="card">
  <h2>班级状态分布</h2>
  <div class="distbar" id="distbar"></div>
  <div class="legend" id="legend"></div>
</section>

<section class="card">
  <h2>班级平均注意力时间线 <span class="chip" style="margin-left:8px">近 8 分钟</span></h2>
  <div id="timeline"><div class="empty">开始课堂后自动记录班级均分走势。</div></div>
</section>

<section class="card">
  <h2>重点关注</h2>
  <div class="risk-list" id="riskList"><div class="empty">开始课堂后，状态不佳的学生会出现在这里。</div></div>
</section>

<section class="card">
  <h2>课堂事件流 <span class="chip" id="evCount" style="margin-left:8px">0</span></h2>
  <div class="logbox" id="evLog"><div class="lg"><span class="t">--:--:--</span>学生进入/离开「需关注」状态时会记录在此，并随课堂小结 CSV 一并导出。</div></div>
</section>

<section class="card">
  <h2>逐人注意力（座位布局视图）</h2>
  <div id="grid"><div class="empty">点击「开始课堂」启动逐人统计。</div></div>
  <div class="summary-line" id="sumLine"></div>
</section>

<section class="card">
  <h2>考勤签到 <span class="chip" id="attSummary" style="margin-left:8px">—</span>
    <button style="float:right" onclick="exportCsv()">导出课堂小结 CSV</button></h2>
  <table class="att"><thead><tr><th>座位</th><th>姓名</th><th>签到时间</th><th>累计在场</th><th>专注占比</th><th>状态</th></tr></thead>
  <tbody id="attRows"><tr><td colspan="6" class="empty">点击「开始课堂」后自动记录签到。</td></tr></tbody></table>
</section>

<script>
const COLORS = {focused:'#22c55e', normal:'#38bdf8', distracted:'#f59e0b',
                fatigued:'#a78bfa', away:'var(--dim)'};
const LABELS = {focused:'专注', normal:'一般', distracted:'分心', fatigued:'疲劳', away:'离开'};
let timer = null, lastBoard = null;
let avgHist = [];        // 班级均分时间线样本 {t, v}
let classStart = null;   // 课堂开始时间（秒）

function esc(s){ return String(s == null ? '' : s).replace(/[&<>"]/g,
  c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c])); }

function drawTimeline(){
  if (avgHist.length < 2){ return; }
  const W = 900, H = 110, padL = 30, padR = 8, padT = 8, padB = 18;
  const t0 = avgHist[0].t, t1 = Math.max(avgHist[avgHist.length-1].t, t0 + 30);
  const span = Math.max(1, t1 - t0);
  const x = t => padL + (W - padL - padR) * (t - t0) / span;
  const y = v => padT + (H - padT - padB) * (1 - Math.max(0, Math.min(100, v)) / 100);
  const pts = avgHist.map(p => x(p.t).toFixed(1) + ',' + y(p.v).toFixed(1)).join(' ');
  const area = 'M' + x(t0).toFixed(1) + ',' + (H - padB) + ' L' +
    avgHist.map(p => x(p.t).toFixed(1) + ',' + y(p.v).toFixed(1)).join(' L') +
    ' L' + x(avgHist[avgHist.length-1].t).toFixed(1) + ',' + (H - padB) + ' Z';
  const grid = [25, 50, 75].map(g =>
    '<line x1="' + padL + '" y1="' + y(g) + '" x2="' + (W - padR) + '" y2="' + y(g) +
    '" stroke="var(--line-soft)" stroke-dasharray="3 4"/>' +
    '<text x="2" y="' + (y(g) + 3) + '" font-size="9" fill="var(--dim)">' + g + '</text>').join('');
  const last = avgHist[avgHist.length - 1];
  document.getElementById('timeline').innerHTML =
    '<svg class="tline" viewBox="0 0 ' + W + ' ' + H + '" preserveAspectRatio="none">' +
    grid +
    '<polygon points="' + area + '" fill="rgba(34,211,238,.10)"/>' +
    '<polyline points="' + pts + '" fill="none" stroke="#22d3ee" stroke-width="2"/>' +
    '<circle cx="' + x(last.t).toFixed(1) + '" cy="' + y(last.v).toFixed(1) + '" r="3.5" fill="#22d3ee"/>' +
    '<text x="' + Math.min(W - 40, x(last.t) + 6).toFixed(1) + '" y="' + (y(last.v) - 6).toFixed(1) +
    '" font-size="11" font-weight="700" fill="#7dd3fc">' + last.v.toFixed(1) + '</text>' +
    '</svg>';
}

function renderRisk(rows){
  const box = document.getElementById('riskList');
  const risky = rows.filter(r => r.present &&
    (r.score < 55 || r.state === 'distracted' || r.state === 'fatigued'));
  // ---- 事件流：学生进入/离开需关注状态时记录（含原因）----
  const nowSet = new Set(risky.map(r => r.name + '|' + r.seat));
  if (!prevRiskySet.size) prevRiskySet = nowSet;   // 首帧不刷历史
  risky.forEach(r => {{
    const k = r.name + '|' + r.seat;
    if (prevRiskySet.has(k)) return;
    const why = [];
    if (r.state === 'distracted') why.push('分心');
    if (r.state === 'fatigued') why.push('疲劳');
    if (r.score < 55) why.push('均分 ' + r.score.toFixed(1));
    pushEv('⚠ ' + esc(r.name) + '（' + esc(r.seat) + '）进入需关注：' + why.join('/'), true);
  }});
  prevRiskySet.forEach(k => {{
    if (nowSet.has(k)) return;
    const nm = k.split('|')[0], st = k.split('|')[1];
    pushEv('✓ ' + esc(nm) + '（' + esc(st) + '）状态恢复', false);
  }});
  prevRiskySet = nowSet;

  if (!rows.length){
    box.innerHTML = '<div class="empty">开始课堂后，状态不佳的学生会出现在这里。</div>';
    return;
  }
  if (!risky.length){
    box.innerHTML = '<div class="risk-item ok"><b>全班状态良好</b>' +
      '<div class="why">没有学生需要重点关注，继续保持。</div></div>';
    return;
  }
  risky.sort((a, b) => a.score - b.score);
  box.innerHTML = risky.map(r => {
    const why = [];
    if (r.state === 'distracted') why.push('处于分心状态');
    if (r.state === 'fatigued') why.push('出现疲劳迹象');
    if (r.score < 55) why.push('平均注意力 ' + r.score.toFixed(1) + ' 分偏低');
    if ((r.focus_ratio || 0) < 0.4) why.push('专注占比仅 ' + Math.round(r.focus_ratio * 100) + '%');
    return '<div class="risk-item"><b>' + esc(r.name) + '（' + esc(r.seat) + '）</b>' +
      '<div class="why">' + why.join('；') + '</div></div>';
  }).join('');
}

let prevRiskySet = new Set();
let riskEvents = [];
function pushEv(html, warn){
  const box = document.getElementById('evLog');
  if (box.firstChild && box.firstChild.textContent.indexOf('记录在此') >= 0) box.innerHTML = '';
  const time = new Date().toTimeString().slice(0, 8);
  riskEvents.push({t: time, text: html, warn: !!warn});
  if (riskEvents.length > 200) riskEvents.shift();
  const div = document.createElement('div');
  div.className = 'lg' + (warn ? ' act' : ' rec');
  div.innerHTML = '<span class="t">' + time + '</span><span>' + html + '</span>';
  box.insertBefore(div, box.firstChild);
  while (box.children.length > 60) box.removeChild(box.lastChild);
  document.getElementById('evCount').textContent = riskEvents.length;
}

function exportCsv(){
  const b = lastBoard;
  if (!b || !b.rows || !b.rows.length){ alert('暂无课堂数据，先开始一次课堂。'); return; }
  const lines = ['座位,姓名,签到时间,累计在场(秒),专注占比(%),平均注意力,当前状态,是否到课'];
  b.rows.forEach(r => {
    const came = r.first_seen != null;
    const t = came ? new Date(r.first_seen * 1000).toTimeString().slice(0, 8) : '';
    lines.push([r.seat, r.name, t, Math.round(r.present_s || 0),
      Math.round((r.focus_ratio || 0) * 100),
      r.present ? r.score.toFixed(1) : '', r.present ? r.state_label : '', came ? '是' : '否'].join(','));
  });
  if (riskEvents.length) {
    lines.push('', '课堂事件流（需关注状态变化）', '时间,事件,类型');
    riskEvents.forEach(e => lines.push([e.t,
      '"' + e.text.replace(/&[a-z]+;/g, '').replace(/"/g, '""') + '"',
      e.warn ? '进入需关注' : '恢复'].join(',')));
  }
  const blob = new Blob(['\\ufeff' + lines.join('\\n')], {type: 'text/csv;charset=utf-8'});
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = '课堂小结_' + new Date().toISOString().slice(0, 10) + '.csv';
  a.click();
  URL.revokeObjectURL(a.href);
}

function sparkSvg(hist){
  if(!hist || hist.length < 2) return '';
  const W = 220, H = 40, n = hist.length;
  const pts = hist.map((v, i) =>
    ((W * i / (n - 1)).toFixed(1)) + ',' + (H - Math.max(0, Math.min(100, v)) / 100 * H).toFixed(1));
  return '<svg class="spark" viewBox="0 0 ' + W + ' ' + H + '" width="100%" height="40">' +
    '<polyline points="' + pts.join(' ') + '" fill="none" stroke="#22d3ee" stroke-width="2"/></svg>';
}

function seatCard(r){
  const risk = r.present && (r.score < 55 || r.state === 'distracted' || r.state === 'fatigued');
  const chip = r.present
    ? '<span class="chip ' + r.state + '">' + esc(r.state_label) + '</span>'
    : '<span class="chip off">未检测到</span>';
  const color = COLORS[r.state] || 'var(--text)';
  return '<div class="seat' + (risk ? ' risk' : '') + '">' +
    '<div class="top"><span class="name">' + esc(r.name) + '</span>' +
    '<span class="seatid">' + esc(r.seat) + (risk ? ' · 需关注' : '') + '</span></div>' +
    '<div class="score" style="color:' + color + '">' + (r.present ? r.score.toFixed(1) : '--') + '</div>' +
    chip +
    '<div class="row"><span>专注占比 ' + Math.round((r.focus_ratio || 0) * 100) + '%</span>' +
    '<span>分心 ' + Math.round(r.distracted_s || 0) + 's</span></div>' +
    sparkSvg(r.hist) + '</div>';
}

function render(b){
  const rows = b.rows || [];
  const dist = b.distribution || {};
  document.getElementById('kPresent').textContent = (b.present_count || 0) + ' / ' + (b.seats || 0);
  document.getElementById('kAvg').textContent = b.class_avg == null ? '--' : b.class_avg.toFixed(1);
  document.getElementById('kFocus').textContent = b.focus_ratio == null
    ? '--' : Math.round(b.focus_ratio * 100) + '%';
  document.getElementById('kRisk').textContent = (b.at_risk || []).length +
    ((b.at_risk || []).length ? '（' + b.at_risk.join('、') + '）' : '');
  const att = b.attendance || {};
  document.getElementById('kArrived').textContent = att.of
    ? att.arrived + ' / ' + att.of : '--';

  // 班级均分时间线（每 2s 采样，保留近 240 个样本 ≈ 8 分钟）
  if (b.active && b.class_avg != null) {
    const nowS = Date.now() / 1000;
    if (!classStart) {
      const firsts = rows.map(r => r.first_seen).filter(v => v != null);
      classStart = firsts.length ? Math.min(...firsts) : nowS;
    }
    if (!avgHist.length || nowS - avgHist[avgHist.length - 1].t >= 2) {
      avgHist.push({t: nowS, v: b.class_avg});
      if (avgHist.length > 240) avgHist.shift();
    }
    drawTimeline();
    document.getElementById('kDur').textContent = fmtPS(nowS - classStart);
  } else if (!b.active && classStart && avgHist.length) {
    document.getElementById('kDur').textContent = fmtPS(avgHist[avgHist.length - 1].t - classStart);
  }
  renderRisk(rows);

  const total = Object.values(dist).reduce((a, x) => a + x, 0) || 1;
  document.getElementById('distbar').innerHTML = Object.keys(LABELS).map(k =>
    dist[k] ? '<i style="width:' + (dist[k] / total * 100) + '%;background:' + COLORS[k] + '"></i>' : ''
  ).join('');
  document.getElementById('legend').innerHTML = Object.keys(LABELS).map(k =>
    '<span><b style="color:' + COLORS[k] + '">■</b> ' + LABELS[k] + ' ' + (dist[k] || 0) + '</span>'
  ).join('');

  // 座位布局视图：讲台在上方，每排 3 席（S1~S3 最前排），与教室方位一致
  const perRow = 3;
  let seatHtml = '<div class="podium">讲 台</div>';
  for (let i = 0; i < rows.length; i += perRow) {
    seatHtml += '<div class="seat-row"><span class="row-tag">第 ' + (i / perRow + 1) + ' 排</span>' +
      rows.slice(i, i + perRow).map(seatCard).join('') + '</div>';
  }
  document.getElementById('grid').innerHTML = rows.length
    ? seatHtml
    : '<div class="empty">暂无学生数据。</div>';

  const cameN = rows.filter(r => r.first_seen != null).length;
  document.getElementById('sumLine').textContent = rows.length
    ? '课堂小结：到课 ' + cameN + ' / ' + rows.length +
      ' · 班级平均 ' + (b.class_avg == null ? '--' : b.class_avg.toFixed(1)) + ' 分' +
      ' · 专注率 ' + (b.focus_ratio == null ? '--' : Math.round(b.focus_ratio * 100) + '%') +
      ' · 需关注 ' + (b.at_risk || []).length + ' 人'
    : '';

  // 考勤签到表
  document.getElementById('attSummary').textContent = att.of
    ? '到课 ' + att.arrived + ' / ' + att.of + '（' + Math.round((att.ratio || 0) * 100) + '%）' : '—';
  document.getElementById('attRows').innerHTML = rows.length
    ? rows.map(r => {
        const came = r.first_seen != null;
        const t = came ? new Date(r.first_seen * 1000).toTimeString().slice(0, 8) : '—';
        const ps = came ? fmtPS(r.present_s) : '—';
        const stCls = came ? (r.present ? 'on' : '') : 'off';
        return '<tr><td>' + esc(r.seat) + '</td><td>' + esc(r.name) + '</td>' +
          '<td class="' + stCls + '">' + t + '</td><td>' + ps + '</td>' +
          '<td>' + Math.round((r.focus_ratio || 0) * 100) + '%</td>' +
          '<td class="' + stCls + '">' + (came ? esc(r.state_label) : '未到课') + '</td></tr>';
      }).join('')
    : '<tr><td colspan="6" class="empty">暂无数据</td></tr>';

  document.getElementById('status').textContent = b.active
    ? '进行中 · ' + (b.mode === 'demo' ? '演示模式（6 人教室模拟）' : '摄像头模式') + ' · 已更新 ' +
      new Date((b.updated || 0) * 1000).toLocaleTimeString()
    : '已结束（显示最后一次统计）';
}

function fmtPS(s){
  s = Math.max(0, Math.round(s || 0));
  if (s < 60) return s + ' 秒';
  return Math.floor(s / 60) + ' 分 ' + (s % 60) + ' 秒';
}

async function refresh(){
  try{
    const b = await (await fetch('/api/classroom/board')).json();
    lastBoard = b;
    render(b);
  }catch(e){}
}

async function startClass(){
  const seats = parseInt(document.getElementById('seats').value || '6', 10);
  await fetch('/api/classroom/start', {method:'POST',
    headers:{'Content-Type':'application/json'}, body: JSON.stringify({seats: seats})});
  classStart = Date.now() / 1000;
  avgHist = [];
  prevRiskySet = new Set();
  riskEvents = [];
  if(timer) clearInterval(timer);
  timer = setInterval(refresh, 1500);
  refresh();
}

async function stopClass(){
  await fetch('/api/classroom/stop', {method:'POST'});
  if(timer){ clearInterval(timer); timer = null; }
  refresh();
}

refresh();
</script>
</div></body></html>"""

def _screen_html():
    """数据大屏：投影场景的极简实时视图（WebSocket 驱动）。"""
    return """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" href="/static/img/favicon.svg" type="image/svg+xml">""" + pages.CSS_LINK + """
<title>慧眸认知 · 数据大屏</title>
<style>
*{box-sizing:border-box}
body{margin:0;background:#070d18;color:var(--text);font-family:"Microsoft YaHei",system-ui,sans-serif;
     min-height:100vh;display:flex;flex-direction:column;overflow-x:hidden}
.top{display:flex;justify-content:flex-end;gap:18px;align-items:center;padding:12px 34px;
     border-bottom:1px solid #14203a;color:var(--muted);font-size:14px}
.datebox{margin-right:auto;color:#7dd3fc;font-weight:600}
.motto{color:var(--muted);font-size:13.5px;transition:opacity .6s}
.main{flex:1;display:grid;grid-template-columns:1.1fr 1fr 1fr;gap:18px;padding:22px 34px}
.main2{display:grid;grid-template-columns:1fr 1fr;gap:18px;padding:0 34px 22px}
@media(max-width:1100px){.main,.main2{grid-template-columns:1fr}}
.panel{background:#0c1626;border:1px solid #16233c;border-radius:20px;padding:22px 26px;
       display:flex;flex-direction:column;justify-content:center;gap:14px;
       transition:border-color .6s, box-shadow .6s, transform .6s}
.panel.spot{border-color:#2dd4bf88;box-shadow:0 0 30px #22d3ee22;transform:scale(1.012)}
#banner{position:fixed;top:0;left:50%;transform:translateX(-50%) translateY(-120%);
        z-index:50;display:flex;align-items:center;gap:12px;max-width:86vw;
        background:linear-gradient(135deg,#7f1d1d,#b91c1c);color:#fecaca;
        border:1px solid #ef4444;border-radius:0 0 16px 16px;padding:12px 26px;
        font-size:17px;font-weight:700;box-shadow:0 10px 40px #ef444455;
        transition:transform .45s ease}
#banner.show{transform:translateX(-50%) translateY(0)}
#banner.warn{background:linear-gradient(135deg,#78350f,#b45309);border-color:#f59e0b;color:#fde68a}
.big{display:flex;align-items:center;gap:30px;justify-content:center}
.ring{position:relative;width:250px;height:250px}
.ring svg{transform:rotate(-90deg)}
.ring .val{position:absolute;inset:0;display:flex;flex-direction:column;align-items:center;
     justify-content:center}
.ring .num{font-size:64px;font-weight:800;line-height:1}
.ring .lab{color:var(--muted);font-size:14px;margin-top:8px}
.statebox{text-align:left}
.statebox .st{font-size:44px;font-weight:800;line-height:1.2}
.statebox .sub{color:var(--muted);font-size:14px;margin-top:8px;line-height:1.9}
.kpirow{display:grid;grid-template-columns:1fr 1fr;gap:12px}
.kpi{background:#0a1220;border:1px solid #14203a;border-radius:14px;padding:12px 16px}
.kpi .v{font-size:26px;font-weight:700;color:var(--accent-2)}
.kpi .l{color:var(--muted);font-size:12.5px;margin-top:2px}
.panel h2{font-size:14px;margin:0;color:var(--muted);font-weight:500;letter-spacing:1px}
#events{display:flex;flex-direction:column;gap:8px;font-size:14px}
#events .ev{background:#0a1220;border-left:3px solid #22d3ee;border-radius:8px;
            padding:8px 12px;line-height:1.5}
#events .ev.warn{border-color:#f59e0b}
#events .ev.alert{border-color:#ef4444}
#events .ev.ok{border-color:#22c55e}
#events .ev .t{color:var(--dim);font-size:12px;margin-right:8px}
#week{display:flex;align-items:flex-end;gap:10px;height:150px}
#week .d{flex:1;display:flex;flex-direction:column;align-items:center;gap:6px;height:100%;
         justify-content:flex-end}
#week .bar{width:100%;border-radius:6px 6px 2px 2px;background:#164e63;min-height:4px}
#week .lb{color:var(--muted);font-size:11.5px}
#clock{font-size:15px;color:#7dd3fc}
.conn{width:9px;height:9px;border-radius:50%;background:#ef4444;display:inline-block;margin-right:6px}
.conn.on{background:#22c55e}
</style></head><body>""" + pages.topbar("screen") + """
<div id="banner"><span id="bannerIcon">⚠</span><span id="bannerText"></span></div>
<div class="top">
  <span class="datebox" id="dateBox">--</span>
  <span class="motto" id="motto"></span>
  <span><i class="conn" id="dot"></i><span id="connText">连接中…</span></span>
  <span id="clock">--:--:--</span>
  <button onclick="toggleSpot()" id="spotBtn"
    style="background:var(--card-hover);color:var(--text);border:1px solid var(--line);border-radius:8px;
    padding:6px 12px;cursor:pointer;font-size:13px">轮播聚焦</button>
  <button onclick="document.documentElement.requestFullscreen&&document.documentElement.requestFullscreen()"
    style="background:var(--card-hover);color:var(--text);border:1px solid var(--line);border-radius:8px;
    padding:6px 12px;cursor:pointer;font-size:13px">全屏</button>
</div>

<div class="main">
  <section class="panel">
    <div class="big">
      <div class="ring">
        <svg viewBox="0 0 250 250" width="250" height="250">
          <circle cx="125" cy="125" r="108" fill="none" stroke="#16233c" stroke-width="16"/>
          <circle id="ringFg" cx="125" cy="125" r="108" fill="none" stroke="#22d3ee"
            stroke-width="16" stroke-linecap="round" stroke-dasharray="678.6"
            stroke-dashoffset="678.6"/>
        </svg>
        <div class="val"><div class="num" id="score">--</div><div class="lab">注意力分数</div></div>
      </div>
      <div class="statebox">
        <div class="st" id="stateLabel">待机</div>
        <div class="sub" id="subInfo">等待会话开始…</div>
        <div class="sub" id="sessionInfo"></div>
        <div id="goalWrap" style="display:none;margin-top:8px;width:220px">
          <div style="height:8px;background:#14203a;border-radius:4px;overflow:hidden">
            <i id="goalBar" style="display:block;height:100%;width:0;border-radius:4px;
               background:linear-gradient(90deg,#22d3ee,#2dd4bf)"></i>
          </div>
          <div class="sub" id="goalTxt" style="margin-top:5px"></div>
        </div>
      </div>
    </div>
  </section>

  <section class="panel">
    <h2>关键指标</h2>
    <div class="kpirow">
      <div class="kpi"><div class="v" id="kStudy">--</div><div class="l">专注时长</div></div>
      <div class="kpi"><div class="v" id="kStreak">--</div><div class="l">连续专注</div></div>
      <div class="kpi"><div class="v" id="kRisk">--</div><div class="l">30s 分心风险</div></div>
      <div class="kpi"><div class="v" id="kExpr">--</div><div class="l">表情状态</div></div>
      <div class="kpi"><div class="v" id="kPom">--</div><div class="l">番茄钟</div></div>
      <div class="kpi"><div class="v" id="kGoal">--</div><div class="l">目标进度</div></div>
    </div>
    <h2>七维能力（实时雷达）</h2>
    <canvas id="radarC" height="150" style="width:100%;height:150px"></canvas>
    <h2>实时事件</h2>
    <div id="events"><div class="ev">等待事件…</div></div>
  </section>

  <section class="panel">
    <h2>近 7 天注意力</h2>
    <div id="week"></div>
    <div class="kpirow" style="margin-top:6px">
      <div class="kpi"><div class="v" id="kTodayFocus">--</div><div class="l">今日专注</div></div>
      <div class="kpi"><div class="v" id="kTodaySess">--</div><div class="l">今日会话</div></div>
      <div class="kpi"><div class="v" id="wAvg">--</div><div class="l">7 日均分</div></div>
      <div class="kpi"><div class="v" id="wFocus">--</div><div class="l">7 日专注(分钟)</div></div>
      <div class="kpi"><div class="v" id="wHour">--</div><div class="l">黄金时段</div></div>
      <div class="kpi"><div class="v" id="wTotal">--</div><div class="l">累计专注(小时)</div></div>
    </div>
  </section>
</div>

<div class="main2">
  <section class="panel">
    <h2>成就徽章 <span id="achTitle" style="color:var(--accent-2)"></span></h2>
    <div id="achRow" style="display:flex;flex-wrap:wrap;gap:8px"><span style="color:var(--dim);font-size:13px">加载中…</span></div>
  </section>
  <section class="panel" id="groupPanel" style="display:none">
    <h2>学习小组排行 <span style="color:var(--dim);font-size:12px">仅同步数值、无画面</span></h2>
    <div id="groupBoard" style="font-size:14px"></div>
  </section>
</div>

<script src="/static/js/charts.js"></script>
<script>
const RING = 678.6;
const STATE_COLORS = {focused:'#22c55e', normal:'#38bdf8', distracted:'#f59e0b',
                      fatigued:'#a78bfa', away:'var(--dim)'};
const STATE_LABELS = {focused:'专注', normal:'一般', distracted:'分心',
                      fatigued:'疲劳', away:'离开'};
const radar = new HMCharts.RadarChart(document.getElementById('radarC'));
function fmtDur(s){ s = Math.max(0, Math.round(s||0));
  const m = Math.floor(s/60), sec = s%60;
  if (m >= 60) return Math.floor(m/60) + 'h' + String(m%60).padStart(2,'0') + 'm';
  return m + ':' + String(sec).padStart(2,'0'); }
function setConn(on, text){
  document.getElementById('dot').className = 'conn' + (on ? ' on' : '');
  document.getElementById('connText').textContent = text;
}
setInterval(() => {
  document.getElementById('clock').textContent = new Date().toLocaleTimeString();
}, 500);

// 顶部日期 + 学习格言轮播（投影场景更有氛围）
const MOTTOS = [
  '专注是这个时代最稀缺的能力',
  '每一次不分心，都是在为未来的自己加分',
  '保持节奏，胜过偶尔的爆发',
  '今天的专注时长，就是明天的底气',
  '把手机放远一点，把梦想拉近一点',
  '学习不难，难的是开始——你已经开始了',
  '复利不止在钱上，也在每一天的专注里',
];
let mottoIdx = 0;
function tickDate(){
  const d = new Date();
  const wd = ['周日','周一','周二','周三','周四','周五','周六'][d.getDay()];
  document.getElementById('dateBox').textContent =
    d.getFullYear() + ' 年 ' + (d.getMonth() + 1) + ' 月 ' + d.getDate() + ' 日 · ' + wd;
}
function tickMotto(){
  const el = document.getElementById('motto');
  el.style.opacity = '0';
  setTimeout(() => {
    mottoIdx = (mottoIdx + 1) % MOTTOS.length;
    el.textContent = '「 ' + MOTTOS[mottoIdx] + ' 」';
    el.style.opacity = '1';
  }, 600);
}
tickDate(); tickMotto();
setInterval(tickDate, 30000);
setInterval(tickMotto, 30000);

function renderMetrics(m){
  const score = Math.round(m.score || 0);
  document.getElementById('score').textContent = m.session_active ? score : '--';
  const color = STATE_COLORS[m.state] || '#22d3ee';
  const ring = document.getElementById('ringFg');
  ring.style.stroke = color;
  ring.style.strokeDashoffset = String(RING * (1 - Math.max(0, Math.min(100, score)) / 100));
  document.getElementById('stateLabel').textContent = m.session_active
    ? (m.state_label || STATE_LABELS[m.state] || m.state) : '待机';
  document.getElementById('stateLabel').style.color = m.session_active ? color : 'var(--muted)';
  document.getElementById('subInfo').textContent = m.session_active
    ? ('已学习 ' + fmtDur(m.t) + ' · 采样 ' + (m.records || 0) + ' 条')
    : '等待会话开始…';
  const g = m.goal || {};
  document.getElementById('sessionInfo').textContent = g.target_s
    ? ('目标 ' + Math.round(g.target_s/60) + ' 分钟 · 已完成 ' + Math.round((g.progress||0)*100) + '%')
    : '';
  const goalWrap = document.getElementById('goalWrap');
  if (g.target_s) {
    goalWrap.style.display = '';
    document.getElementById('goalBar').style.width =
      Math.round(Math.max(0, Math.min(1, g.progress || 0)) * 100) + '%';
    document.getElementById('goalBar').style.background = g.reached
      ? '#22c55e' : 'linear-gradient(90deg,#22d3ee,#2dd4bf)';
    document.getElementById('goalTxt').textContent = g.reached
      ? '学习目标已达成 ✓' : '已完成 ' + Math.round((g.study_time||0)/60) + ' / ' + Math.round(g.target_s/60) + ' 分钟';
  } else {
    goalWrap.style.display = 'none';
  }
  radar.set(m.components || {});
  radar.draw();
  document.getElementById('kStudy').textContent = fmtDur(m.study_time || m.t || 0);
  document.getElementById('kStreak').textContent = fmtDur(m.focus_streak || 0);
  const f = m.forecast || {};
  document.getElementById('kRisk').textContent = f.risk != null
    ? Math.round(f.risk * 100) + '%' : '--';
  const e = m.expression || {};
  document.getElementById('kExpr').textContent = e.label_cn || '--';
  const p = m.pomodoro || {};
  document.getElementById('kPom').textContent = p.active
    ? (p.phase === 'break' ? '休息中' : '专注中') + ' ' + Math.floor(p.remaining/60) + 'm'
    : (p.done ? p.done + ' 个' : '--');
  document.getElementById('kGoal').textContent = g.target_s
    ? Math.round((g.progress || 0) * 100) + '%' : '--';
}

function addEvent(ev){
  const box = document.getElementById('events');
  if (box.firstChild && box.firstChild.textContent === '等待事件…') box.innerHTML = '';
  const div = document.createElement('div');
  div.className = 'ev ' + (ev.level || 'info');
  const t = Math.floor((ev.t || 0) / 60);
  div.innerHTML = '<span class="t">' + (t > 0 ? t + 'm' : Math.round(ev.t || 0) + 's') + '</span>' +
    String(ev.msg || '').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
  box.insertBefore(div, box.firstChild);
  while (box.children.length > 6) box.removeChild(box.lastChild);
}

async function loadWeek(){
  try{
    const data = await (await fetch('/api/analytics/overview?days=7')).json();
    const daily = data.daily || [];
    const max = Math.max(100, ...daily.map(d => d.avg_score || 0));
    document.getElementById('week').innerHTML = daily.map(d => {
      const v = d.avg_score;
      const hpx = v == null ? 4 : Math.max(8, v / max * 130);
      const color = v == null ? '#164e63' : (v >= 80 ? '#22c55e' : v >= 65 ? '#22d3ee' :
                    v >= 50 ? '#f59e0b' : '#ef4444');
      return '<div class="d" title="' + d.label + ' · ' + (v == null ? '无数据' : v + ' 分') + '">' +
        '<div class="bar" style="height:' + hpx + 'px;background:' + color + '"></div>' +
        '<div class="lb">' + d.label.slice(3) + '</div></div>';
    }).join('');
    const t = data.totals || {};
    const today = data.today || {};
    document.getElementById('kTodayFocus').textContent =
      today.focus_minutes != null ? fmtDur((today.focus_minutes || 0) * 60) : '--';
    document.getElementById('kTodaySess').textContent =
      today.sessions != null ? today.sessions + ' 个' : '--';
    document.getElementById('wAvg').textContent = t.avg_score == null ? '--' : t.avg_score;
    document.getElementById('wFocus').textContent = t.focus_minutes == null ? '--' : t.focus_minutes;
    const bh = t.best_hour;
    document.getElementById('wHour').textContent =
      bh != null ? (String(bh).padStart(2, '0') + ':00-' + String(bh + 1).padStart(2, '0') + ':00') : '--';
    document.getElementById('wTotal').textContent =
      t.focus_minutes != null ? ((t.focus_minutes / 60).toFixed(1)) : '--';
  }catch(e){}
}
loadWeek(); setInterval(loadWeek, 60000);

async function loadBadges(){
  try{
    const a = await (await fetch('/api/achievements')).json();
    document.getElementById('achTitle').textContent =
      '已解锁 ' + (a.earned || 0) + ' / ' + (a.total || 0);
    const badges = (a.badges || []);
    // 已解锁在前，其余展示进度前 6 个
    badges.sort((x, y) => (y.earned - x.earned) || (y.progress - x.progress));
    document.getElementById('achRow').innerHTML = badges.slice(0, 10).map(b => {
      const pct = Math.round((b.progress || 0) * 100);
      const col = b.earned ? '#2dd4bf' : 'var(--dim)';
      return '<div style="min-width:150px;background:#0a1220;border:1px solid ' +
        (b.earned ? '#2dd4bf55' : '#14203a') + ';border-radius:12px;padding:9px 12px">' +
        '<div style="font-size:13.5px;font-weight:700;color:' + (b.earned ? '#2dd4bf' : 'var(--text)') + '">' +
        (b.earned ? '★ ' : '') + String(b.name).replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c])) + '</div>' +
        '<div style="height:5px;background:#14203a;border-radius:3px;margin-top:6px;overflow:hidden">' +
        '<i style="display:block;height:100%;width:' + pct + '%;background:linear-gradient(90deg,#22d3ee,#2dd4bf)"></i></div>' +
        '<div style="font-size:11px;color:var(--dim);margin-top:4px">' + b.value + ' / ' + b.target + ' ' + b.unit + '</div></div>';
    }).join('');
  }catch(e){}
}
loadBadges(); setInterval(loadBadges, 60000);

async function loadGroup(){
  try{
    const b = await (await fetch('/api/group/board')).json();
    const board = b.board || b;
    const members = (board && board.members) || [];
    const panel = document.getElementById('groupPanel');
    if (!members.length){ panel.style.display = 'none'; return; }
    panel.style.display = '';
    document.getElementById('groupBoard').innerHTML =
      '<div style="color:var(--dim);font-size:12.5px;margin-bottom:8px">小组码 ' +
      String(board.code || '--') + ' · 在线 ' + members.filter(m => m.online).length + '/' + members.length + '</div>' +
      members.slice(0, 5).map(m => {
        const col = m.online ? '#22c55e' : 'var(--dim)';
        return '<div style="display:flex;justify-content:space-between;padding:5px 0;border-bottom:1px dashed #14203a">' +
          '<span>№' + m.rank + ' ' + String(m.name).replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c])) + '</span>' +
          '<span style="color:' + col + '">' + (Number(m.score) || 0).toFixed(1) + ' 分</span></div>';
      }).join('');
  }catch(e){ /* 未加入小组时静默隐藏 */ }
}
loadGroup(); setInterval(loadGroup, 10000);

// ---- 轮播聚焦：每 12 秒轮流放大高亮一个面板（演示/展台场景）----
let spotOn = false, spotIdx = -1, spotTimer = null;
function spotPanels(){ return [...document.querySelectorAll('.main .panel, .main2 .panel')]; }
function toggleSpot(){
  spotOn = !spotOn;
  document.getElementById('spotBtn').style.borderColor = spotOn ? '#2dd4bf' : 'var(--line)';
  document.getElementById('spotBtn').style.color = spotOn ? '#2dd4bf' : 'var(--text)';
  if (spotOn) {
    spotTimer = setInterval(() => {
      const ps = spotPanels();
      ps.forEach(p => p.classList.remove('spot'));
      spotIdx = (spotIdx + 1) % ps.length;
      ps[spotIdx].classList.add('spot');
    }, 12000);
    // 立刻聚焦第一块
    const ps = spotPanels();
    ps.forEach(p => p.classList.remove('spot'));
    spotIdx = 0; ps[0].classList.add('spot');
  } else {
    clearInterval(spotTimer);
    spotPanels().forEach(p => p.classList.remove('spot'));
  }
}

// ---- 预警大横幅：alert/warn 级事件自动弹出 8 秒 ----
let bannerTimer = null;
function showBanner(msg, warn){
  const b = document.getElementById('banner');
  document.getElementById('bannerText').textContent = msg;
  b.className = warn ? 'warn' : '';
  b.classList.add('show');
  clearTimeout(bannerTimer);
  bannerTimer = setTimeout(() => b.classList.remove('show'), 8000);
}

(function connect(){
  const ws = new WebSocket((location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/ws');
  ws.onopen = () => setConn(true, '实时连接');
  ws.onclose = () => { setConn(false, '重连中…'); setTimeout(connect, 2000); };
  ws.onerror = () => { try{ ws.close(); }catch(e){} };
  ws.onmessage = (e) => {
    const msg = JSON.parse(e.data);
    if (msg.type === 'hello') return;
    if (msg.type === 'metrics') renderMetrics(msg);
    else if (msg.type === 'event') {
      addEvent(msg);
      if (msg.level === 'alert' || msg.level === 'warn') {
        showBanner(msg.msg || '学习状态预警', msg.level === 'warn');
      }
    }
  };
})();
</script>
</body></html>"""

def register(ctx: "AppContext") -> APIRouter:
    """挂载本域全部路由（源自 app.py 闭包，行为不变）。"""
    router = APIRouter()
    classroom = ctx.classroom

    @router.get("/classroom", response_class=HTMLResponse)
    async def classroom_page():
        """教师端：课堂模式多脸逐人注意力分布。"""
        return HTMLResponse(_classroom_html())

    @router.get("/screen", response_class=HTMLResponse)
    async def screen_page():
        """数据大屏：投影/展台用的极简实时视图。"""
        return HTMLResponse(_screen_html())

    @router.post("/api/classroom/start")
    async def classroom_start(request: Request):
        body = {}
        try:
            payload = await request.json()
            if isinstance(payload, dict):
                body = payload
        except Exception:
            pass
        return classroom.start(body.get("seats"))

    @router.post("/api/classroom/stop")
    async def classroom_stop():
        return classroom.stop()

    @router.get("/api/classroom/board")
    async def classroom_board():
        return classroom.snapshot()

    return router
