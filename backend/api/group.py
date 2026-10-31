"""学习小组域——由 backend/app.py create_app 拆出。

路由与模板语义与拆分前一致；共享资源经 AppContext 解构注入，
闭包捕获的变量名（cfg/store/manager/...）保持不变。"""

import asyncio
import json
import time
import uuid

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse

from backend import group as group_mod
from backend import pages
from backend.api._ctx import AppContext


def _safe_group_code(code):
    """小组码消毒：只保留 ASCII 字母数字并大写。

    小组码会经 URL 进入页面并被嵌入 innerHTML，直接透传可被 HTML 实体
    （如 &#97;）绕过大小写限制注入脚本，因此在此统一消毒。
    """
    return "".join(ch for ch in str(code or "") if ch.isascii() and ch.isalnum())[:8].upper()

def _group_page_html(init_code=""):
    """学习小组页面：创建/加入小组 + 实时排行榜（同 WiFi 多人学习排名）。"""
    init_code = _safe_group_code(init_code)
    init_code_js = json.dumps(init_code)
    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" href="/static/img/favicon.svg" type="image/svg+xml">
{pages.CSS_LINK}
<title>慧眸认知 · 学习小组</title>
<style>
body {{ margin:0; background:var(--bg); color:var(--text); font-family:"Microsoft YaHei",sans-serif; }}
.page {{ max-width:860px; margin:0 auto; padding:28px 20px 60px; }}
h1 {{ font-size:23px; margin:0 0 4px; }}
.meta {{ color:var(--muted); font-size:13px; }}
.card {{ background:var(--card); border:1px solid var(--line); border-radius:16px; padding:18px 20px; margin-top:16px; }}
.card h2 {{ font-size:16px; margin:0 0 12px; }}
input {{ background:var(--card-2); border:1px solid var(--line); color:var(--text); border-radius:10px;
        padding:10px 12px; font-size:14px; margin:4px 8px 4px 0; outline:none; }}
