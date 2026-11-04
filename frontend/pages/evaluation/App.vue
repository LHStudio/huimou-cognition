<template>
  <div style="display:contents"></div>
</template>

<script setup>
// 评价页数据渲染（结构/口径与原 server 端模板逐块等价，仅换为前端渲染）。
import { onMounted } from 'vue'

const esc = s => String(s == null ? '' : s)
  .replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))
const fmt1 = v => (v == null ? '--' : Number(v).toFixed(1))

function hexRadar(dims) {
  const pts = (dims || []).filter(d => d && d.score != null).slice(0, 6)
  if (pts.length < 3) return ''
  const cx = 95, cy = 95, r = 62, n = pts.length
  const xy = (i, f) => {
    const ang = -Math.PI / 2 + 2 * Math.PI * i / n
    return [cx + r * f * Math.cos(ang), cy + r * f * Math.sin(ang)]
  }
  const fmt = p => p[0].toFixed(1) + ',' + p[1].toFixed(1)
  let out = ''
  for (const frac of [0.25, 0.5, 0.75, 1.0]) {
    out += '<polygon points="' + pts.map((_, i) => fmt(xy(i, frac))).join(' ') +
      '" fill="none" stroke="var(--line)" stroke-width="1"/>'
  }
  for (let i = 0; i < n; i++) {
    const e = xy(i, 1.0)
    out += '<line x1="' + cx.toFixed(1) + '" y1="' + cy.toFixed(1) + '" x2="' + e[0].toFixed(1) +
      '" y2="' + e[1].toFixed(1) + '" stroke="var(--line)" stroke-width="1"/>'
  }
  let poly = [], dots = '', labels = ''
  pts.forEach((d, i) => {
    const v = Math.max(0, Math.min(100, Number(d.score) || 0))
    const p = xy(i, Math.max(0.07, v / 100))
    poly.push(fmt(p))
    dots += '<circle cx="' + p[0].toFixed(1) + '" cy="' + p[1].toFixed(1) + '" r="2.6" fill="var(--accent)"/>'
    const lx = (i => { const q = xy(i, 1.24); return q[0] })(i), ly = (i => { const q = xy(i, 1.24); return q[1] })(i)
    const anchor = Math.abs(lx - cx) <= 8 ? 'middle' : (lx < cx ? 'end' : 'start')
    const color = v >= 75 ? 'var(--ok)' : (v >= 55 ? 'var(--warn)' : 'var(--alert)')
    labels += '<text x="' + lx.toFixed(1) + '" y="' + ly.toFixed(1) + '" text-anchor="' + anchor +
      '" font-size="10.5" fill="var(--muted)">' + esc(d.label || '') + '</text>' +
      '<text x="' + lx.toFixed(1) + '" y="' + (ly + 12).toFixed(1) + '" text-anchor="' + anchor +
      '" font-size="10.5" font-weight="700" fill="' + color + '">' + v.toFixed(0) + '</text>'
  })
  out += '<polygon points="' + poly.join(' ') +
    '" fill="var(--ver-bg)" stroke="var(--accent)" stroke-width="2" stroke-linejoin="round"/>'
  return '<svg viewBox="0 0 190 190" style="width:230px;max-width:100%;display:block;margin:0 auto">' +
    out + dots + labels + '</svg>'
}

function miniSpark(values, w = 150, h = 34, color = 'var(--accent)') {
  const seq = (values || []).filter(v => v != null)
  if (seq.length < 2) return ''
  const lo = Math.min(...seq), hi = Math.max(...seq), span = Math.max(1e-6, hi - lo)
  const pts = seq.map((v, i) => [3 + (w - 6) * i / (seq.length - 1),
    3 + (h - 6) * (1 - (v - lo) / span)])
  return '<svg viewBox="0 0 ' + w + ' ' + h + '" width="' + w + '" height="' + h + '">' +
    '<polyline points="' + pts.map(p => p[0].toFixed(1) + ',' + p[1].toFixed(1)).join(' ') +
    '" fill="none" stroke="' + color + '" stroke-width="2" stroke-linejoin="round"/></svg>'
}

