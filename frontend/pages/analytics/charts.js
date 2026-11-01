// 学习画像页 SVG 图表：结构照搬 backend/api/reports.py _heatmap_svg 与
// backend/report/svg_charts.py state_donut/daily_bars/hourly_bars 的输出结构。
// 主题适配：结构色（网格/轴文字/强调色）改读 CSS 令牌（--cv-* 系列），
// 内联 SVG 直接引用 var() 即可跟随 html[data-theme] 切换，无需重绘；
// 语义状态色（分心状态五色、分数梯度色、热力青色梯度）保留硬编码——两主题均可读。

const BG_GRID = 'var(--cv-grid)'
const TEXT = 'var(--cv-text)'
const TEXT_STRONG = 'var(--text)'
const ACCENT = 'var(--cv-accent)'

const STATE_COLORS = {
  focused: '#22c55e',
  normal: '#38bdf8',
  distracted: '#f59e0b',
  fatigued: '#ef4444',
  away: '#64748b',
}
const STATE_LABELS = {
  focused: '专注', normal: '一般', distracted: '分心',
  fatigued: '疲劳', away: '离开',
}

const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g,
  (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]))

const pad2 = (n) => String(n).padStart(2, '0')

// Python %.0f / :.0d 风格整数化（数值显示用；.5 边界的舍入差属可接受瑕疵）
const f0 = (v) => Math.round(Number(v) || 0)

function scoreColor(v) {
  v = Math.max(0.0, Math.min(100.0, Number(v) || 0))
  if (v < 45) return v < 25 ? '#f97316' : '#f59e0b'
  if (v < 75) return '#eab308'
  return '#22c55e'
}

function fmtDur(sec) {
  sec = Math.round(Number(sec) || 0)
  if (sec < 60) return `${sec} 秒`
  const m = Math.floor(sec / 60)
  const s = sec % 60
  if (m < 60) return s ? `${m} 分 ${pad2(s)} 秒` : `${m} 分钟`
  const h = Math.floor(m / 60)
  return `${h} 小时 ${pad2(m % 60)} 分`
}

const toNum = (v) => (Number.isFinite(Number(v)) ? Number(v) : 0)

function dateOf(s) {
  const [y, m, d] = String(s ?? '').split('-').map(Number)
  return new Date(y, m - 1, d)
}
const isoOf = (dt) =>
  `${dt.getFullYear()}-${pad2(dt.getMonth() + 1)}-${pad2(dt.getDate())}`
const addDays = (dt, n) => new Date(dt.getFullYear(), dt.getMonth(), dt.getDate() + n)

