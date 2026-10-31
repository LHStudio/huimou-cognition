"""系统与运维域（健康/心跳/演示/系统页）——由 backend/app.py create_app 拆出。

路由与模板语义与拆分前一致；共享资源经 AppContext 解构注入，
闭包捕获的变量名（cfg/store/manager/...）保持不变。"""

import asyncio
import time

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, Response

import config as app_config
from backend import app_settings, coach, pages
from backend.api._ctx import AppContext


def _settings_html(settings, demo_mode=False, version=None):
    """设置页：运行时偏好（演示面板开关）。开关即时保存，无需提交按钮。"""
    ver = version or app_config.Config().version
    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" href="/static/img/favicon.svg" type="image/svg+xml">
{pages.CSS_LINK}
<title>慧眸认知 · 设置</title>
<style>
.card {{ background:var(--card); border:1px solid var(--line); border-radius:16px; padding:18px 20px; margin-top:16px; }}
.card h2 {{ font-size:15.5px; margin:0 0 12px; }}
.row {{ display:flex; align-items:flex-start; justify-content:space-between; gap:18px; }}
.row .info {{ min-width:0; }}
.row .info b {{ font-size:14px; display:block; margin-bottom:5px; }}
.row .info p {{ margin:0; color:var(--muted); font-size:12.8px; line-height:1.85; }}
.switch {{ position:relative; flex:none; width:46px; height:26px; margin-top:2px; }}
.switch input {{ position:absolute; opacity:0; width:100%; height:100%; margin:0; cursor:pointer; z-index:2; }}
.switch i {{ position:absolute; inset:0; background:var(--card-2); border:1px solid var(--line);
  border-radius:999px; transition:background .18s, border-color .18s; }}