function scoreTrend(rows, w = 640, h = 120) {
  const seq = (rows || []).slice().reverse().filter(r => r.total_score != null).map(r => Number(r.total_score))
  if (seq.length < 2) return ''
  const lo0 = Math.min(...seq), hi = Math.max(...seq)
  const pad = Math.max(4, (hi - lo0) * 0.18)
  const loP = Math.max(0, lo0 - pad)
  const span = Math.max(1e-6, hi + pad - loP)
  const pts = seq.map((v, i) => [10 + (w - 20) * i / (seq.length - 1),
    10 + (h - 44) * (1 - (v - loP) / span)])
  const line = pts.map(p => p[0].toFixed(1) + ',' + p[1].toFixed(1)).join(' ')
  const area = 'M' + pts[0][0].toFixed(1) + ',' + (h - 26).toFixed(1) + ' ' +
    pts.map(p => 'L' + p[0].toFixed(1) + ',' + p[1].toFixed(1)).join(' ') +
    ' L' + pts[pts.length - 1][0].toFixed(1) + ',' + (h - 26).toFixed(1) + ' Z'
  const dots = pts.map(p => '<circle cx="' + p[0].toFixed(1) + '" cy="' + p[1].toFixed(1) +
    '" r="3" fill="var(--card)" stroke="var(--accent)" stroke-width="2"/>').join('')
  const first = seq[0], last = seq[seq.length - 1], best = Math.max(...seq)
  return '<svg viewBox="0 0 ' + w + ' ' + h + '" style="width:100%;height:auto">' +
    '<path d="' + area + '" fill="var(--ver-bg)" stroke="none"/>' +
    '<polyline points="' + line + '" fill="none" stroke="var(--accent)" stroke-width="2.2" stroke-linejoin="round"/>' +
    dots +
    '<text x="' + pts[0][0].toFixed(1) + '" y="' + (h - 10) + '" text-anchor="start" font-size="11" fill="var(--dim)">首次 ' + first.toFixed(1) + '</text>' +
    '<text x="' + (w - 10).toFixed(1) + '" y="' + (h - 10) + '" text-anchor="end" font-size="11" fill="var(--accent-2)">最新 ' + last.toFixed(1) + '</text>' +
    '<text x="' + ((pts[0][0] + pts[pts.length - 1][0]) / 2).toFixed(1) + '" y="' + (h - 10) + '" text-anchor="middle" font-size="11" fill="var(--dim)">最高 ' + best.toFixed(1) + '</text>' +
    '</svg>'
}

const notes = (title, cls, items) => {
  const lis = (items || []).map(i => '<li>' + esc(i) + '</li>').join('') || '<li>—</li>'
  return '<div class="note"><span class="ntitle ' + cls + '">' + esc(title) + '</span><ul>' + lis + '</ul></div>'
}

function renderEmpty() {
  return '<div class="empty-box">' +
    '<p>暂无评价</p>' +
    '<p class="hint">在仪表盘完成一次学习会话（建议 ≥10 分钟）后，' +
    '系统会自动生成多维 AI 评价：六维评分、亮点、待改进项与可执行的下一步动作。</p>' +
    '<p><a class="btn" href="/">去仪表盘开始学习 →</a></p></div>'
}

let cmpData = [] // 评价对比数据；注意 innerHTML 注入的 <script> 不会执行，必须走真实事件绑定

function fillCmpSel() {
  if (cmpData.length < 2) return
  const a = document.getElementById('cmpA'), b = document.getElementById('cmpB')
  if (!a || !b) return
  const opts = cmpData.map((r, i) =>
    '<option value="' + i + '">' + esc(r.sid.slice(-6)) + ' · ' + esc(r.ts) +
    ' · ' + (r.total == null ? '-' : r.total) + '分</option>').join('')
  a.innerHTML = opts; b.innerHTML = opts
  a.value = 0
  b.value = Math.min(1, cmpData.length - 1)
  a.onchange = renderCmp
  b.onchange = renderCmp
  renderCmp()
}