// --- 近 N 天趋势（svg_charts.daily_bars）：柱=日均注意力，虚线=专注分钟 ----------
export function dailyBars(daily) {
  const W = 880, H = 260, L = 52, R = 60, T = 22
  const pw = W - L - R, ph = H - T - 42
  const items = Array.isArray(daily) ? daily : []
  const n = Math.max(1, items.length)
  const maxFocus = Math.max(30.0, ...items.map((d) => toNum(d.focus_minutes))) * 1.25
  const px = (i) => L + (pw * (i + 0.5)) / n
  const py = (v) => T + ph * (1.0 - Math.max(0.0, Math.min(100.0, toNum(v))) / 100.0)
  const pyf = (v) => T + ph * (1.0 - Math.max(0.0, Math.min(maxFocus, toNum(v))) / maxFocus)

  const parts = ['<svg viewBox="0 0 880 260" xmlns="http://www.w3.org/2000/svg" '
    + 'font-family="ui-sans-serif,system-ui,sans-serif">']
  for (const gv of [0, 25, 50, 75, 100]) {
    const y = py(gv)
    parts.push(`<line x1="${L}" y1="${y.toFixed(1)}" x2="${W - R}" y2="${y.toFixed(1)}" `
      + `stroke="${BG_GRID}" stroke-width="1"/>`)
    parts.push(`<text x="${L - 8}" y="${(y + 4).toFixed(1)}" fill="${TEXT}" font-size="11" `
      + `text-anchor="end">${gv}</text>`)
  }
  const bw = Math.max(6.0, (pw / n) * 0.42)
  const fpts = []
  items.forEach((d, i) => {
    const v = d.avg_score
    if (v != null) {
      const y = py(v)
      parts.push(`<rect x="${(px(i) - bw).toFixed(1)}" y="${y.toFixed(1)}" width="${bw.toFixed(1)}" `
        + `height="${(T + ph - y).toFixed(1)}" rx="3" fill="${scoreColor(v)}" opacity="0.9">`
        + `<title>${esc(d.date ?? '')} · 平均 ${toNum(v).toFixed(1)} 分 · `
        + `${esc(d.sessions ?? 0)} 个会话</title></rect>`)
    } else {
      parts.push(`<rect x="${(px(i) - bw).toFixed(1)}" y="${(T + ph - 4).toFixed(1)}" `
        + `width="${bw.toFixed(1)}" height="4" rx="2" fill="${BG_GRID}"/>`)
    }
    fpts.push([px(i) + bw * 0.6, pyf(d.focus_minutes)])
    parts.push(`<text x="${px(i).toFixed(1)}" y="${H - 16}" fill="${TEXT}" font-size="11" `
      + `text-anchor="middle">${esc(d.label ?? '')}</text>`)
  })
  const line = fpts.map(([x, y]) => `${x.toFixed(1)},${y.toFixed(1)}`).join(' ')
  parts.push(`<polyline points="${line}" fill="none" stroke="var(--accent-2)" `
    + 'stroke-width="2" stroke-dasharray="5 4"/>')
  fpts.forEach(([x, y], i) => {
    parts.push(`<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="3.2" fill="var(--accent-2)">`
      + `<title>专注 ${f0(items[i].focus_minutes)} 分钟</title></circle>`)
  })
  parts.push(`<text x="${W - R + 8}" y="${pyf(maxFocus).toFixed(1)}" fill="var(--accent-2)" `
    + 'font-size="11">0</text>')
  parts.push(`<text x="${W - R + 8}" y="${pyf(maxFocus / 2).toFixed(1)}" fill="var(--accent-2)" `
    + `font-size="11">${f0(maxFocus / 2)}分</text>`)
  parts.push(`<text x="${L}" y="${T - 8}" fill="${TEXT}" font-size="11.5">`
    + '柱=日均注意力（左轴 0-100） · 虚线=专注分钟（右轴）</text>')
  parts.push('</svg>')
  return parts.join('')
}

// --- 24 小时时段画像（svg_charts.hourly_bars） ---------------------------------
export function hourlyBars(hourly) {
  const W = 880, H = 250, L = 52, R = 16, T = 22
  const pw = W - L - R, ph = H - T - 42
  const items = Array.isArray(hourly) ? hourly : []
  const n = 24
  const px = (i) => L + (pw * (i + 0.5)) / n
  const py = (v) => T + ph * (1.0 - Math.max(0.0, Math.min(100.0, toNum(v))) / 100.0)

  let best = null
  let bestV = null
  for (const h of items) {
    const av = h.avg_score
    if (toNum(h.minutes) >= 10 && av != null
      && (bestV == null || toNum(av) > toNum(bestV))) {
      bestV = av
      best = h.hour
    }
  }

  const parts = ['<svg viewBox="0 0 880 250" xmlns="http://www.w3.org/2000/svg" '
    + 'font-family="ui-sans-serif,system-ui,sans-serif">']
  for (const gv of [0, 25, 50, 75, 100]) {
    const y = py(gv)
    parts.push(`<line x1="${L}" y1="${y.toFixed(1)}" x2="${W - R}" y2="${y.toFixed(1)}" `
      + `stroke="${BG_GRID}" stroke-width="1"/>`)
    parts.push(`<text x="${L - 8}" y="${(y + 4).toFixed(1)}" fill="${TEXT}" font-size="11" `
      + `text-anchor="end">${gv}</text>`)
  }
  const bw = (pw / n) * 0.62
  for (const h of items) {
    const i = h.hour
    const v = h.avg_score
    if (v != null) {
      const y = py(v)
      const stroke = h.hour === best ? ` stroke="${ACCENT}" stroke-width="2"` : ''
      parts.push(`<rect x="${(px(i) - bw / 2).toFixed(1)}" y="${y.toFixed(1)}" `
        + `width="${bw.toFixed(1)}" height="${(T + ph - y).toFixed(1)}" rx="3" `
        + `fill="${scoreColor(v)}" opacity="0.9"${stroke}>`
        + `<title>${pad2(h.hour)}:00 · 平均 ${toNum(v).toFixed(1)} 分 · `
        + `专注 ${f0(h.focus_minutes)} 分钟</title></rect>`)
    } else {
      parts.push(`<rect x="${(px(i) - bw / 2).toFixed(1)}" y="${(T + ph - 3).toFixed(1)}" `
        + `width="${bw.toFixed(1)}" height="3" rx="1.5" fill="${BG_GRID}"/>`)
    }
  }
  for (let i = 0; i < 24; i += 2) {
    parts.push(`<text x="${px(i).toFixed(1)}" y="${H - 14}" fill="${TEXT}" font-size="11" `
      + `text-anchor="middle">${i}</text>`)
  }
  if (best != null) {
    parts.push(`<text x="${W - R}" y="${T - 8}" fill="${ACCENT}" font-size="12" `
      + `text-anchor="end">最佳时段 ${pad2(best)}:00（平均 ${toNum(bestV).toFixed(1)} 分）已高亮</text>`)
  }
  parts.push(`<text x="${L}" y="${T - 8}" fill="${TEXT}" font-size="11.5">`
    + '纵轴=平均注意力，横轴=小时（0-23）</text>')
  parts.push('</svg>')
  return parts.join('')
}