input:focus {{ border-color:#22d3ee; }}
button {{ background:#0ea5b7; color:#fff; border:none; border-radius:10px; padding:10px 18px;
         font-size:14px; cursor:pointer; margin:4px 6px 4px 0; }}
button:hover {{ background:#22d3ee; }}
button.ghost {{ background:var(--card-hover); }}
button.ghost:hover {{ background:var(--line); }}
.code {{ font-size:34px; font-weight:700; color:var(--accent-2); letter-spacing:8px; }}
.badge {{ display:inline-block; background:var(--card-hover); color:#93c5fd; border-radius:8px;
         padding:3px 10px; font-size:12px; margin-left:8px; vertical-align:3px; }}
table {{ width:100%; border-collapse:collapse; margin-top:10px; font-size:14px; }}
th, td {{ text-align:left; padding:10px 10px; border-bottom:1px solid var(--line); }}
th {{ color:var(--muted); font-weight:500; font-size:13px; }}
.rank1 {{ color:#facc15; font-weight:700; }}
.rank2 {{ color:var(--text); font-weight:700; }}
.rank3 {{ color:#fdba74; font-weight:700; }}
.sbar {{ height:4px; background:var(--card-2); border-radius:2px; margin-top:4px; overflow:hidden; width:64px; }}
.sbar i {{ display:block; height:100%; border-radius:2px; background:linear-gradient(90deg,#22d3ee,var(--accent-2)); }}
.arrow {{ font-size:11px; margin-left:4px; }}
.arrow.up {{ color:#22c55e; }}
.arrow.down {{ color:#f87171; }}
.arrow.flat {{ color:var(--dim); }}
.sumrow {{ color:var(--muted); font-size:13px; margin:-4px 0 10px; }}
.dot {{ display:inline-block; width:8px; height:8px; border-radius:50%; background:#22c55e; margin-right:6px; }}
.dot.off {{ background:var(--dim); }}
.hint {{ color:var(--muted); font-size:13px; line-height:1.9; }}
.err {{ color:#fca5a5; font-size:13px; margin-top:8px; }}
a {{ color:#22d3ee; text-decoration:none; }}
.empty {{ color:var(--dim); }}
.scan-list {{ margin:10px 0 4px; min-height:52px; }}
.disc-item {{ display:flex; align-items:center; justify-content:space-between; gap:12px;
              background:var(--card-2); border:1px solid var(--line); border-radius:12px;
              padding:10px 14px; margin-bottom:8px; }}
.disc-item b {{ color:var(--accent-2); }}
.disc-item button {{ margin:0; padding:7px 16px; }}
.disc-item .kpi-sub {{ color:var(--muted); font-size:12.5px; margin-left:8px; }}
.week-chip {{ display:inline-block; padding:1px 8px; border-radius:999px; font-size:12px;
             border:1px solid var(--line); color:var(--muted); margin-left:6px; }}
.week-chip.hot {{ color:#f59e0b; border-color:#f59e0b88; }}
.week-chip.ok {{ color:#22c55e; border-color:#22c55e88; }}
tr.me td {{ background:rgba(45,212,191,.07); }}
tr.me td:first-child {{ box-shadow:inset 3px 0 0 var(--accent-2); }}
.goalbar {{ height:10px; background:var(--card-2); border:1px solid var(--line); border-radius:6px;
           overflow:hidden; margin-top:8px; }}
.goalbar i {{ display:block; height:100%; background:linear-gradient(90deg,#22d3ee,var(--accent-2));
             border-radius:6px; transition:width .4s; }}
.goal-kpis {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(140px,1fr)); gap:10px; margin-top:10px; }}
.gk {{ background:var(--card-2); border:1px solid var(--line); border-radius:12px; padding:10px 13px; }}
.gk .v {{ font-size:19px; font-weight:800; color:var(--accent-2); font-variant-numeric:tabular-nums; }}
.gk .l {{ font-size:12px; color:var(--muted); margin-top:2px; }}
.daybars {{ display:inline-flex; gap:3px; align-items:flex-end; height:26px; }}
.daybars i {{ width:8px; background:var(--line); border-radius:2px; }}
.daybars i.on {{ background:#22d3ee; }}
.scanning {{ color:#38bdf8; font-size:13.5px; }}
.spinner {{ display:inline-block; width:12px; height:12px; border:2px solid var(--line);
            border-top-color:#22d3ee; border-radius:50%; margin-right:8px;
            animation:spin .8s linear infinite; vertical-align:-1px; }}
@keyframes spin {{ to {{ transform:rotate(360deg); }} }}
details {{ margin-top:4px; }}
summary {{ cursor:pointer; color:#93c5fd; font-size:13px; }}
details .hint {{ margin-top:8px; }}
label.nl {{ display:inline-block; margin:6px 0; color:var(--text); font-size:13.5px; }}
</style></head><body>
{pages.topbar("group")}
<div class="page">
<h1>学习小组</h1>
<p class="meta">同一 WiFi 多人学习排名 · 只同步数值（分数/状态/时长），不同步画面</p>
<div id="panel"></div>
<script>
const INIT_CODE = {init_code_js};
const panel = document.getElementById('panel');
let scanning = false;
let idleMode = false;
let lastScan = [];

function h(html) {{ panel.innerHTML = html; }}

function getName() {{
  const el = document.getElementById('name');
  const v = (el && el.value || '').trim();
  if (v) return v.slice(0, 12);
  try {{ return (localStorage.getItem('huimou_name') || '').slice(0, 12); }} catch (e) {{ return ''; }}
}}

function saveName(n) {{
  try {{ if (n) localStorage.setItem('huimou_name', n.slice(0, 12)); }} catch (e) {{}}
}}

function fmtDur(s) {{
  s = Math.max(0, Math.round(s || 0));
  const m = Math.floor(s / 60);
  if (m < 60) return m + ' 分';
  return (m / 60).toFixed(1) + ' 小时';
}}

async function api(path, opts) {{
  const r = await fetch(path, opts);
  const data = await r.json().catch(() => ({{}}));
  if (!r.ok) throw new Error(data.detail || ('HTTP ' + r.status));
  return data;
}}

function renderIdle() {{
  idleMode = true;
  const saved = (function() {{ try {{ return localStorage.getItem('huimou_name') || ''; }} catch (e) {{ return ''; }} }})();
  h(`
  <section class="card">
    <h2>加入学习小组</h2>
    <p class="hint">所有同学连上<b>同一个 WiFi</b> 就能互相发现，无需输入任何地址。</p>
    <label class="nl">昵称 <input id="name" maxlength="12" placeholder="你的昵称"
      value="${{escapeHtml(saved)}}" style="width:150px"></label>
    <div id="scanList" class="scan-list"></div>
    <button class="ghost" onclick="scan()">重新扫描附近小组</button>
    <p class="err" id="err"></p>
  </section>
  <section class="card">
    <h2>我是组长</h2>
    <p class="hint">创建小组后，同一 WiFi 的同学打开本页面会自动发现你的小组，点「加入」即可。</p>
    <button onclick="doCreate()">创建小组</button>
  </section>
  <section class="card">
    <details>
      <summary>高级：自动发现不可用时，手动输入加入</summary>
      <p class="hint">仅在网络禁止广播时使用。地址形如 10.13.55.14:8012，可在组长电脑的启动日志中看到。</p>
      <div>
        组长地址 <input id="host" placeholder="如 10.13.55.14:8012" style="width:190px">
        小组码 <input id="code" maxlength="4" placeholder="4 位码" style="width:90px;text-transform:uppercase">
        <button class="ghost" onclick="doJoinManual()">加入</button>
      </div>
    </details>
  </section>`);
  scan();
}}

async function scan() {{
  if (scanning) return;
  scanning = true;
  const box = document.getElementById('scanList');
  if (box) box.innerHTML = '<p class="scanning"><i class="spinner"></i>正在扫描附近的小组…（约 2 秒）</p>';
  try {{
    const r = await api('/api/group/discover?timeout=1.6');
    lastScan = (r.groups || []).filter(g => !g.self && g.code);
    renderScanList();
  }} catch (e) {{
    if (box) box.innerHTML = '<p class="empty">扫描失败：' + escapeHtml(e.message) + '</p>';
  }} finally {{ scanning = false; }}
}}

function renderScanList() {{
  const box = document.getElementById('scanList');
  if (!box) return;
  if (!lastScan.length) {{
    box.innerHTML = `<p class="empty">没有发现附近的小组，请检查：<br>
      ① 两台设备连接的是同一个 WiFi；② 组长已经点击过「创建小组」；<br>
      ③ Windows 防火墙首次询问时选择了"允许"。</p>`;
    return;
  }}
  box.innerHTML = lastScan.map((g, i) => `
    <div class="disc-item">
      <div><b>${{escapeHtml(g.name)}}</b> 的小组
        <span class="badge">小组码 ${{escapeHtml(g.code)}}</span>
        <span class="kpi-sub">${{g.members}} 人已加入</span></div>
      <button onclick="joinDiscovered(${{i}})">加入</button>
    </div>`).join('');
}}

function joinDiscovered(i) {{
  const g = lastScan[i];
  if (g) doJoin(g.host, g.code);
}}

async function doCreate() {{
  try {{
    const name = getName() || '组长';
    saveName(name);
    await api('/api/group/create', {{method: 'POST',
      headers: {{'Content-Type': 'application/json'}}, body: JSON.stringify({{name: name}})}});
    idleMode = false;
    refresh();
  }} catch (e) {{ const el = document.getElementById('err'); if (el) el.textContent = e.message; }}
}}

async function doJoin(host, code) {{
  try {{
    const name = getName() || '同学';
    saveName(name);
    await api('/api/group/join', {{method: 'POST',
      headers: {{'Content-Type': 'application/json'}},
      body: JSON.stringify({{name: name, host: host, code: code}})}});
    idleMode = false;
    refresh();
  }} catch (e) {{ const el = document.getElementById('err'); if (el) el.textContent = e.message; }}
}}

function doJoinManual() {{
  const host = (document.getElementById('host').value || '').trim();
  const code = (document.getElementById('code').value || '').trim().toUpperCase();
  if (!host || code.length !== 4) {{
    document.getElementById('err').textContent = '请填写组长地址与 4 位小组码';
    return;
  }}
  doJoin(host, code);
}}

async function doLeave() {{
  await api('/api/group/leave', {{method: 'POST'}}).catch(() => {{}});
  refresh();
}}

let lastCode = '';   // 最近一次小组码（复制邀请用）
async function copyInvite() {{
  if (!lastCode) return;
  const txt = `一起用「慧眸认知」自习！小组码 ${{lastCode}}，` +
    `同一 WiFi 打开 http://${{location.host}}/group/${{lastCode}} 即可加入`;
  try {{
    await navigator.clipboard.writeText(txt);
    alert('邀请信息已复制，发给同学即可');
  }} catch (e) {{
    // http 非安全上下文没有 clipboard API：退回 execCommand / 手动复制
    const ta = document.createElement('textarea');
    ta.value = txt;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    try {{ document.execCommand('copy'); alert('邀请信息已复制，发给同学即可'); }}
    catch (e2) {{ prompt('请手动复制邀请信息：', txt); }}
    ta.remove();
  }}
}}

let prevRanks = {{}};   // 上一次排行的名次（按昵称），用于显示升降箭头
function myName() {{
  try {{ return (localStorage.getItem('huimou_name') || '').slice(0, 12); }} catch (e) {{ return ''; }}
}}
function boardRows(board) {{
  if (!board || !board.members || !board.members.length)
    return '<tr><td colspan="6" class="empty">等待成员加入 / 上报中（每 5 秒同步一次）</td></tr>';
  const mine = myName();
  const rows = board.members.map(m => {{
    const cls = m.rank <= 3 ? 'rank' + m.rank : '';
    const prev = prevRanks[m.name];
    let arrow = '<span class="arrow flat">—</span>';
    if (prev != null && prev !== m.rank)
      arrow = prev > m.rank ? '<span class="arrow up">▲</span>' : '<span class="arrow down">▼</span>';
    const pct = Math.max(0, Math.min(100, Number(m.score) || 0));
    const meCls = (mine && m.name === mine) ? ' class="me"' : '';
    return `<tr${{meCls}}>
      <td class="${{cls}}">№ ${{m.rank}}${{arrow}}</td>
      <td><span class="dot ${{m.online ? '' : 'off'}}"></span>${{escapeHtml(m.name)}}${{meCls ? ' <span class="week-chip ok">我</span>' : ''}}</td>
      <td style="font-size:17px;font-weight:600">${{(Number(m.score) || 0).toFixed(1)}}
        <div class="sbar"><i style="width:${{pct}}%"></i></div></td>
      <td>${{escapeHtml(m.state || '-')}}</td>
      <td>${{fmtDur(m.study_time)}}</td>
      <td>${{fmtDur(m.fun_time)}}</td>
    </tr>`;
  }}).join('');
  prevRanks = {{}};
  board.members.forEach(m => {{ prevRanks[m.name] = m.rank; }});
  return rows;
}}

function weekRows(week) {{
  if (!week || !week.rows || !week.rows.length)
    return '<tr><td colspan="5" class="empty">本周还没有记录：成员会话进行中会自动累计（每 5 秒）</td></tr>';
  const mine = myName();
  return week.rows.map(r => {{
    const maxMin = Math.max(1, ...r.days.map(d => d.minutes));
    const bars = r.days.map(d => {{
      const hpx = Math.max(2, Math.round((d.minutes / maxMin) * 24));
      return `<i class="${{d.minutes > 0 ? 'on' : ''}}" style="height:${{hpx}}px" title="${{d.label}} · ${{d.minutes}} 分钟"></i>`;
    }}).join('');
    const streak = r.streak_days > 0 ? `<span class="week-chip hot">连续 ${{r.streak_days}} 天</span>` : '';
    const todayChip = r.checked_in_today ? '<span class="week-chip ok">今日已打卡</span>' : '';
    const meChip = (mine && r.name === mine) ? ' <span class="week-chip ok">我</span>' : '';
    const meCls = (mine && r.name === mine) ? ' class="me"' : '';
    const cls = r.week_rank <= 3 ? 'rank' + r.week_rank : '';
    return `<tr${{meCls}}>
      <td class="${{cls}}">№ ${{r.week_rank}}</td>
      <td>${{escapeHtml(r.name)}}${{streak}}${{todayChip}}${{meChip}}</td>
      <td>${{(Number(r.week_focus_min) || 0).toFixed(0)}} 分</td>
      <td>${{r.avg_score == null ? '-' : Number(r.avg_score).toFixed(1)}}</td>
      <td><span class="daybars">${{bars}}</span></td>
    </tr>`;
  }}).join('');
}}

// 周目标进度卡：小组合计本周专注 vs 人均周目标（600 分钟，与成就「周目标达成」同口径）
function goalCard(week, memberN) {{
  const rows = (week && week.rows) || [];
  if (!rows.length) return '';
  const total = rows.reduce((a, r) => a + (Number(r.week_focus_min) || 0), 0);
  const per = memberN ? total / memberN : total;
  const goalPer = 600;
  const pct = Math.max(0, Math.min(100, per / goalPer * 100));
  const checked = rows.filter(r => r.checked_in_today).length;
  const best = rows.reduce((a, r) => (Number(r.week_focus_min) || 0) > (Number(a && a.week_focus_min) || 0) ? r : a, rows[0]);
  const avgScoreR = rows.filter(r => r.avg_score != null);
  const avgScore = avgScoreR.length
    ? (avgScoreR.reduce((a, r) => a + Number(r.avg_score), 0) / avgScoreR.length).toFixed(1) : '--';
  return `
  <section class="card">
    <h2>小组周目标 · 人均专注 ${{Math.round(per)}} / ${{goalPer}} 分钟</h2>
    <div class="goalbar"><i style="width:${{pct.toFixed(1)}}%"></i></div>
    <div class="goal-kpis">
      <div class="gk"><div class="v">${{(total / 60).toFixed(1)}} 小时</div><div class="l">小组本周合计专注</div></div>
      <div class="gk"><div class="v">${{checked}} / ${{rows.length}}</div><div class="l">今日打卡人数</div></div>
      <div class="gk"><div class="v">${{avgScore}}</div><div class="l">本周平均注意力</div></div>
      <div class="gk"><div class="v">${{escapeHtml((best && best.name) || '--')}}</div><div class="l">本周最投入（${{(Number(best && best.week_focus_min) || 0).toFixed(0)}} 分）</div></div>
    </div>
  </section>`;
}}

function escapeHtml(s) {{
  return String(s ?? '').replace(/[&<>"']/g, c => (
    {{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c]));
}}

// 导出当前排行榜与周榜为 CSV（教师/组长课后归档用）
function exportBoardCsv() {{
  const b = window.lastBoardData;
  const members = (b && b.members) || [];
  const week = (b && b.week) || {{}};
  if (!members.length && !(week.rows || []).length) {{ alert('暂无小组数据'); return; }}
  const lines = ['慧眸认知小组排行（' + new Date().toLocaleString() + '）', '',
    '实时排行', '名次,成员,在线,注意力,状态,专注时长(分),娱乐时长(分)'];
  members.forEach(m => lines.push([m.rank, '"' + String(m.name).replace(/"/g, '""') + '"',
    m.online ? '在线' : '离线', (Number(m.score) || 0).toFixed(1),
    '"' + String(m.state || '') + '"', Math.round((m.study_time || 0) / 60),
    Math.round((m.fun_time || 0) / 60)].join(',')));
  lines.push('', '本周专注榜', '周排名,成员,本周专注(分),平均注意力,今日打卡');
  (week.rows || []).forEach(r => lines.push([r.week_rank,
    '"' + String(r.name).replace(/"/g, '""') + '"', Math.round(r.week_focus_min || 0),
    r.avg_score == null ? '' : Number(r.avg_score).toFixed(1),
    r.checked_in_today ? '是' : '否'].join(',')));
  const blob = new Blob(['\\ufeff' + lines.join('\\n')], {{type: 'text/csv;charset=utf-8'}});
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = '小组排行_' + ((b && b.code) || '') + '_' + new Date().toISOString().slice(0, 10) + '.csv';
  a.click();
  URL.revokeObjectURL(a.href);
}}

async function refresh() {{
  let cur;
  try {{ cur = await api('/api/group/current'); }} catch (e) {{ cur = {{role: null}}; }}
  let boardPath = '/api/group/board';
  if (cur.role && INIT_CODE && cur.code !== INIT_CODE) boardPath = '/api/group/' + INIT_CODE + '/board';
  if (!cur.role && INIT_CODE) boardPath = '/api/group/' + INIT_CODE + '/board';

  if (!cur.role && !INIT_CODE) {{
    if (!idleMode) renderIdle();
    return;
  }}

  let payload;
  try {{ payload = await api(boardPath); }} catch (e) {{ payload = {{board: null}}; }}
  const board = payload.board || payload;
  window.lastBoardData = board;   // 导出 CSV 用
  const role = cur.role || 'visitor';
  const roleTxt = role === 'host' ? '组长' : (role === 'member' ? '成员' : '访客');
  const code = (board && board.code) || cur.code || INIT_CODE;
  const online = cur.online !== false;
  const err = cur.last_error || payload.error || '';
  lastCode = code || lastCode;

  // 小组统计条：在线/平均分/合计专注（仅数值）
  const members = (board && board.members) || [];
  const onlineN = members.filter(m => m.online).length;
  const avgScore = members.length
    ? (members.reduce((a, m) => a + (Number(m.score) || 0), 0) / members.length).toFixed(1)
    : '--';
  const totalStudy = members.reduce((a, m) => a + (Number(m.study_time) || 0), 0);

  const shareTxt = role === 'host'
    ? `同一 WiFi 的同学打开本页面会自动发现你的小组，点「加入」即可；也可分享小组码 <b>${{code}}</b> 手动加入`
    : (role === 'member'
        ? `已加入组长「${{escapeHtml((board && board.host_name) || '附近同学')}}」的小组，每 5 秒同步数值`
        : '你正在浏览别人的小组排行');

  h(`
  ${{goalCard(board && board.week, members.length)}}
  <section class="card">
    <h2>小组状态 <span class="badge">${{roleTxt}}</span></h2>
    <div class="code">${{code || '----'}}</div>
    <p class="hint">${{shareTxt}} · <span class="dot ${{online ? '' : 'off'}}"></span>${{online ? '同步正常' : '等待上报'}}</p>
    ${{err ? `<p class="err">${{escapeHtml(err)}}</p>` : ''}}
    ${{cur.role === 'host' ? '<button class="ghost" onclick="copyInvite()">复制邀请</button>' : ''}}
    <button class="ghost" onclick="exportBoardCsv()">导出排行 CSV</button>
    ${{cur.role ? '<button class="ghost" onclick="doLeave()">退出小组</button>' : ''}}
  </section>
  <section class="card">
    <h2>实时排行（每 5 秒同步，仅数值、无画面）</h2>
    <div class="sumrow">在线 ${{onlineN}}/${{members.length}} · 小组平均 ${{avgScore}} 分 · 合计专注 ${{fmtDur(totalStudy)}}</div>
    <table><thead><tr>
      <th>名次</th><th>成员</th><th>注意力</th><th>状态</th><th>专注时长</th><th>娱乐时长</th>
    </tr></thead><tbody>${{boardRows(board)}}</tbody></table>
  </section>
  <section class="card">
    <h2>本周专注榜 · 组内打卡（单日专注 ≥ ${{(board && board.week && board.week.checkin_min) || 10}} 分钟记一次打卡）</h2>
    <table><thead><tr>
      <th>周排名</th><th>成员</th><th>本周专注</th><th>平均注意力</th><th>近 7 天</th>
    </tr></thead><tbody>${{weekRows(board && board.week)}}</tbody></table>
  </section>`);
}}

refresh();
setInterval(() => {{ if (idleMode && !INIT_CODE) return; refresh(); }}, 3000);
</script>
</div></body></html>"""

def register(ctx: "AppContext") -> APIRouter:
    """挂载本域全部路由（源自 app.py 闭包，行为不变）。"""
    router = APIRouter()
    cfg = ctx.cfg
    manager = ctx.manager
    pipeline = ctx.pipeline
    group_store = ctx.group_store
    group_history = ctx.group_history
    gstate = ctx.gstate
    discovery = ctx.discovery

    def _local_stats():
        snap = manager.snapshot()
        return {
            "score": round(float(snap.get("score") or 0.0), 1),
            "state": snap.get("state_label") or snap.get("state") or "未知",
            "state_key": snap.get("state", "unknown"),
            "focus_streak": round(float(snap.get("focus_streak") or 0.0), 1),
            "study_time": round(float(snap.get("study_time") or 0.0), 1),
            "fun_time": round(float(snap.get("fun_time") or 0.0), 1),
            "session_active": bool(snap.get("session_active")),
            "demo": pipeline.mode == "demo",
        }

    _board_last_record = 0.0

    def _board_payload(code):
        nonlocal _board_last_record

        local = None
        if gstate["role"] == "host" and gstate["code"] == (code or "").upper():
            local = (gstate["name"], _local_stats())
            # 看板每 3 秒轮询一次，逐次写库既是写放大也会阻塞事件循环：5 秒节流
            now = time.time()
            if now - _board_last_record >= 5.0:
                _board_last_record = now
                group_history.record(code, "host", local[0], local[1])
        b = group_store.board(code, local)
        if b is not None:
            b["week"] = group_history.weekly_board(code)
        return b

    @router.get("/group", response_class=HTMLResponse)
    @router.get("/group/{code}", response_class=HTMLResponse)
    async def group_page(code: str = ""):
        return HTMLResponse(_group_page_html(_safe_group_code(code)))

    @router.post("/api/group/create")
    async def group_create(request: Request):
        name = "组长"
        try:
            body = await request.json()
            if isinstance(body, dict) and body.get("name"):
                name = str(body["name"]).strip()[:12] or "组长"
        except Exception:
            pass
        ctx.leave_group()
        code = group_store.create(name)
        gstate.update({"role": "host", "code": code, "host": None,
                       "member_id": "host", "name": name, "joined_at": time.time()})
        return {"ok": True, "role": "host", "code": code, "name": name}

    @router.post("/api/group/join")
    async def group_join(request: Request):
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        host = group_mod.normalize_host(body.get("host"))
        code = _safe_group_code(body.get("code"))
        name = group_mod._coerce_name(body.get("name"), default="同学")
        if not host or len(code) != 4:
            raise HTTPException(status_code=400, detail="请选择要加入的小组（或填写组长地址与 4 位小组码）")
        ctx.leave_group()
        mid = uuid.uuid4().hex[:8]
        rep = group_mod.GroupReporter(host, code, mid, name, _local_stats)
        try:
            # 出站 HTTP 放在线程中执行，避免阻塞事件循环（同机回环测试时防死锁）
            await asyncio.to_thread(rep.join_now)
        except Exception as e:
            raise HTTPException(
                status_code=502,
                detail="暂时连不上组长（%s）。请确认两台设备连接的是同一个 WiFi，且组长已创建小组。" % e) from e
        rep.start()
        gstate.update({"role": "member", "code": code, "host": host,
                       "member_id": mid, "name": name, "reporter": rep,
                       "joined_at": time.time()})
        return {"ok": True, "role": "member", "code": code, "name": name, "host": host}

    @router.post("/api/group/leave")
    async def group_leave():
        ctx.leave_group()
        return {"ok": True}

    @router.get("/api/group/discover")
    async def group_discover(timeout: float = 1.6):
        """局域网自动发现附近的小组（UDP 广播探针，免手输 IP/端口）。"""
        port = getattr(cfg, "group_discovery_port", group_mod.DISCOVERY_PORT_DEFAULT)
        groups = await asyncio.to_thread(
            group_mod.discover_groups,
            max(0.5, min(4.0, float(timeout or 1.6))), port, discovery.instance_id)
        return {"ok": True, "groups": groups}

    @router.get("/api/group/current")
    async def group_current():
        role = gstate["role"]
        return {
            "role": role,
            "code": gstate["code"],
            "name": gstate["name"],
            "host": gstate["host"],
            "joined_at": gstate["joined_at"],
            "online": role == "host" or (role == "member" and gstate["reporter"] is not None
                                         and (time.time() - (gstate["reporter"].last_ok or 0)) < 15.0),
            "last_error": getattr(gstate.get("reporter"), "last_error", "") if role == "member" else "",
        }

    @router.get("/api/group/board")
    async def group_board():
        role = gstate["role"]
        if role == "host":
            return {"role": "host", "code": gstate["code"], "name": gstate["name"],
                    "board": _board_payload(gstate["code"])}
        if role == "member":
            rep = gstate["reporter"]
            b = await asyncio.to_thread(rep.fetch_board) if rep else None
            return {"role": "member", "code": gstate["code"], "name": gstate["name"],
                    "host": gstate["host"], "board": b,
                    "error": (rep.last_error if rep else "")}
        return {"role": None, "board": None}

    @router.post("/api/group/{code}/join")
    async def group_host_join(code: str, request: Request):
        """组长端：接收成员入组。"""
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        mid = group_store.join(code, body.get("member_id") or "", body.get("name"))
        if not mid:
            raise HTTPException(status_code=404, detail="小组码不存在或已过期")
        return {"ok": True, "member_id": mid}

    @router.post("/api/group/{code}/report")
    async def group_host_report(code: str, request: Request):
        """组长端：接收成员数值上报（仅数值，无画面/窗口内容）。"""
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="请求体必须是 JSON 对象")
        member_id = str(body.get("member_id") or "")
        if member_id.strip().lower() == "host":
            # "host" 是组长本人在周榜中的保留主键，成员冒用会污染组长记录
            raise HTTPException(status_code=400, detail="该成员 ID 为保留字，请换一个")
        ok = group_store.report(code, member_id, body.get("name"), body.get("stats"))
        if not ok:
            raise HTTPException(status_code=404, detail="小组码不存在或已过期")
        group_history.record(code, member_id, body.get("name"),
                             group_mod.sanitize_stats(body.get("stats")))
        return {"ok": True}

    @router.get("/api/group/{code}/board")
    async def group_host_board(code: str):
        """组长端：排行榜（含组长本人实时数值）。"""
        b = _board_payload(code)
        if b is None:
            raise HTTPException(status_code=404, detail="小组码不存在或已过期")
        return b

    return router