function renderCmp() {
  const a = document.getElementById('cmpA'), b = document.getElementById('cmpB')
  if (!a || !b) return
  const ra = cmpData[+a.value] || {}
  const rb = cmpData[+b.value] || {}
  const dims = ra.dims || []
  const dimB = {}
  ;(rb.dims || []).forEach(x => { dimB[x.key] = x })
  const row = x => {
    const va = x.score, vb = (dimB[x.key] || {}).score
    const d = (va != null && vb != null) ? (vb - va) : null
    const dTxt = d == null ? '--' : (d >= 0 ? '+' : '') + d.toFixed(1)
    const dCol = d == null ? 'var(--dim)' : (d >= 0 ? 'var(--ok)' : 'var(--warn)')
    return '<tr><td>' + esc(x.label) + '</td><td>' + (va == null ? '-' : va) + '</td>' +
      '<td>' + (vb == null ? '-' : vb) + '</td>' +
      '<td style="color:' + dCol + ';font-weight:700">' + dTxt + '</td></tr>'
  }
  const tot = (ra.total != null && rb.total != null) ? rb.total - ra.total : null
  const totTxt = tot == null ? '--' : (tot >= 0 ? '+' : '') + tot.toFixed(1)
  const totCol = tot == null ? 'var(--dim)' : (tot >= 0 ? 'var(--ok)' : 'var(--warn)')
  const out = document.getElementById('cmpOut')
  if (out) out.innerHTML =
    "<table class='hist' style='margin-top:10px'><thead><tr><th>维度</th>" +
    '<th>' + esc(ra.sid.slice(-6)) + '（' + esc(ra.ts) + '）</th>' +
    '<th>' + esc(rb.sid.slice(-6)) + '（' + esc(rb.ts) + '）</th><th>变化</th></tr></thead><tbody>' +
    dims.map(row).join('') +
    '<tr><td><b>总分</b></td><td><b>' + (ra.total == null ? '-' : ra.total) + '</b></td>' +
    '<td><b>' + (rb.total == null ? '-' : rb.total) + '</b></td>' +
    '<td style="color:' + totCol + ';font-weight:800">' + totTxt + '</td></tr></tbody></table>'
}