// --- 状态分布环图（svg_charts.state_donut） -----------------------------------
export function stateDonut(stateTime) {
  const W = 880, H = 240
  const cx = 150, cy = 120, rOut = 92, rIn = 58
  const src = stateTime || {}
  const total = Object.values(src).reduce((a, x) => a + (toNum(x) || 0), 0) || 1.0
  const parts = ['<svg viewBox="0 0 880 240" xmlns="http://www.w3.org/2000/svg" '
    + 'font-family="ui-sans-serif,system-ui,sans-serif">']
  let angle = -90.0
  for (const st of ['focused', 'normal', 'distracted', 'fatigued', 'away']) {
    const secs = toNum(src[st])
    if (secs <= 0) continue
    const sweep = 360.0 * (secs / total)
    const a0 = (angle * Math.PI) / 180
    const a1 = ((angle + Math.min(359.99, sweep)) * Math.PI) / 180
    const large = sweep > 180 ? 1 : 0
    const x0o = cx + rOut * Math.cos(a0), y0o = cy + rOut * Math.sin(a0)
    const x1o = cx + rOut * Math.cos(a1), y1o = cy + rOut * Math.sin(a1)
    const x1i = cx + rIn * Math.cos(a1), y1i = cy + rIn * Math.sin(a1)
    const x0i = cx + rIn * Math.cos(a0), y0i = cy + rIn * Math.sin(a0)
    const d = `M ${x0o.toFixed(2)} ${y0o.toFixed(2)} A ${rOut} ${rOut} 0 ${large} 1 `
      + `${x1o.toFixed(2)} ${y1o.toFixed(2)} L ${x1i.toFixed(2)} ${y1i.toFixed(2)} `
      + `A ${rIn} ${rIn} 0 ${large} 0 ${x0i.toFixed(2)} ${y0i.toFixed(2)} Z`
    parts.push(`<path d="${d}" fill="${STATE_COLORS[st]}" opacity="0.9">`
      + `<title>${STATE_LABELS[st]} ${fmtDur(secs)} `
      + `(${((secs / total) * 100).toFixed(1)}%)</title></path>`)
    angle += sweep
  }
  parts.push(`<text x="${cx}" y="${cy - 4}" fill="${TEXT_STRONG}" font-size="22" `
    + `font-weight="700" text-anchor="middle">${fmtDur(total)}</text>`)
  parts.push(`<text x="${cx}" y="${cy + 20}" fill="${TEXT}" font-size="12" `
    + 'text-anchor="middle">总时长</text>')
  let ly = 42
  for (const st of ['focused', 'normal', 'distracted', 'fatigued', 'away']) {
    const secs = toNum(src[st])
    const pct = (secs / total) * 100
    parts.push(`<rect x="330" y="${ly - 10}" width="14" height="14" rx="3" `
      + `fill="${STATE_COLORS[st]}"/>`)
    parts.push(`<text x="356" y="${ly + 1}" fill="${TEXT_STRONG}" font-size="13">`
      + `${STATE_LABELS[st]}</text>`)
    parts.push(`<text x="430" y="${ly + 1}" fill="${TEXT}" font-size="13">`
      + `${fmtDur(secs)}</text>`)
    parts.push(`<text x="600" y="${ly + 1}" fill="${TEXT}" font-size="13">`
      + `${pct.toFixed(1)}%</text>`)
    ly += 34
  }
  parts.push('</svg>')
  return parts.join('')
}