.switch i::after {{ content:""; position:absolute; top:2px; left:2px; width:20px; height:20px;
  border-radius:50%; background:#8b93a7; transition:transform .18s, background .18s; }}
.switch input:checked + i {{ background:rgba(45,212,191,.22); border-color:rgba(45,212,191,.55); }}
.switch input:checked + i::after {{ transform:translateX(20px); background:#2dd4bf; }}
.switch input:focus-visible + i {{ outline:2px solid #22d3ee66; outline-offset:2px; }}
.saved {{ color:var(--accent-2); font-size:12.5px; margin-left:10px; opacity:0; transition:opacity .25s; }}
.saved.show {{ opacity:1; }}
.chip {{ display:inline-block; padding:2px 10px; border-radius:999px; font-size:12px;
  border:1px solid var(--line); color:var(--muted); }}
.chip.on {{ color:var(--accent-2); border-color:rgba(45,212,191,.5); background:rgba(45,212,191,.1); }}
.hint {{ color:var(--muted); font-size:12.8px; line-height:1.9; }}
.kbd {{ background:var(--card-2); border:1px solid var(--line); border-radius:6px;
  padding:1px 7px; font-size:12px; font-family:var(--mono,monospace); }}
a {{ color:#22d3ee; text-decoration:none; }}
.links {{ display:flex; flex-wrap:wrap; gap:8px; margin-top:8px; }}
.links a {{ background:var(--card-2); border:1px solid var(--line); border-radius:10px;
  padding:7px 14px; font-size:13px; color:var(--text); }}
.links a:hover {{ border-color:#22d3ee; color:#22d3ee; }}
</style></head><body>
{pages.topbar("settings")}
<div class="page">
<div class="page-head">
  <div><h1>设置</h1><p class="meta">界面与演示偏好 · 保存于本机 data/settings.json</p></div>
  <div class="actions"><span class="chip">版本 v{ver}</span>
  <span class="chip {'on' if demo_mode else ''}">当前数据源：{'演示模式' if demo_mode else '摄像头模式'}</span></div>
</div>

<section class="card">
  <h2>演示模式</h2>
  <div class="row">
    <div class="info">
      <b>在仪表盘显示答辩演示面板</b>
      <p>开启后，仪表盘右栏显示「答辩演示快捷键」面板（模拟分心 / 疲劳 / 他人干扰 / 离开 / 恢复），
      快捷键 <span class="kbd">1</span> <span class="kbd">2</span> <span class="kbd">3</span>
      <span class="kbd">4</span> <span class="kbd">0</span> 同步生效；关闭后面板隐藏、快捷键停用，
      日常学习不受干扰。演示触发在演示模式下会联动剧本跳转，摄像头模式下仅强制注入对应信号。</p>
    </div>
    <label class="switch" title="演示面板开关">
      <input type="checkbox" id="demoPanel" {'checked' if settings.get('demo_panel') else ''}>
      <i></i>
    </label>
  </div>
  <p class="hint" style="margin-top:10px">状态：<span id="demoState">…</span><span class="saved" id="savedTip">已保存 ✓</span></p>
</section>

<section class="card">
  <h2>桌面悬浮窗</h2>
  <div class="row">
    <div class="info">
      <b>启动时自动打开悬浮球</b>
      <p>开启后，桌面应用（run_app.py / start_app.bat / 桌面快捷方式）启动时会自动打开一个
      <b>置顶悬浮球</b>：小圆实时显示当前注意力分数，看网课/写作业时始终可见。
      单击圆球展开竖排详情（分数/状态/专注时长/番茄钟/目标/表情/键鼠/分心风险），
      圆球可按住拖动换位置，双击详情面板回到完整主界面，右键可退出悬浮窗。
      本开关在<b>下次启动桌面应用</b>时生效；直接用浏览器访问时不适用。</p>
    </div>
    <label class="switch" title="桌面悬浮窗开关">
      <input type="checkbox" id="floatingWidget" {'checked' if settings.get('floating') else ''}>
      <i></i>
    </label>
  </div>
  <p class="hint" style="margin-top:10px">状态：<span id="floatingState">…</span><span class="saved" id="savedTip2">已保存 ✓</span></p>
</section>

<section class="card">
  <h2>AI 大模型（DeepSeek 等，可选）</h2>
  <div class="row">
    <div class="info" style="flex:1">
      <b>评价/教练智能体接入配置</b>
      <p>填 OpenAI 兼容端点（推荐 DeepSeek：https://api.deepseek.com/v1 + deepseek-chat）。
      保存后<b>立即生效</b>并持久化，重启不再依赖 .env；三项留空 = 未启用（走离线规则引擎）。
      API Key 只显示是否已设置，输入框留空即保持现有 Key 不变。</p>
    </div>
  </div>
  <div style="display:flex; flex-wrap:wrap; gap:10px; margin-top:12px">
    <input id="llmUrl" placeholder="Base URL（如 https://api.deepseek.com/v1）"
           style="flex:1 1 260px; background:var(--card-2); border:1px solid var(--line);
                  color:var(--text); border-radius:10px; padding:9px 12px; font-size:13px; outline:none">
    <input id="llmKey" type="password" placeholder="API Key（留空保持不变）"
           style="flex:1 1 200px; background:var(--card-2); border:1px solid var(--line);
                  color:var(--text); border-radius:10px; padding:9px 12px; font-size:13px; outline:none">
    <input id="llmModel" placeholder="模型名（如 deepseek-chat）"
           style="flex:1 1 160px; background:var(--card-2); border:1px solid var(--line);
                  color:var(--text); border-radius:10px; padding:9px 12px; font-size:13px; outline:none">
    <button id="btnLlmSave" class="btn primary" style="padding:9px 20px">保存</button>
  </div>
  <p class="hint" style="margin-top:10px">状态：<span id="llmState">…</span><span class="saved" id="llmTip">已保存 ✓</span></p>
</section>

<section class="card">
  <h2>隐私与数据</h2>
  <p class="hint">所有画面仅在本机处理，只保存数值化指标；顶栏「打码」按钮可随时开启人脸模糊 / 骨架化。
  历史会话可在 <a href="/reports">历史报告</a> 页逐条删除（记录 / 事件 / 评价一并清除）。</p>
</section>

<section class="card">
  <h2>快捷入口</h2>
  <div class="links">
    <a href="/">仪表盘</a>
    <a href="/analytics">学习画像</a>
    <a href="/reports">历史报告</a>
    <a href="/model">模型卡片</a>
    <a href="/about">关于本系统</a>
  </div>
</section>
</div>
<script>
let saveTimers = {{}};
async function saveSetting(key, checked, stateEl, tipEl) {{
  stateEl.textContent = checked ? '已开启' : '已关闭';
  try {{
    const body = {{}};
    body[key] = checked;
    const r = await fetch('/api/settings', {{method:'POST',
      headers:{{'Content-Type':'application/json'}},
      body: JSON.stringify(body)}});
    if (!r.ok) throw new Error('HTTP ' + r.status);
    tipEl.classList.add('show');
    clearTimeout(saveTimers[key]);
    saveTimers[key] = setTimeout(() => tipEl.classList.remove('show'), 1800);
  }} catch (e) {{
    stateEl.textContent = '保存失败：' + e.message + '（将回退）';
    return false;
  }}
  return true;
}}

/* 演示面板开关 */
const demoBox = document.getElementById('demoPanel');
const demoState = document.getElementById('demoState');
const demoTip = document.getElementById('savedTip');
function renderDemo(on) {{
  demoState.textContent = on ? '已开启 · 仪表盘显示演示面板' : '已关闭 · 仪表盘隐藏演示面板';
}}
renderDemo(demoBox.checked);
demoBox.addEventListener('change', async () => {{
  renderDemo(demoBox.checked);
  const ok = await saveSetting('demo_panel', demoBox.checked, demoState, demoTip);
  if (!ok) {{ demoBox.checked = !demoBox.checked; renderDemo(demoBox.checked); }}
}});

/* AI 大模型配置（回填脱敏值；key 留空=保持不变） */
const llmUrl = document.getElementById('llmUrl');
const llmKey = document.getElementById('llmKey');
const llmModel = document.getElementById('llmModel');
const llmState = document.getElementById('llmState');
const llmTip = document.getElementById('llmTip');
let llmKeySet = false;
async function loadLlm() {{
  try {{
    const s = (await (await fetch('/api/settings')).json()).settings || {{}};
    llmUrl.value = s.llm_base_url || '';
    llmModel.value = s.llm_model || '';
    llmKeySet = !!s.llm_api_key_set;
  }} catch (e) {{}}
  try {{
    const st = (await (await fetch('/api/coach/status')).json()) || {{}};
    llmState.textContent = st.engine === 'llm'
      ? '已接入 · 智能体模式（模型 ' + (st.model || '') + '）'
      : '未接入 · 离线规则引擎（填写并保存后自动切换）';
  }} catch (e) {{
    llmState.textContent = '状态未知';
  }}
}}
loadLlm();
document.getElementById('btnLlmSave').addEventListener('click', async () => {{
  const btn = document.getElementById('btnLlmSave');
  btn.disabled = true;
  try {{
    const body = {{llm_base_url: llmUrl.value.trim(), llm_model: llmModel.value.trim()}};
    if (llmKey.value.trim()) body.llm_api_key = llmKey.value.trim();
    const r = await fetch('/api/settings', {{method:'POST',
      headers:{{'Content-Type':'application/json'}}, body: JSON.stringify(body)}});
    if (!r.ok) throw new Error('HTTP ' + r.status);
    llmKey.value = '';
    llmTip.classList.add('show');
    setTimeout(() => llmTip.classList.remove('show'), 1800);
    await loadLlm();
  }} catch (e) {{
    llmState.textContent = '保存失败：' + e.message;
  }}
  btn.disabled = false;
}});

/* 桌面悬浮窗开关 */
const flBox = document.getElementById('floatingWidget');
const flState = document.getElementById('floatingState');
const flTip = document.getElementById('savedTip2');
function renderFloating(on) {{
  flState.textContent = on ? '已开启 · 下次启动桌面应用时自动打开悬浮球'
                           : '已关闭 · 不显示悬浮球';
}}
renderFloating(flBox.checked);
flBox.addEventListener('change', async () => {{
  renderFloating(flBox.checked);
  const ok = await saveSetting('floating', flBox.checked, flState, flTip);
  if (!ok) {{ flBox.checked = !flBox.checked; renderFloating(flBox.checked); }}
}});
</script>
</div></body></html>"""

def _about_html(version=None):
    """关于页：项目名、版本、作者（Design by LHStudio）、技术栈与隐私声明。"""
    ver = version or app_config.Config().version
    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" href="/static/img/favicon.svg" type="image/svg+xml">
{pages.CSS_LINK}
<title>慧眸认知 · 关于</title>
<style>
.hero {{ display:flex; flex-direction:column; align-items:center; text-align:center;
  padding:38px 16px 26px; }}
.hero img {{ width:84px; height:84px; border-radius:22px;
  box-shadow:0 12px 40px rgba(34,211,238,.16); }}
.hero h1 {{ font-size:26px; margin:16px 0 4px; letter-spacing:.5px; }}
.hero .en {{ color:var(--muted); font-size:13px; margin:0 0 10px; letter-spacing:1.5px;
  text-transform:uppercase; }}
.hero .slogan {{ color:var(--text); font-size:14px; margin:0 0 14px; opacity:.85; }}
.ver {{ display:inline-block; padding:3px 14px; border-radius:999px; font-size:12.5px;
  border:1px solid rgba(45,212,191,.5); color:var(--accent-2); background:rgba(45,212,191,.1); }}
.author {{ margin-top:14px; font-size:14.5px; color:var(--text); }}
.author b {{ color:var(--accent-2); }}
.grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(260px,1fr)); gap:14px; margin-top:4px; }}
.card {{ background:var(--card); border:1px solid var(--line); border-radius:16px; padding:16px 18px; }}
.card h2 {{ font-size:14.5px; margin:0 0 10px; }}
.card p, .card li {{ color:var(--muted); font-size:12.8px; line-height:1.9; margin:0; }}
.card ul {{ margin:0; padding-left:17px; }}
.chips {{ display:flex; flex-wrap:wrap; gap:7px; }}
.chips span {{ background:var(--card-2); border:1px solid var(--line); border-radius:999px;
  padding:3px 11px; font-size:12px; color:var(--text); }}
.foot {{ text-align:center; color:var(--dim); font-size:12px; margin-top:22px; line-height:2; }}
a {{ color:#22d3ee; text-decoration:none; }}
</style></head><body>
{pages.topbar("about")}
<div class="page">
<div class="hero">
  <img src="/static/img/logo.svg" alt="慧眸认知">
  <h1>慧眸认知</h1>
  <p class="en">HuiMou Cognition</p>
  <p class="slogan">多模态学习状态感知系统 · 视线 / 头姿 / 眼动 / 表情 / 键鼠 / 身体姿态七维融合</p>
  <span class="ver">版本 v{ver}</span>
  <p class="author">Design by <b>LHStudio</b></p>
</div>

<div class="grid">
  <section class="card">
    <h2>技术栈</h2>
    <div class="chips">
      <span>Python</span><span>FastAPI</span><span>MediaPipe Face Mesh</span>
      <span>OpenCV</span><span>NumPy</span><span>WebSocket</span>
      <span>SQLite</span><span>纯 NumPy 自研时序模型</span>
    </div>
  </section>
  <section class="card">
    <h2>核心能力</h2>
    <ul>
      <li>实时注意力评分与状态机（专注 / 一般 / 分心 / 疲劳 / 离开）</li>
      <li>30 秒分心预警（逻辑回归 + 时序卷积双模型选型）</li>
      <li>番茄钟 / 学习目标 / 成就系统 / AI 学习教练</li>
      <li>课堂模式、学习小组、家长端、数据大屏、周报</li>
    </ul>
  </section>
  <section class="card">
    <h2>隐私声明</h2>
    <p>全部画面仅在本机处理，不上传任何视频或图像；只保存数值化指标。
    支持隐私打码模式（人脸模糊 / 骨架化）。AI 模型与数据来源声明见
    <a href="https://github.com/LHStudio/huimou-cognition" target="_blank" rel="noopener">项目仓库</a> docs 目录。</p>
  </section>
  <section class="card">
    <h2>运行环境</h2>
    <ul>
      <li>服务地址：<span id="hostInfo">…</span></li>
      <li>数据目录：data/（SQLite 会话库 + 报告）</li>
      <li>开源地址：<a href="https://github.com/LHStudio/huimou-cognition" target="_blank" rel="noopener">github.com/LHStudio/huimou-cognition</a></li>
    </ul>
  </section>
</div>
<p class="foot">慧眸认知 HuiMou Cognition v{ver} · Design by LHStudio ·
仅供参考与研究使用，不构成医疗或健康建议</p>
</div>
<script>
document.getElementById('hostInfo').textContent = location.host || '本机';
</script>
</div></body></html>"""

def _mobile_html():
    """手机家长端：只读数值 + 成就 + 日报，无画面（隐私优先）。"""
    return """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1">
<meta name="theme-color" content="#0b1220">
<link rel="icon" href="/static/img/favicon.svg" type="image/svg+xml">""" + pages.CSS_LINK + """
<title>慧眸认知 · 家长端</title>
<style>
.wrap{padding:18px 16px 44px;max-width:560px;margin:0 auto}
h1{font-size:20px;margin:0 0 2px;font-weight:800}
.meta{color:var(--dim);font-size:12px;margin-bottom:6px}
.card{background:linear-gradient(180deg,var(--card),var(--card-2));border:1px solid var(--line);
      border-radius:16px;padding:16px;margin-top:12px;box-shadow:var(--shadow)}
.hero{display:flex;align-items:center;gap:16px}
.ring{width:96px;height:96px;border-radius:50%;flex:none;display:flex;align-items:center;
      justify-content:center;position:relative;background:conic-gradient(#2dd4bf 0deg,var(--line) 0deg)}
.ring::after{content:"";position:absolute;inset:9px;border-radius:50%;background:var(--card-2)}
.ring b{position:relative;z-index:1;font-size:25px;color:var(--accent-2)}
.hero .t1{font-size:16px;font-weight:700}
.hero .t2{color:var(--muted);font-size:13px;margin-top:4px;line-height:1.7}
.pill{display:inline-block;padding:2px 9px;border-radius:999px;font-size:12px;
      background:rgba(56,189,248,.12);color:#93c5fd;border:1px solid rgba(56,189,248,.25)}
.kpis{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-top:12px}
.kpi{background:var(--card-2);border:1px solid var(--line);border-radius:12px;padding:11px 12px}
.kpi .v{font-size:19px;font-weight:800;color:var(--accent-2);font-variant-numeric:tabular-nums}
.kpi .l{font-size:12px;color:var(--muted);margin-top:2px}
h2{font-size:14px;margin:0 0 10px}
.badges{display:grid;grid-template-columns:1fr 1fr;gap:8px}
.b{background:var(--card-2);border:1px solid var(--line);border-radius:10px;padding:9px 10px;opacity:.5;
   transition:opacity .2s,border-color .2s}
.b.on{opacity:1;border-color:rgba(45,212,191,.4)}
.b .n{font-size:12.5px;font-weight:600}
.b.on .n{color:var(--accent-2)}
.b .p{height:4px;background:var(--line-soft);border-radius:3px;margin-top:7px;overflow:hidden}
.b .p i{display:block;height:100%;background:linear-gradient(90deg,#22d3ee,var(--accent-2))}
.b .s{font-size:11px;color:var(--dim);margin-top:4px}
.week{color:var(--muted);font-size:12.5px;margin-top:10px;line-height:1.8}
.trend{display:flex;gap:6px;align-items:flex-end;height:86px;margin-top:6px}
.tday{flex:1;display:flex;flex-direction:column;align-items:center;gap:5px;height:100%;justify-content:flex-end}
.tday .tb{width:100%;border-radius:5px 5px 2px 2px;min-height:3px;background:var(--line)}
.tday .tl{color:var(--dim);font-size:10.5px}
.dots{display:flex;gap:6px;margin-top:8px}
.dots .dt{flex:1;text-align:center;font-size:10px;color:var(--dim)}
.dots .dt i{display:block;width:10px;height:10px;border-radius:50%;background:var(--line);margin:0 auto 3px}
.dots .dt i.on{background:#22d4bf;background:#22d3ee;box-shadow:0 0 6px #22d3ee66}
.vskpis{display:grid;grid-template-columns:1fr 1fr 1fr;gap:8px;margin-top:4px}
pre.report{white-space:pre-wrap;font-family:inherit;font-size:13px;line-height:1.9;margin:0;color:var(--text)}
button{background:linear-gradient(135deg,#22d3ee,var(--accent-2));color:#06121a;font-weight:700;border:none;
       border-radius:10px;padding:11px 16px;font-size:13.5px;margin-top:12px;width:100%;cursor:pointer;
       font-family:inherit;box-shadow:0 4px 16px rgba(34,211,238,.28)}
button:active{filter:brightness(1.1)}
.note{color:var(--dim);font-size:12px;line-height:1.8;margin-top:10px}
.err{color:#fca5a5;font-size:12px;margin-top:8px}
</style></head><body>""" + pages.topbar("mobile") + """
<div class="wrap">
<h1>家长端</h1>
<div class="meta">只同步学习数值，不传输任何画面</div>

<section class="card">
  <div class="hero">
    <div class="ring" id="ring"><b id="score">--</b></div>
    <div>
      <div class="t1"><span id="state">等待中</span> <span class="pill" id="active">未开始</span></div>
      <div class="t2" id="sub">孩子开始学习后，这里会显示实时状态。</div>
    </div>
  </div>
  <div class="kpis">
    <div class="kpi"><div class="v" id="study">--</div><div class="l">本次专注时长</div></div>
    <div class="kpi"><div class="v" id="streak">--</div><div class="l">连续专注</div></div>
    <div class="kpi"><div class="v" id="pred">--</div><div class="l">30 秒分心风险</div></div>
    <div class="kpi"><div class="v" id="expr">--</div><div class="l">当前表情</div></div>
  </div>
</section>

<section class="card">
  <h2>今日汇总</h2>
  <div class="kpis">
    <div class="kpi"><div class="v" id="tdDur">--</div><div class="l">学习时长</div></div>
    <div class="kpi"><div class="v" id="tdFocus">--</div><div class="l">专注时长</div></div>
    <div class="kpi"><div class="v" id="tdAvg">--</div><div class="l">平均专注分</div></div>
    <div class="kpi"><div class="v" id="tdRisk">--</div><div class="l">分心预警</div></div>
  </div>
  <div class="week" id="tdSub">今日暂无学习记录</div>
</section>

<section class="card">
  <h2>成就徽章 <span class="pill" id="ach-count"></span></h2>
  <div class="badges" id="badges"></div>
  <div class="week" id="week"></div>
</section>

<section class="card">
  <h2>近 7 天注意力与打卡 <span class="pill">查看完整画像 →</span></h2>
  <div class="trend" id="trend"><div class="week">加载中…</div></div>
  <div class="dots" id="dots"></div>
  <div class="week" id="trendTip">单日专注 ≥10 分钟记一次打卡 · 数据加载后显示黄金时段</div>
</section>

<section class="card" onclick="location.href='/weekly'">
  <h2>本周 vs 上周 <span class="pill">查看完整周报 →</span></h2>
  <div class="vskpis">
    <div class="kpi"><div class="v" id="wFocusMin">--</div><div class="l">本周专注(分)</div></div>
    <div class="kpi"><div class="v" id="wDelta">--</div><div class="l">较上周</div></div>
    <div class="kpi"><div class="v" id="wAvgScore">--</div><div class="l">本周平均分</div></div>
  </div>
  <div class="week" id="vsSub">加载中…</div>
</section>

<section class="card">
  <h2>本周小结 <span class="pill" id="wkStreak"></span></h2>
  <pre class="report" id="wkSummary">加载中…</pre>
</section>

<section class="card">
  <h2>今日日报</h2>
  <pre class="report" id="report">加载中…</pre>
  <button onclick="sendReport()">把今日日报发送到家长邮箱 / 微信</button>
  <div class="note">需在服务端配置 SMTP 或 Webhook（见 README「每日学习日报」）。发送内容仅统计数据。</div>
  <div class="err" id="err"></div>
</section>

<script>
function fmtMin(m){ m=Math.max(0,Math.round(m||0)); return m>=60 ? (m/60).toFixed(1)+' 小时' : m+' 分钟'; }
function esc(s){ return String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }
const STATE_COLOR = {focused:'#2dd4bf', distracted:'#f87171', fatigued:'#fbbf24', away:'var(--muted)', unknown:'var(--dim)'};

async function refresh(){
  try{
    const h = await (await fetch('/api/live')).json();
    const s = h.session || {};
    const score = Math.round(s.score||0);
    const state = s.state||'unknown';
    const color = STATE_COLOR[state] || 'var(--dim)';
    document.getElementById('score').textContent = score;
    document.getElementById('ring').style.background =
      `conic-gradient(${color} ${score*3.6}deg, var(--line) 0deg)`;
    document.getElementById('state').textContent = s.state_label || '等待中';
    document.getElementById('active').textContent = s.session_active ? '学习中' : '未开始';
    const e = s.expression || {};
    let sub = '表情：' + (e.label_cn || '中性');
    if (s.forced) sub += ' · 演示触发：' + s.forced;
    else if ((s.forecast||{}).level === 'high') sub += ' · 近期容易分心，建议休息';
    document.getElementById('sub').textContent = sub;
    document.getElementById('study').textContent = fmtMin((s.study_time||0)/60);
    document.getElementById('streak').textContent = fmtMin((s.focus_streak||0)/60);
    const f = s.forecast || {};
    document.getElementById('pred').textContent = f.risk!=null ? Math.round(f.risk*100)+'%' : '--';
    document.getElementById('expr').textContent = (e.label_cn || '中性');
  }catch(e){}
}

async function loadAch(){
  try{
    const a = await (await fetch('/api/achievements')).json();
    document.getElementById('ach-count').textContent = a.earned + ' / ' + a.total;
    document.getElementById('badges').innerHTML = (a.badges||[]).map(b => `
      <div class="b ${b.earned?'on':''}">
        <div class="n">${b.earned?'★ ':''}${esc(b.name)}</div>
        <div class="p"><i style="width:${Math.round(b.progress*100)}%"></i></div>
        <div class="s">${b.value} / ${b.target} ${b.unit}</div>
      </div>`).join('');
    const w = a.week||{};
    document.getElementById('week').textContent =
      `连续学习 ${a.streak_days} 天 · 本周专注 ${fmtMin(w.focus_minutes)} / ${fmtMin(w.goal_minutes)}（${Math.round((w.progress||0)*100)}%）· 今日 ${fmtMin(a.today_focus_minutes)}`;
  }catch(e){}
}

async function loadReport(){
  try{
    const r = await (await fetch('/api/report/daily')).json();
    document.getElementById('report').textContent = r.text || '今日暂无数据';
    // 今日汇总：同一份数据填充（省一次请求）
    document.getElementById('tdDur').textContent = fmtMin(r.duration_minutes);
    document.getElementById('tdFocus').textContent = fmtMin(r.focus_minutes);
    document.getElementById('tdAvg').textContent =
      r.avg_score != null ? Number(r.avg_score).toFixed(1) : '--';
    document.getElementById('tdRisk').textContent = (r.risk_events || 0) + ' 次';
    document.getElementById('tdSub').textContent = r.sessions > 0
      ? '共 ' + r.sessions + ' 个会话 · 分心 ' + fmtMin(r.distracted_minutes)
        + ' · 娱乐 ' + fmtMin(r.fun_minutes || 0) + ' · 困惑提醒 ' + (r.confusion_events || 0) + ' 次'
      : '今日暂无学习记录';
  }catch(e){ document.getElementById('report').textContent = '日报加载失败'; }
}

async function loadTrend(){
  try{
    const data = await (await fetch('/api/analytics/overview?days=14')).json();
    const daily = data.daily || [];
    const box = document.getElementById('trend');
    if(!daily.length){ box.innerHTML = '<div class="week">暂无历史数据</div>'; return; }
    const cur = daily.slice(-7), prev = daily.slice(0, 7);
    box.innerHTML = cur.map(d => {
      const v = d.avg_score;
      const hpx = v == null ? 3 : Math.max(4, v / 100 * 74);
      const color = v == null ? 'var(--line)' : (v >= 75 ? '#22c55e' : v >= 60 ? '#2dd4bf' :
                    v >= 45 ? '#f59e0b' : '#ef4444');
      const tip = d.label + (v == null ? ' 无数据' : ' · ' + v + ' 分 · 专注 '
        + Math.round(d.focus_minutes || 0) + ' 分钟');
      return '<div class="tday" title="' + tip + '"><div class="tb" style="height:' +
        hpx + 'px;background:' + color + '"></div><div class="tl">' +
        (d.label || '').slice(3) + '</div></div>';
    }).join('');
    // 打卡点：单日专注 ≥10 分钟记一次（与小组打卡同口径）
    document.getElementById('dots').innerHTML = cur.map(d =>
      '<div class="dt"><i class="' + ((d.focus_minutes || 0) >= 10 ? 'on' : '') + '"></i>' +
      Math.round(d.focus_minutes || 0) + '分</div>').join('');
    // 黄金时段提示
    const bh = (data.totals || {}).best_hour;
    const tipEl = document.getElementById('trendTip');
    if (bh != null) {
      tipEl.textContent = '黄金时段 ' + String(bh).padStart(2, '0') + ':00-' +
        String(bh + 1).padStart(2, '0') + ':00，重要任务可安排在此时段 · 单日专注 ≥10 分钟记一次打卡';
    } else {
      tipEl.textContent = '单日专注 ≥10 分钟记一次打卡 · 继续积累后显示黄金时段';
    }
    // 本周 vs 上周
    const sum = arr => arr.reduce((a, d) => a + (d.focus_minutes || 0), 0);
    const cf = sum(cur), pf = sum(prev);
    document.getElementById('wFocusMin').textContent = Math.round(cf);
    const delta = pf > 0 ? Math.round((cf - pf) / pf * 100) : null;
    const dEl = document.getElementById('wDelta');
    if (delta == null) {
      dEl.textContent = pf > 0 ? '--' : '新一周';
      dEl.style.color = 'var(--accent-2)';
    } else {
      dEl.textContent = (delta >= 0 ? '+' : '') + delta + '%';
      dEl.style.color = delta >= 0 ? '#4ade80' : '#fbbf24';
    }
    const scored = cur.filter(d => d.avg_score != null && (d.minutes || 0) >= 1);
    const avg = scored.length
      ? (scored.reduce((a, d) => a + d.avg_score * d.minutes, 0) /
         scored.reduce((a, d) => a + d.minutes, 0)).toFixed(1) : '--';
    document.getElementById('wAvgScore').textContent = avg;
    document.getElementById('vsSub').textContent = pf > 0
      ? '上周专注 ' + Math.round(pf) + ' 分钟 · ' + (delta == null ? '' :
        (delta >= 0 ? '本周继续保持，目标再 +10%' : '本周有所回落，试试恢复固定学习时段'))
      : '上周暂无数据，本周记录将作为对比基线';
  }catch(e){ /* 趋势加载失败保持占位 */ }
}

async function sendReport(){
  const err = document.getElementById('err');
  err.textContent = '';
  try{
    const r = await fetch('/api/report/daily/send', {method:'POST',
      headers:{'Content-Type':'application/json'}, body: JSON.stringify({channel:'auto'})});
    const d = await r.json();
    if(!r.ok) throw new Error(d.detail || ('HTTP '+r.status));
    err.style.color = 'var(--accent-2)';
    err.textContent = '已发送（' + (d.channels||[]).join(' + ') + '）';
  }catch(e){ err.style.color = '#fca5a5'; err.textContent = e.message; }
}

refresh(); loadAch(); loadReport(); loadTrend(); loadWeekly();
setInterval(refresh, 2000);
setInterval(loadAch, 30000);
setInterval(loadReport, 60000);
setInterval(loadTrend, 60000);
setInterval(loadWeekly, 300000);

async function loadWeekly(){
  try{
    const w = await (await fetch('/api/weekly')).json();
    const strip = s => String(s || '').replace(/<[^>]+>/g, '');
    const lines = (w.sentences || []).slice(0, 4).map(s => '· ' + strip(s));
    const tip = (w.tips || [])[0];
    if (tip) lines.push('建议：' + strip(tip[1] || tip));
    document.getElementById('wkSummary').textContent =
      lines.length ? lines.join('\n') : '本周暂无学习记录';
    document.getElementById('wkStreak').textContent =
      w.streak_days ? '连续学习 ' + w.streak_days + ' 天' : '';
  }catch(e){
    document.getElementById('wkSummary').textContent = '周报加载失败';
  }
}
</script>
</div>
</body></html>"""

def _widget_html():
    """可嵌入任何网课平台的迷你状态卡片（iframe friendly）。"""
    return """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" href="/static/img/favicon.svg" type="image/svg+xml">
<title>慧眸认知 · 状态卡片</title>
<style>
*{box-sizing:border-box}
html,body{margin:0;background:transparent}
body{font-family:"Microsoft YaHei",system-ui,sans-serif;color:var(--text);padding:0}
.card{background:linear-gradient(160deg,var(--card-2),var(--bg));border:1px solid var(--line);border-radius:16px;
      padding:14px 16px;display:flex;align-items:center;gap:14px;max-width:360px}
.ring{width:72px;height:72px;border-radius:50%;flex:none;position:relative;display:flex;
      align-items:center;justify-content:center;background:conic-gradient(#2dd4bf 0deg,var(--line) 0deg)}
.ring::after{content:"";position:absolute;inset:7px;border-radius:50%;background:var(--card-2)}
.ring b{position:relative;z-index:1;font-size:19px}
.t1{font-size:14px;font-weight:600;display:flex;align-items:center;gap:8px}
.dot{width:8px;height:8px;border-radius:50%;background:var(--dim)}
.dot.on{background:#2dd4bf;box-shadow:0 0 0 3px #2dd4bf33}
.t2{font-size:12px;color:var(--muted);margin-top:5px;line-height:1.6}
.badge{font-size:11px;background:var(--card-hover);color:#93c5fd;border-radius:999px;padding:1px 8px}
.warn{color:#fbbf24}
.danger{color:#f87171}
a{color:#22d3ee;text-decoration:none;font-size:11px}
</style></head><body>
<div class="card">
  <div class="ring" id="ring"><b id="score">--</b></div>
  <div style="flex:1;min-width:0">
    <div class="t1"><span class="dot" id="dot"></span><span id="state">等待学习</span>
      <span class="badge" id="pomo" style="display:none"></span></div>
    <div class="t2" id="sub">慧眸认知 · 实时专注状态</div>
    <div class="t2"><a href="/" target="_blank">打开完整仪表盘 →</a></div>
  </div>
</div>
<script>
const C = {focused:'#2dd4bf', distracted:'#f87171', fatigued:'#fbbf24', away:'var(--muted)', unknown:'var(--dim)'};
async function refresh(){
  try{
    const h = await (await fetch('/api/live')).json();
    const s = h.session||{};
    const sc = Math.round(s.score||0), st = s.state||'unknown', col = C[st]||'var(--dim)';
    score.textContent = sc;
    ring.style.background = `conic-gradient(${col} ${sc*3.6}deg, var(--line) 0deg)`;
    state.textContent = s.state_label || '等待学习';
    dot.className = 'dot' + (s.session_active?' on':'');
    const f = s.forecast||{}, e = s.expression||{};
    let sub = s.session_active ? `专注 ${Math.round((s.study_time||0)/60)} 分钟 · 表情 ${e.label_cn||'中性'}` : '点击开始会话后显示实时状态';
    if(f.risk!=null && f.risk>=0.65) sub += ` · <span class="warn">分心风险 ${Math.round(f.risk*100)}%</span>`;
    if(st==='distracted') sub = '<span class="danger">检测到分心，已提醒回到学习</span>';
    if(st==='fatigued') sub = '<span class="warn">检测到疲劳，建议休息一下</span>';
    sub2.innerHTML = sub;
    const p = s.pomodoro||{};
    if(p.active && p.phase){ pomo.style.display=''; pomo.textContent=(p.phase==='focus'?'专注':'休息')+' '+Math.ceil(p.remaining||0)+'s'; }
    else pomo.style.display='none';
    // postMessage 桥：父页面（网课平台）无需同源/轮询即可收到状态，跨域 iframe 也能用
    try{ parent.postMessage({type:'huimou:state', score:sc, state:st,
      state_label:s.state_label||'', risk:(f.risk==null?null:f.risk),
      expression:(e.label_cn||''), active:!!s.session_active}, '*'); }catch(e2){}
  }catch(e){}
}
// 兼容不同浏览器：用 id 直接引用
const ring = document.getElementById('ring'), score = document.getElementById('score');
const state = document.getElementById('state'), dot = document.getElementById('dot');
const sub2 = document.getElementById('sub'), pomo = document.getElementById('pomo');
refresh(); setInterval(refresh, 2000);
</script>
</body></html>"""

def _embed_html():
    """iframe 嵌入示例：模拟网课播放器，分心自动暂停 / 疲劳自动降速。"""
    return """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" href="/static/img/favicon.svg" type="image/svg+xml">""" + pages.CSS_LINK + """
<title>慧眸认知 · 嵌入示例（网课平台）</title>
<style>
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font-family:"Microsoft YaHei",system-ui,sans-serif;
     padding:0}
.page{max-width:1080px;margin:0 auto;padding:26px 20px 0}
h1{font-size:22px;margin:0 0 4px}
.meta{color:var(--muted);font-size:13px;line-height:1.8}
a{color:#22d3ee;text-decoration:none}
.layout{display:grid;grid-template-columns:1fr 340px;gap:16px;margin-top:18px}
@media(max-width:860px){.layout{grid-template-columns:1fr}}
.card{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:16px;overflow:hidden}
.screen{height:330px;border-radius:12px;position:relative;overflow:hidden;
        background:linear-gradient(135deg,#123 0%,#1a2a4a 45%,#0c2233 100%)}
.screen::before{content:"";position:absolute;inset:0;
        background:radial-gradient(circle at 30% 20%,#2dd4bf22,transparent 55%);}
.play{position:absolute;inset:0;display:flex;flex-direction:column;align-items:center;
      justify-content:center;gap:14px;color:var(--text)}
.play .circle{width:74px;height:74px;border-radius:50%;background:#0ea5b7;display:flex;
      align-items:center;justify-content:center;font-size:30px;color:#fff;cursor:pointer;
      box-shadow:0 8px 30px #0ea5b755}
.title{font-size:17px;font-weight:600}
.desc{font-size:12.5px;color:var(--muted)}
.bar{position:absolute;left:0;right:0;bottom:0;height:6px;background:#ffffff18}
.bar i{display:block;height:100%;width:0;background:#2dd4bf;transition:width .9s linear}
.overlay{position:absolute;inset:0;display:none;flex-direction:column;align-items:center;
         justify-content:center;gap:10px;background:var(--bg)cc;backdrop-filter:blur(3px);z-index:2}
.overlay .big{font-size:22px;font-weight:700}
.overlay .sm{font-size:13px;color:var(--text)}
.speed{position:absolute;top:12px;right:12px;background:var(--bg)aa;border:1px solid #fbbf2455;
       color:#fbbf24;border-radius:999px;padding:3px 10px;font-size:12px;display:none}
.controls{display:flex;flex-wrap:wrap;gap:8px;margin-top:14px}
button{background:var(--card-hover);color:var(--text);border:1px solid var(--line);border-radius:10px;
       padding:9px 14px;font-size:13px;cursor:pointer}
button:hover{border-color:#22d3ee;color:#22d3ee}
button.primary{background:#0ea5b7;border-color:#0ea5b7;color:#fff}
button.primary:hover{background:#22d3ee;color:#062a33}
input{background:var(--card-2);border:1px solid var(--line);color:var(--text);border-radius:10px;
      padding:9px 12px;font-size:13px;outline:none;flex:1;min-width:160px}
input:focus{border-color:#22d3ee}
.marks{display:flex;flex-wrap:wrap;gap:6px;margin-top:8px}
.marks span{font-size:12px;color:#fbbf24;border:1px solid #fbbf2455;border-radius:999px;
            padding:2px 10px}
.sparklive{position:absolute;left:0;right:0;bottom:6px;height:34px;opacity:.85;pointer-events:none}
.logbox{max-height:230px;overflow-y:auto;font-size:12.5px;line-height:1.9}
.logbox .lg{display:flex;gap:8px;padding:5px 8px;border-bottom:1px dashed var(--line)}
.logbox .lg .t{color:var(--dim);flex:none;font-family:var(--mono)}
.logbox .lg.act{color:#fbbf24}
.logbox .lg.rec{color:#86efac}
.codebox{position:relative;background:var(--bg);border:1px solid var(--line);border-radius:10px;
         padding:12px 12px 8px;margin-top:10px}
.codebox pre{margin:0;white-space:pre-wrap;word-break:break-all;font-size:12px;line-height:1.8;
             font-family:var(--mono),monospace;color:#a5f3fc}
.codebox .copy{position:absolute;top:8px;right:8px;background:var(--card-hover);border:1px solid var(--line);
               color:var(--muted);border-radius:8px;padding:3px 10px;font-size:11.5px;cursor:pointer}
.codebox .copy:hover{color:#22d3ee;border-color:#22d3ee}
.kv{display:flex;justify-content:space-between;font-size:13px;color:var(--muted);
    padding:7px 0;border-bottom:1px dashed var(--line)}
.kv b{color:var(--text)}
.note{background:var(--card-2);border-left:3px solid #22d3ee;border-radius:10px;padding:10px 14px;
      font-size:12.5px;color:var(--text);line-height:1.9;margin-top:14px}
code{background:var(--bg);border:1px solid var(--line);border-radius:6px;padding:1px 6px;font-size:12px}
</style></head><body>""" + pages.topbar("embed") + """<div class="page">
<h1>iframe 嵌入示例 · 第三方网课平台</h1>
<p class="meta">慧眸认知提供 <code>/widget</code> 状态卡片，任何网课站点一行 iframe 即可接入；
再通过 <code>/api/live</code> 实现「分心自动暂停、疲劳自动降速」的主动干预闭环。</p>

<div class="layout">
  <section class="card">
    <h2 style="font-size:15px;margin:0 0 10px">模拟网课播放器</h2>
    <div class="screen">
      <div class="play" id="playLayer">
        <div class="circle" id="playBtn">▶</div>
        <div class="title">第 3 讲 · 二次函数与图像</div>
        <div class="desc">数学 · 高一 · 32 分钟</div>
      </div>
      <div class="overlay" id="overlay">
        <div class="big" id="ovTitle">已自动暂停</div>
        <div class="sm" id="ovSub">检测到注意力下降，已暂停播放</div>
      </div>
      <div class="speed" id="speedTag">已降速 0.75x</div>
      <svg class="sparklive" id="liveSpark" preserveAspectRatio="none" viewBox="0 0 300 34"></svg>
      <div class="bar"><i id="progress"></i></div>
    </div>
    <div class="controls">
      <button class="primary" onclick="togglePlay()" id="toggleBtn">暂停</button>
      <button onclick="trigger('distracted')">模拟分心（1）</button>
      <button onclick="trigger('fatigued')">模拟疲劳（2）</button>
      <button onclick="trigger('extra_face')">他人干扰（3）</button>
      <button onclick="trigger('away')">模拟离开</button>
      <button onclick="trigger('focused')">恢复正常</button>
    </div>
    <div class="controls" style="margin-top:8px">
      <input id="chInput" placeholder="章节标题（如：例 3 · 顶点式）">
      <button onclick="markChapter()">打点本章</button>
      <button onclick="exportChapters()">导出章节 CSV</button>
    </div>
    <div class="marks" id="marks"></div>
    <div class="desc" id="markTip" style="margin-top:6px">打点后，学习报告「课程低谷定位」会自动把注意力低谷对齐到课程内容。</div>
    <div class="note">演示：按 <b>1 / 2 / 3 / 4</b> 触发分心/疲劳/干扰/离开，<b>0</b> 恢复正常。播放器监听到状态变化后自动暂停或降速；
    主动干预 + 番茄钟 + 分心预测，形成「感知 → 决策 → 干预」闭环。</div>
  </section>

  <section class="card">
    <h2 style="font-size:15px;margin:0 0 10px">嵌入的状态卡片（/widget）</h2>
    <iframe src="/widget" title="慧眸认知状态卡片"
      style="width:100%;height:130px;border:0;border-radius:12px;background:transparent"></iframe>
    <div style="margin-top:12px">
      <div class="kv"><span>会话状态</span><b id="kActive">--</b></div>
      <div class="kv"><span>注意力分数</span><b id="kScore">--</b></div>
      <div class="kv"><span>当前状态</span><b id="kState">--</b></div>
      <div class="kv"><span>30s 分心风险</span><b id="kRisk">--</b></div>
      <div class="kv"><span>表情</span><b id="kExpr">--</b></div>
      <div class="kv"><span>widget postMessage 桥</span><b id="kBridge">未收到</b></div>
    </div>
    <div class="note">嵌入代码：<br><code>&lt;iframe src="http://你的IP:8012/widget"&gt;&lt;/iframe&gt;</code></div>
  </section>

  <section class="card">
    <h2 style="font-size:15px;margin:0 0 10px">接入代码（两步接入任何网课平台）</h2>
    <p class="meta" style="margin:0">① 一行 iframe 嵌入状态卡片：</p>
    <div class="codebox"><button class="copy" onclick="copyCode(this)">复制</button><pre id="codeIframe">&lt;iframe src="http://你的IP:8012/widget" style="width:360px;height:120px;border:0"&gt;&lt;/iframe&gt;</pre></div>
    <p class="meta" style="margin:12px 0 0">② 轮询 <code>/api/live</code> 实现主动干预（分心暂停 / 疲劳降速）：</p>
    <div class="codebox"><button class="copy" onclick="copyCode(this)">复制</button><pre id="codePoll">setInterval(async () => {
  const s = (await (await fetch('/api/live')).json()).session || {};
  if (s.state === 'distracted') player.pause();   // 分心 → 暂停
  if (s.state === 'fatigued')   player.rate(0.75); // 疲劳 → 降速
}, 1500);</pre></div>
    <p class="meta" style="margin:12px 0 0">也可用 WebSocket <code>/ws</code> 推送（10Hz，无需轮询），
    或监听 <code>postMessage</code>（跨域 iframe 友好，状态卡片每 2 秒向父页面推送）：</p>
    <div class="codebox"><button class="copy" onclick="copyCode(this)">复制</button><pre id="codeMsg">window.addEventListener('message', e => {
  if (e.data && e.data.type === 'huimou:state') {
    console.log('专注分', e.data.score, '状态', e.data.state_label,
                '风险', e.data.risk, '学习中', e.data.active);
  }
});</pre></div>
    <p class="meta" style="margin:12px 0 0">打点接口 <code>POST /api/session/chapter</code> 可把课程章节与注意力曲线对齐。</p>
  </section>

  <section class="card">
    <h2 style="font-size:15px;margin:0 0 10px">干预事件日志 <span class="pill" id="logCount">0</span>
      <button style="float:right" onclick="document.getElementById('logBox').innerHTML=''">清空</button></h2>
    <div class="logbox" id="logBox"><div class="lg"><span class="t">--:--:--</span>等待状态变化…（模拟触发 1/2/3/4/0 可看到播放器的自动干预）</div></div>
  </section>
</div>

<script>
let playing = true, progress = 0, autoPaused = false, speed = 1, wasState = '';
const overlay = document.getElementById('overlay');
const speedTag = document.getElementById('speedTag');
const progressEl = document.getElementById('progress');
const toggleBtn = document.getElementById('toggleBtn');
const playLayer = document.getElementById('playLayer');

// ---- 干预事件日志（给集成方看播放器收到什么、何时干预）----
let logN = 0;
function logLine(text, cls){
  const box = document.getElementById('logBox');
  if (box.firstChild && box.firstChild.textContent.indexOf('等待状态变化') >= 0) box.innerHTML = '';
  const div = document.createElement('div');
  div.className = 'lg' + (cls ? ' ' + cls : '');
  div.innerHTML = '<span class="t">' + new Date().toTimeString().slice(0, 8) + '</span><span>' +
    String(text).replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c])) + '</span>';
  box.insertBefore(div, box.firstChild);
  while (box.children.length > 30) box.removeChild(box.lastChild);
  document.getElementById('logCount').textContent = ++logN;
}

// ---- 播放器底部实时注意力曲线 ----
const sparkData = [];
function drawSpark(){
  const svg = document.getElementById('liveSpark');
  if (sparkData.length < 2){ svg.innerHTML = ''; return; }
  const n = sparkData.length;
  const pts = sparkData.map((v, i) =>
    (300 * i / (n - 1)).toFixed(1) + ',' + (32 - Math.max(0, Math.min(100, v)) / 100 * 30).toFixed(1));
  svg.innerHTML = '<polygon points="0,34 ' + pts.join(' ') + ' 300,34" fill="rgba(45,212,191,.18)"/>' +
    '<polyline points="' + pts.join(' ') + '" fill="none" stroke="#2dd4bf" stroke-width="1.6"/>';
}

function copyCode(btn){
  const pre = btn.parentElement.querySelector('pre');
  const txt = pre.textContent;
  const done = () => { btn.textContent = '已复制'; setTimeout(() => btn.textContent = '复制', 1500); };
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(txt).then(done).catch(() => {});
  } else {
    const ta = document.createElement('textarea');
    ta.value = txt; document.body.appendChild(ta); ta.select();
    try { document.execCommand('copy'); done(); } catch (e) {}
    ta.remove();
  }
}

function setPlaying(v){
  playing = v;
  toggleBtn.textContent = v ? '暂停' : '播放';
  playLayer.querySelector('.circle').textContent = v ? '❚❚' : '▶';
  if(v){ overlay.style.display = 'none'; autoPaused = false; }
}
function togglePlay(){ setPlaying(!playing); }

setInterval(() => {
  if (playing) {
    progress = (progress + 0.08 * speed) % 100;
    progressEl.style.width = progress + '%';
  }
}, 900);

async function trigger(kind){
  try{
    await fetch('/api/demo/trigger', {method:'POST',
      headers:{'Content-Type':'application/json'}, body: JSON.stringify({kind})});
  }catch(e){}
}

async function poll(){
  try{
    const h = await (await fetch('/api/live')).json();
    const s = h.session || {};
    const st = s.state || 'unknown';
    const f = s.forecast || {}, e = s.expression || {};
    document.getElementById('kActive').textContent = s.session_active ? '学习中' : '未开始';
    document.getElementById('kScore').textContent = Math.round(s.score||0) + ' 分';
    document.getElementById('kState').textContent = s.state_label || '--';
    document.getElementById('kRisk').textContent = f.risk!=null ? Math.round(f.risk*100)+'%' : '--';
    document.getElementById('kExpr').textContent = e.label_cn || '--';

    // 播放器底部实时注意力曲线（最近 60 个采样 ≈ 90 秒）
    if (s.session_active) {
      sparkData.push(s.score || 0);
      if (sparkData.length > 60) sparkData.shift();
      drawSpark();
    }

    if(st !== wasState && s.session_active){
      wasState = st;
      if(st === 'distracted' || st === 'away'){
        if(playing){ autoPaused = true; }
        setPlaying(false);
        overlay.style.display = 'flex';
        overlay.querySelector('.big').textContent = st === 'away' ? '已自动暂停（暂时离开）' : '已自动暂停';
        overlay.querySelector('.sm').textContent = st === 'away'
          ? '检测到暂时离开，暂停播放等待回来'
          : '检测到注意力下降，已暂停播放并提醒';
        speedTag.style.display = 'none'; speed = 1;
        logLine(st === 'away'
          ? '状态 → 暂时离开：player.pause()（回来后自动恢复）'
          : '状态 → 分心：player.pause() 并提醒学生', 'act');
      } else if(st === 'fatigued'){
        speed = 0.75;
        speedTag.style.display = 'block';
        speedTag.textContent = '已降速 0.75x';
        if(!playing) setPlaying(true);
        logLine('状态 → 疲劳：player.rate(0.75) 降速播放', 'act');
      } else if(st === 'focused'){
        const resumed = autoPaused;
        speed = 1; speedTag.style.display = 'none';
        if(resumed){ setPlaying(true); autoPaused = false; }
        logLine('状态 → 恢复专注：player.rate(1)' + (resumed ? '，恢复播放' : '，继续正常播放'), 'rec');
      } else {
        logLine('状态 → ' + (s.state_label || st), '');
      }
    }
  }catch(e){}
}
poll(); setInterval(poll, 1500);

document.addEventListener('keydown', ev => {
  const map = {'1':'distracted','2':'fatigued','3':'extra_face','4':'away','0':'focused'};
  if(map[ev.key]) trigger(map[ev.key]);
});

const COURSE_S = 32 * 60;
let chapters = [];
function fmtTs(s){ s = Math.max(0, Math.round(s)); return Math.floor(s/60) + ':' + String(s%60).padStart(2,'0'); }
function escHtml(s){ return String(s ?? '').replace(/[&<>"']/g, m => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[m]); }
function renderMarks(){
  document.getElementById('marks').innerHTML = chapters.map((c, i) =>
    `<span>${i+1}. 会话 ${fmtTs(c.t)} 《${escHtml(c.title)}》 · 视频 ${fmtTs(c.course_pos || 0)}</span>`
  ).join('');
}
async function markChapter(){
  const inp = document.getElementById('chInput');
  const tip = document.getElementById('markTip');
  const title = inp.value.trim() || ('第 ' + (chapters.length + 1) + ' 课');
  const course_pos = Math.round(progress / 100 * COURSE_S);
  try{
    const r = await fetch('/api/session/chapter', {method:'POST',
      headers:{'Content-Type':'application/json'},
      body: JSON.stringify({title: title, course_pos: course_pos})});
    const d = await r.json();
    if(r.status !== 200){
      tip.textContent = '打点失败：' + (d.detail || '请先开始一次学习会话');
      return;
    }
    chapters.push({t: d.t, title: d.title, course_pos: d.course_pos});
    renderMarks();
    inp.value = '';
    tip.textContent = '已打点：' + d.title + '（会话 ' + fmtTs(d.t) + ' / 视频 ' + fmtTs(d.course_pos || 0) + '）';
  }catch(e){ tip.textContent = '无法连接本地服务（慧眸认知未启动？）'; }
}
document.getElementById('chInput').addEventListener('keydown', ev => {
  if(ev.key === 'Enter') markChapter();
});

function exportChapters(){
  if (!chapters.length){ alert('还没有章节打点，先打点本章。'); return; }
  const lines = ['序号,会话时间(秒),会话时间,视频时间(秒),视频时间,章节标题'];
  chapters.forEach((c, i) => {
    lines.push([i + 1, Math.round(c.t), fmtTs(c.t), Math.round(c.course_pos || 0),
      fmtTs(c.course_pos || 0), '"' + String(c.title).replace(/"/g, '""') + '"'].join(','));
  });
  const blob = new Blob(['\\ufeff' + lines.join('\\n')], {type: 'text/csv;charset=utf-8'});
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = '章节打点_' + new Date().toISOString().slice(0, 10) + '.csv';
  a.click();
  URL.revokeObjectURL(a.href);
}

// postMessage 桥监听：widget 每 2 秒推一次状态（跨域 iframe 同样有效）
window.addEventListener('message', e => {
  const d = e.data;
  if (!d || d.type !== 'huimou:state') return;
  const el = document.getElementById('kBridge');
  el.textContent = '收到：' + d.score + ' 分 · ' + (d.state_label || d.state) +
    (d.risk != null ? ' · 风险 ' + Math.round(d.risk * 100) + '%' : '');
  logLine('postMessage 收到状态：' + d.score + ' 分 / ' + (d.state_label || d.state) +
    (d.risk != null ? ' / 风险 ' + Math.round(d.risk * 100) + '%' : ''), 'rec');
});
</script>
</div></body></html>"""

def register(ctx: "AppContext") -> APIRouter:
    """挂载本域全部路由（源自 app.py 闭包，行为不变）。"""
    router = APIRouter()
    cfg = ctx.cfg
    manager = ctx.manager
    classroom = ctx.classroom
    pipeline = ctx.pipeline
    notifier = ctx.notifier
    app_state = ctx.app_state

    @router.get("/favicon.ico")
    async def favicon():
        """站点/桌面应用窗口图标：优先真正的多尺寸 ICO（任务栏与 --app 窗口图标用），
        缺失时回退 SVG。"""
        ico = app_config.STATIC_DIR / "img" / "favicon.ico"
        if ico.is_file():
            return FileResponse(ico, media_type="image/x-icon",
                                headers={"Cache-Control": "public, max-age=86400"})
        return FileResponse(app_config.STATIC_DIR / "img" / "favicon.svg",
                            media_type="image/svg+xml",
                            headers={"Cache-Control": "public, max-age=3600"})

    @router.api_route("/hybridaction/{rest:path}", methods=["GET", "POST"])
    async def browser_extension_noise(rest: str):
        """浏览器插件探测请求（如 zybTrackerStatisticsAction）：静默 204，避免日志噪声。"""
        return Response(status_code=204)

    @router.get("/api/snapshot")
    async def snapshot_jpeg():
        """单帧 JPEG 快照（MJPEG 不可用时的降级方案）。"""
        jpeg, seq = pipeline.get_jpeg()
        if jpeg is None:
            raise HTTPException(status_code=404, detail="当前没有可用画面")
        return Response(content=jpeg, media_type="image/jpeg",
                        headers={"Cache-Control": "no-store", "X-Frame-Seq": str(seq)})

    @router.post("/api/camera/restart")
    async def camera_restart():
        # 重启会同步 join 摄像头线程（可能卡在 cap.read() 长达 8 秒），
        # 必须放到工作线程执行，否则事件循环被阻塞，全部接口/WS 一起冻结
        ok = await asyncio.to_thread(pipeline.restart_camera)
        return {"ok": ok, "mode": pipeline.mode}

    @router.get("/api/health")
    async def health():
        h = pipeline.health()
        h.update({
            "version": cfg.version,
            "calibration": pipeline.calibration_status(),
            "session": manager.snapshot(),
            "predictor": manager.predictor.status(),
            "notify": notifier.status(),
            "coach": coach.status(cfg),
            "classroom": {"active": classroom.active, "seats": classroom.seat_count,
                          "mode": classroom.mode},
        })
        return h

    @router.get("/api/live")
    async def live():
        """轻量实时快照：仅供 /m、/widget、/embed 等高频轮询页使用。

        /api/health 聚合了校准/预测器/通知/教练等全部子系统状态，
        多端 1.5~2s 一拍轮询它属于重负载；本端点只含会话快照，
        字段形状与 /api/health 的 session 子对象一致（h.session）。
        """
        return {"session": manager.snapshot()}

    @router.post("/api/app-ping")
    async def app_ping():
        """桌面应用心跳：页面存活期间每 3 秒上报一次（sendBeacon）。"""
        app_state["last_ping"] = time.time()
        return Response(status_code=204)

    @router.get("/api/app-status")
    async def app_status():
        """启动器轮询：应用窗口是否仍有页面在场（WS 连接数 / 最近心跳年龄）。"""
        lp = app_state.get("last_ping") or 0.0
        return {
            "ws_clients": int(app_state.get("ws", 0)),
            "ping_age_s": round(time.time() - lp, 1) if lp else None,
        }

    @router.post("/api/demo/trigger")
    async def demo_trigger(request: Request):
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="请求体必须是 JSON 对象")
        kind = body.get("kind")
        if kind is not None and not isinstance(kind, str):
            raise HTTPException(status_code=400,
                                detail="kind 必须是字符串（distracted/fatigued/extra_face/away/focused）")
        res = pipeline.trigger(kind)
        if not res.get("ok"):
            raise HTTPException(status_code=400, detail=res.get("error", "触发失败"))
        return res

    @router.get("/settings", response_class=HTMLResponse)
    async def settings_page():
        """设置页：演示面板开关等运行时偏好（持久化到 data/settings.json）。"""
        return HTMLResponse(_settings_html(app_settings.get_settings(),
                                           demo_mode=pipeline.mode == "demo",
                                           version=cfg.version))

    @router.get("/about", response_class=HTMLResponse)
    async def about_page():
        """关于页：项目名、版本、作者与技术栈声明。"""
        return HTMLResponse(_about_html(version=cfg.version))

    @router.get("/m", response_class=HTMLResponse)
    async def mobile_page():
        """手机家长端：学习状态、成就与日报（只读数值，无画面，保护隐私）。"""
        return HTMLResponse(_mobile_html())

    @router.get("/widget", response_class=HTMLResponse)
    async def widget_page():
        """可 iframe 嵌入第三方网课平台的迷你状态卡片。"""
        return HTMLResponse(_widget_html())

    @router.get("/embed", response_class=HTMLResponse)
    async def embed_page():
        """iframe 嵌入示例「网课平台」：分心自动暂停、疲劳自动降速。"""
        return HTMLResponse(_embed_html())

    return router