function buildBody(rows, latest) {
  if (!latest) return renderEmpty()
  const total = Number(latest.total_score || 0)
  const gkey = latest.grade || ''
  const gcls = gkey === 'fair' ? ' fair' : (gkey === 'weak' ? ' weak' : '')

  const scores = (rows || []).filter(r => r.total_score != null).map(r => Number(r.total_score))
  const recent = scores.slice(0, 3), older = scores.slice(3, 6)
  let trendVal, trendFoot, trendCls = ''
  if (recent.length && older.length) {
    const d = recent.reduce((a, b) => a + b, 0) / recent.length -
      older.reduce((a, b) => a + b, 0) / older.length
    trendVal = (d >= 0 ? '+' : '') + d.toFixed(1)
    trendFoot = d >= 0
      ? '近 3 次平均高于之前 ' + d.toFixed(1) + ' 分'
      : '近 3 次平均低于之前 ' + (-d).toFixed(1) + ' 分'
    if (d < 0) trendCls = ' style="color:var(--warn)"'
  } else if (recent.length) {
    trendVal = '积累中'
    trendFoot = '再完成 ' + Math.max(1, 4 - scores.length) + ' 次评价即可对比趋势'
    trendCls = ' style="font-size:19px"'
  } else {
    trendVal = '--'; trendFoot = '暂无历史'
  }
  const avg = scores.length
    ? (scores.reduce((a, b) => a + b, 0) / scores.length).toFixed(1) : '--'
  const kpis = '<div class="kpis eval-kpis">' +
    '<div class="kpi"><div class="v">' + (rows || []).length + '</div>' +
    '<div class="l">累计评价次数</div><div class="s">每次会话结束自动生成</div></div>' +
    '<div class="kpi"><div class="v">' + avg + '</div>' +
    '<div class="l">历史平均总分</div><div class="s">满分 100</div></div>' +
    '<div class="kpi"><div class="v">' + (scores.length ? Math.max(...scores).toFixed(1) : '--') + '</div>' +
    '<div class="l">历史最高分</div><div class="s">巅峰表现</div></div>' +
    '<div class="kpi"><div class="v"' + trendCls + '>' + trendVal + '</div>' +
    '<div class="l">近期趋势</div><div class="s">' + esc(trendFoot) + '</div></div></div>'

  const dimsHtml = (latest.dimensions || []).map(d => {
    const sc = Math.max(0, Math.min(100, Number(d.score) || 0))
    const cls = sc >= 75 ? '' : (sc >= 55 ? ' mid' : ' low')
    return '<div class="dim"><span class="dname">' + esc(d.label || d.key || '') + '</span>' +
      '<span class="dbar"><i class="' + cls.trim() + '" style="width:' + sc.toFixed(1) + '%"></i></span>' +
      '<span class="dval">' + sc.toFixed(1) + '</span>' +
      '<span class="ddetail">' + esc(d.detail || '') + '</span></div>'
  }).join('')

  const st = latest.stats || {}
  const isLlm = latest.engine === 'llm'
  const meta = '会话 ' + (latest.session_id || '--') + ' · 时长 ' +
    ((Number(st.duration || 0)) / 60).toFixed(0) + ' 分钟 · 均分 ' + Number(st.avg_score || 0).toFixed(1) +
    ' · 专注占比 ' + ((Number(st.focus_ratio || 0)) * 100).toFixed(0) + '%'
  const encourage = latest.encouragement
    ? '<p class="encourage">💪 ' + esc(latest.encouragement) + '</p>' : ''
  const weak = (latest.dimensions || []).reduce(
    (m, d) => (Number(d.score || 0) < (m[0] || Infinity) ? [Number(d.score || 0), d.label || ''] : m),
    [null, ''])
  let weakTip = ''
  if (weak[0] != null && weak[0] < 70) {
    weakTip = '<div class="tip">六维中最薄弱的是 <b>' + esc(weak[1]) + '</b>（' + weak[0].toFixed(0) +
      ' 分）——把它作为下一次学习的改进重点，比追求总分更有效。</div>'
  }

  const hero = '<div class="hero">' +
    '<div class="ring" style="--p:' + Math.max(0, Math.min(100, total)).toFixed(1) + '">' +
    '<div class="ring-in"><span>' + total.toFixed(1) + '</span><small>分</small></div></div>' +
    '<div class="hero-meta"><span class="grade' + gcls + '">' + esc(latest.grade_label || '--') + '</span>' +
    '<p class="headline">' + esc(latest.headline || '--') + '</p>' +
    '<p class="summary">' + esc(latest.summary || '') + '</p>' + encourage +
    '<p class="hint">' + esc(meta) + ' · 评价来源：' +
    (isLlm ? '大模型智能体（按需取数）' : '离线规则引擎') + '</p></div></div>'

  const detail = '<div class="detail-grid">' +
    '<section class="radar-box"><h3 class="sec-sm">六维能力雷达</h3>' + hexRadar(latest.dimensions) + '</section>' +
    '<div class="dims">' + dimsHtml + '</div></div>' +
    '<div class="notes">' +
    notes('亮点', 'ok', latest.highlights) +
    notes('待改进', 'warn', latest.issues) +
    notes('下一步动作', 'accent', latest.actions) +
    '</div>' + weakTip +
    '<p class="hint">维度分数由可复现的规则口径给出（阈值集中在 config.py），大模型负责把数据讲成可读的评价与行动建议；两者结合既可解释又有个性化。</p>' +
    '<div class="ask"><h3 class="sec-sm">追问 AI 教练</h3>' +
    '<p class="hint">对这份评价有疑问？直接追问，例如「为什么专注占比只有这么多？」或「下一次怎么提到 80 分？」</p>' +
    '<div class="ask-row"><input id="coachQ" maxlength="200" placeholder="输入你的问题…">' +
    '<button id="coachBtn">发送</button></div>' +
    '<div class="coach-a" id="coachA" style="display:none"></div></div>'

  // 历史走势 + 六维趋势
  let trendBlock = ''
  const tr = scoreTrend(rows)
  if (tr) trendBlock = "<h2 class='sec'>历史总分走势</h2><section class='card trend-card'>" + tr + '</section>'
  let dimTrendBlock = ''
  const chrono = (rows || []).slice().reverse().filter(r => Array.isArray(r.dimensions))
  if (chrono.length && (latest.dimensions || []).length) {
    const dimRows = (latest.dimensions || []).map(d => {
      const key = d.key
      const label = String(d.label || key || '')
      const vals = [], sids = []
      for (const r of chrono) {
        for (const x of (r.dimensions || [])) {
          if (x.key === key && x.score != null) { vals.push(Number(x.score)); sids.push(r.session_id || ''); break }
        }
      }
      if (vals.length < 2) return ''
      const delta = vals[vals.length - 1] - vals[0]
      const dcol = delta >= 0 ? 'var(--ok)' : 'var(--warn)'
      return '<div class="dtrend"><span class="dname">' + esc(label) + '</span>' + miniSpark(vals) +
        '<span class="dd"><b style="color:' + dcol + '">' + (delta >= 0 ? '+' : '') + delta.toFixed(1) +
        '</b> 首末变化</span></div>'
    }).filter(Boolean).join('')
    if (dimRows) {
      dimTrendBlock = "<h2 class='sec'>六维趋势（每维度随会话的变化）</h2>" +
        "<section class='card'><div class='dtrends'>" + dimRows + '</div>' +
        "<p class='legend' style='margin-top:8px'>折线为各维度分数随时间的走势；持续下滑的维度值得警惕，稳定的短板则会拖住总分。</p></section>"
    }
  }

  // 历史列表
  const trs = (rows || []).map(r => {
    const ts = new Date(Number(r.created_at || 0) * 1000)
    const tsTxt = isNaN(ts.getTime()) ? '-' :
      (ts.getMonth() + 1 + '').padStart(2, '0') + '-' + (ts.getDate() + '').padStart(2, '0') +
      ' ' + (ts.getHours() + '').padStart(2, '0') + ':' + (ts.getMinutes() + '').padStart(2, '0')
    const rs = r.stats || {}
    const dur = rs.duration
    const durTxt = dur ? (Number(dur) / 60).toFixed(0) + ' 分钟' : '-'
    const fr = rs.focus_ratio
    const frTxt = (typeof fr === 'number') ? (fr * 100).toFixed(0) + '%' : '-'
    const eng = r.engine === 'llm' ? '大模型' : '规则'
    return '<tr><td><a href="/report/' + esc(r.session_id || '') + '">' + esc(r.session_id || '') + '</a></td>' +
      '<td>' + tsTxt + '</td><td>' + (r.total_score != null ? fmt1(r.total_score) : '-') + '</td>' +
      '<td>' + esc(r.grade_label || '-') + '</td><td>' + durTxt + '</td><td>' + frTxt + '</td>' +
      '<td>' + eng + '</td><td class="hl">' + esc((r.headline || '').slice(0, 48)) + '</td></tr>'
  }).join('')
  const table = "<table class='hist'><thead><tr><th>会话</th><th>生成时间</th><th>总分</th>" +
    "<th>等级</th><th>时长</th><th>专注占比</th><th>来源</th><th>总评</th></tr></thead><tbody>" +
    (trs || "<tr><td colspan='8' class='empty'>暂无历史评价</td></tr>") + '</tbody></table>'

  const cmpRows = (rows || []).map(r => {
    const ts = new Date(Number(r.created_at || 0) * 1000)
    const tsTxt = isNaN(ts.getTime()) ? '-' :
      (ts.getMonth() + 1 + '').padStart(2, '0') + '-' + (ts.getDate() + '').padStart(2, '0') +
      ' ' + (ts.getHours() + '').padStart(2, '0') + ':' + (ts.getMinutes() + '').padStart(2, '0')
    return { sid: r.session_id || '', ts: tsTxt, total: r.total_score,
      dims: (r.dimensions || []).filter(x => x && typeof x === 'object')
        .map(x => ({ key: x.key, label: x.label, score: x.score })) }
  })
  let compareBlock = ''
  if (cmpRows.length >= 2) {
    cmpData = cmpRows
    compareBlock = "<h2 class='sec'>评价对比（任选两次会话）</h2>" +
      "<section class='card'>" +
      '<div class="cmp-row"><select id="cmpA"></select><span class="cmp-vs">vs</span>' +
      '<select id="cmpB"></select></div><div id="cmpOut"></div>' +
      "<p class='legend' style='margin-top:8px'>对比两次会话的六维分数与总分差异，定位「退步在哪个维度」；配合六维趋势看长期，配合对比看单次。</p>" +
      '</section>'
  }

  return kpis + hero + detail + trendBlock + dimTrendBlock + compareBlock +
    "<h2 class='sec'>评价历史</h2>" + table
}