// --- 专注日历热力图（reports.py _heatmap_svg，cell=17 gap=4） ------------------
export function heatmapSvg(daily) {
  const cell = 17, gap = 4
  const items = Array.isArray(daily) ? daily : []
  const dmap = new Map(items.filter((d) => d.date).map((d) => [String(d.date), d]))
  if (!items.length || !dmap.size) return '<p class="hint">暂无数据</p>'
  const first = dateOf(items[0].date)
  const offset = (first.getDay() + 6) % 7 // 周一为 0（Python date.weekday()）
  const start = addDays(first, -offset) // 让第一列从周一开始（周=一~日）
  const last = dateOf(items[items.length - 1].date)
  const nWeeks = Math.floor((last - start) / 86400000 / 7) + 1
  const padL = 30
  // viewBox 最小宽度：短数据窗口（如演示 1 周）时避免 width:100% 把 17px 单元格拉伸十几倍
  const MIN_W = 320
  const W = Math.max(padL + nWeeks * (cell + gap) + 8, MIN_W)
  const H = cell + 4 + 7 * (cell + gap) + 26

  const color = (v) => {
    if (v <= 0) return 'var(--line-soft)'
    if (v < 15) return 'rgba(34,211,238,.25)'
    if (v < 40) return 'rgba(34,211,238,.45)'
    if (v < 80) return 'rgba(34,211,238,.7)'
    return 'var(--accent)'
  }

  const cells = []
  for (let w = 0; w < nWeeks; w++) {
    for (let r = 0; r < 7; r++) {
      const day = addDays(start, w * 7 + r)
      if (day > last) continue
      const d = dmap.get(isoOf(day)) || {}
      const fm = toNum(d.focus_minutes)
      const sc = d.avg_score
      const tip = `${isoOf(day)} · 专注 ${f0(fm)} 分钟` + (sc != null ? ` · 均分 ${String(sc)}` : '')
      cells.push(`<rect x="${padL + w * (cell + gap)}" y="${4 + r * (cell + gap)}" `
        + `width="${cell}" height="${cell}" rx="4" fill="${color(fm)}">`
        + `<title>${esc(tip)}</title></rect>`)
    }
  }
  const wlabels = ['一', '二', '三', '四', '五', '六', '日'].map((t, r) =>
    `<text x="2" y="${4 + r * (cell + gap) + 12}" font-size="9.5" fill="var(--dim)">${t}</text>`).join('')
  const seen = new Set()
  let months = ''
  for (let w = 0; w < nWeeks; w++) {
    const m = addDays(start, w * 7).getMonth() + 1
    if (!seen.has(m)) {
      seen.add(m)
      months += `<text x="${padL + w * (cell + gap)}" y="${H - 6}" `
        + `font-size="9.5" fill="var(--dim)">${m}月</text>`
    }
  }
  const legendColors = ['var(--line-soft)', 'rgba(34,211,238,.25)',
    'rgba(34,211,238,.45)', 'rgba(34,211,238,.7)', 'var(--accent)']
  const legend = '<g>' + legendColors
    .map((c, i) => `<rect x="${W - 150 + i * 22}" y="${H - 16}" width="13" height="13" `
      + `rx="3" fill="${c}"/>`).join('')
    + `<text x="${W - 160}" y="${H - 5}" font-size="9.5" fill="var(--dim)">专注</text></g>`
  return `<svg viewBox="0 0 ${W} ${H}" style="width:100%;max-width:680px;height:auto;min-width:520px">`
    + wlabels + months + cells.join('') + legend + '</svg>'
}