function askCoach(sid) {
  const q = document.getElementById('coachQ').value.trim()
  if (!q) return
  const box = document.getElementById('coachA')
  const btn = document.getElementById('coachBtn')
  btn.disabled = true
  box.style.display = 'block'
  box.textContent = '思考中…（未配置大模型时走离线规则引擎，会快很多）'
  fetch('/api/evaluation/ask', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ question: q, session_id: sid }),
  }).then(r => r.json()).then(d => {
    box.textContent = d.answer || d.error || '（无返回）'
  }).catch(e => {
    box.textContent = '请求失败：' + e.message
  }).finally(() => { btn.disabled = false })
}

// 严格取数：非 2xx 或 ok:false 一律视为失败，不能退化成「暂无评价」
const getJson = async (url) => {
  const r = await fetch(url, { cache: 'no-store' })
  if (!r.ok) throw new Error('HTTP ' + r.status)
  const d = await r.json()
  if (d && d.ok === false) throw new Error(d.error || '返回异常')
  return d
}

async function loadEval() {
  const host = document.getElementById('evalBody')
  if (!host) return
  host.innerHTML = '<div class="empty-box"><p>加载中…</p></div>'
  let rows = [], latest = null
  try {
    const [d1, d2] = await Promise.all([
      getJson('/api/evaluation'),
      getJson('/api/evaluation/current'),
    ])
    rows = (d1 && d1.evaluations) || []
    latest = (d2 && d2.evaluation) || null
  } catch (e) {
    // 请求失败与「确实没有评价」必须区分：失败给出可点击重试
    host.innerHTML = '<div class="empty-box" id="evalErrBox" style="cursor:pointer">' +
      '<p>读取评价失败，点此重试</p>' +
      '<p class="hint">' + esc((e && e.message) || '网络异常') + '</p>' +
      '<p><button type="button" class="btn" id="evalRetry">重试</button></p></div>'
    const box = document.getElementById('evalErrBox')
    if (box) box.onclick = () => loadEval()
    return
  }
  host.innerHTML = buildBody(rows, latest)
  fillCmpSel()
  const btn = document.getElementById('coachBtn')
  const input = document.getElementById('coachQ')
  const sid = (latest && latest.session_id) || ''
  if (btn) btn.onclick = () => askCoach(sid)
  if (input) input.addEventListener('keydown', e => { if (e.key === 'Enter') askCoach(sid) })
}

onMounted(() => loadEval())
</script>
