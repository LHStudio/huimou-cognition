<script setup>
// /analytics 学习画像：静态壳数据装配层。
// 照搬原 backend/api/reports.py `_analytics_html` 的渲染结构（id 容器在 index.html）。
// 四张 SVG 由 charts.js 纯客户端移植，取数来自 /api/analytics/overview + /api/achievements。
import { onMounted } from 'vue'
import { dailyBars, heatmapSvg, hourlyBars, stateDonut } from './charts.js'

const pad2 = (n) => String(n).padStart(2, '0')
const f0 = (v) => Math.round(Number(v) || 0)
const toNum = (v) => (Number.isFinite(Number(v)) ? Number(v) : 0)

// Python f"{v:g}" 语义（6 位有效数字去尾零）
const fmtG = (v) => {
  const n = Number(v)
  if (!Number.isFinite(n)) return String(v ?? '')
  return Number.isInteger(n) ? String(n) : String(parseFloat(n.toPrecision(6)))
}

const fmtMin = (v) => {
  const x = Number(v) || 0
  if (x < 60) return `${x.toFixed(0)} 分钟`
  return `${(x / 60.0).toFixed(1)} 小时`
}

const q = (id) => document.getElementById(id)

const tipHtml = (data, days = 7) => {
  const totals = data.totals || {}
  const daily = data.daily || []
  if (!totals.sessions) {
    return '还没有已完成的会话。回到仪表盘点击「开始会话」，积累几段学习记录后，'
      + '这里会显示你的专注趋势与黄金时段。'
  }
  const tips = []
  const bestHour = totals.best_hour != null ? Number(totals.best_hour) : null
  if (bestHour != null) {
    tips.push(`你的最佳学习时段约在 <b>${pad2(bestHour)}:00 - ${pad2(bestHour + 1)}:00</b>，`
      + '可以把最难的任务安排在这个区间。')
  }
  const activeDays = daily.filter((d) => d.sessions).length
  tips.push(`最近 ${days} 天有 <b>${activeDays} 天</b>进行过专注学习。`)
  const fm = Number(totals.focus_minutes) || 0.0
  if (fm >= 600) {
    tips.push(`累计专注 ${(fm / 60.0).toFixed(1)} 小时，保持节奏！`)
  } else {
    tips.push(`累计专注 ${fm.toFixed(0)} 分钟，坚持每日积累效果更佳。`)
  }
  return tips.join(' ')
}

const grpTxt = (g, name) => {
  if (g.minutes <= 0) {
    return `<div class="wcol"><b>${name}</b><span class="wv">暂无数据</span>`
      + '<span class="wl">在学 0 分钟</span></div>'
  }
  const avg = g.minutes > 0 ? g.score_sum / g.minutes : null
  const avgTxt = avg != null ? avg.toFixed(1) : '--'
  return `<div class="wcol"><b>${name}</b>`
    + `<span class="wv">${fmtMin(g.focus)}</span>`
    + `<span class="wl">专注时长 · ${g.minutes.toFixed(0)} 分钟在学</span>`
    + `<span class="wl">平均注意力 ${avgTxt} 分</span></div>`
}

const badgesHtml = (ach) => {
  if (!ach || !ach.badges || !ach.badges.length) return ''
  const cards = ach.badges.map((b) => {
    const pct = f0(Number(b.progress) * 100)
    const cls = b.earned ? 'badge-card earned' : 'badge-card'
    return `<div class="${cls}"><div class="bn">${b.earned ? '★ ' : ''}${b.name}</div>`
      + `<div class="bd">${b.desc}</div>`
      + `<div class="bproc"><i style="width:${pct}%"></i></div>`
      + `<div class="bs">${fmtG(b.value)} / ${fmtG(b.target)} ${b.unit}</div></div>`
  })
  const week = ach.week || {}
  return '<section class="card"><h2>成就徽章 · 已解锁 '
    + `${ach.earned} / ${ach.total} · 连续学习 ${ach.streak_days} 天 · `
    + `本周专注 ${f0(Number(week.focus_minutes) || 0)} / ${f0(Number(week.goal_minutes) || 0)} 分钟`
    + `</h2><div class="badges">${cards.join('')}</div></section>`
}

const kpisHtml = (dv, days = 7) => {
  const { today, totals, bestHour, bestTxt, distractPct, longestDayTxt } = dv
  const avg = totals.avg_score != null ? String(totals.avg_score) : '--' // 端 str() 原样输出
  const foot4 = bestHour != null
    ? `平均 ${Number(totals.best_hour_score).toFixed(1)} 分`
    : '继续积累会话'
  const pct = distractPct != null ? `${distractPct.toFixed(0)}%` : '--'
  const v6 = longestDayTxt !== '--' ? longestDayTxt.split(' · ')[0] : '--'
  const foot6 = longestDayTxt !== '--' ? longestDayTxt : '暂无记录'
  return [
    `<div class="kpi"><div class="value accent">${fmtMin(today.focus_minutes)}</div>`
      + `<div class="label">今日专注时长</div><div class="foot">${today.sessions ?? 0} 个会话</div></div>`,
    `<div class="kpi"><div class="value accent">${fmtMin(totals.focus_minutes)}</div>`
      + `<div class="label">累计专注时长</div><div class="foot">共 ${totals.sessions ?? 0} 个会话</div></div>`,
    `<div class="kpi"><div class="value">${avg}</div>`
      + '<div class="label">历史平均注意力</div><div class="foot">满分 100 · 全量统计</div></div>',
    `<div class="kpi"><div class="value" style="font-size:19px">${bestTxt}</div>`
      + `<div class="label">最佳学习时段</div><div class="foot">${foot4}</div></div>`,
    `<div class="kpi"><div class="value">${pct}</div>`
      + '<div class="label">分心时间占比</div><div class="foot">近 ' + days + ' 天 · 越低越好</div></div>',
    `<div class="kpi"><div class="value" style="font-size:19px">${v6}</div>`
      + `<div class="label">最长单日专注</div><div class="foot">${foot6}</div></div>`,
  ].join('')
}

const derive = (data, ach) => {
  const today = data.today || {}
  const totals = data.totals || {}
  const daily = data.daily || []
  const hourly = data.hourly || []

  const bestHour = totals.best_hour != null ? Number(totals.best_hour) : null
  const bestTxt = bestHour != null
    ? `${pad2(bestHour)}:00 - ${pad2(bestHour + 1)}:00`
    : '数据不足'

  // 近 N 天状态分布（秒）→ 环图
  const state7 = { focused: 0.0, normal: 0.0, distracted: 0.0, fatigued: 0.0, away: 0.0 }
  for (const d of daily) {
    for (const [k, v] of Object.entries(d.state || {})) {
      const n = Number(v)
      if (Number.isFinite(n)) state7[k] = (state7[k] || 0.0) + n
    }
  }
  const totalStateS = Object.values(state7).reduce((a, x) => a + x, 0.0)
  const distractPct = totalStateS > 0 ? (state7.distracted / totalStateS) * 100.0 : null

  // 工作日 vs 周末（按日期求星期，分钟加权平均分）
  const wd = { minutes: 0.0, focus: 0.0, score_sum: 0.0, days: 0 }
  const we = { minutes: 0.0, focus: 0.0, score_sum: 0.0, days: 0 }
  for (const d of daily) {
    const parts = String(d.date ?? '').split('-')
    if (parts.length === 3 && parts.every((p) => p !== '')) {
      const dt = new Date(Number(parts[0]), Number(parts[1]) - 1, Number(parts[2]))
      if (!Number.isNaN(dt.getTime())) {
        const wday = (dt.getDay() + 6) % 7 // 0=周一 … 6=周日（Python date.weekday()）
        const grp = wday >= 5 ? we : wd
        const mins = toNum(d.minutes)
        grp.minutes += mins
        grp.focus += toNum(d.focus_minutes)
        if (d.avg_score != null && mins >= 1.0) {
          grp.score_sum += Number(d.avg_score) * mins
          grp.days += 1
        }
      }
    }
  }

  let maxFocusDay = null
  for (const d of daily) {
    if (!maxFocusDay || toNum(d.focus_minutes) > toNum(maxFocusDay.focus_minutes)) maxFocusDay = d
  }
  let longestDayTxt = '--'
  if (maxFocusDay && toNum(maxFocusDay.focus_minutes) > 0) {
    longestDayTxt = `${maxFocusDay.label || ''} · ${fmtMin(maxFocusDay.focus_minutes)}`
  }

  return { today, totals, daily, hourly, bestHour, bestTxt, state7,
    totalStateS, distractPct, wd, we, longestDayTxt }
}

let seq = 0

const render = (data, ach, days) => {
  const dv = derive(data, ach)
  // 页头参数与 chips 状态
  q('metaDays').textContent = String(days)
  q('donutDays').textContent = String(days)
  document.querySelectorAll('.actions [data-days]').forEach((a) => {
    a.classList.toggle('on', Number(a.getAttribute('data-days')) === days)
  })
  // KPI 与徽章
  q('kpisHost').innerHTML = kpisHtml(dv, days)
  const trendTitle = q('trendTitle')
  if (trendTitle) trendTitle.textContent = '近 ' + days + ' 天学习趋势（柱=平均注意力，线=专注分钟）'
  q('badgesHost').innerHTML = badgesHtml(ach)
  // 四张图
  q('heatHost').innerHTML = heatmapSvg(dv.daily)
  q('dailyHost').innerHTML = dailyBars(dv.daily)
  q('hourlyHost').innerHTML = hourlyBars(dv.hourly)
  q('donutHost').innerHTML = stateDonut(dv.state7)
  const pct = dv.distractPct != null ? `${dv.distractPct.toFixed(0)}%` : '--'
  q('donutHint').innerHTML = '环图为各状态的时间占比。分心占比 ' + pct
    + ' —— 低于 20% 说明整体投入良好；若偏高，可结合 24 小时画像定位分心多发的时段，'
    + '并在该时段前主动开启番茄钟。'
  // 工作日 vs 周末
  const wdAvg = dv.wd.minutes > 0 ? dv.wd.score_sum / dv.wd.minutes : null
  const weAvg = dv.we.minutes > 0 ? dv.we.score_sum / dv.we.minutes : null
  let wdHint = '积累更多会话后，这里会对比工作日与周末的学习表现差异。'
  if (wdAvg != null && weAvg != null) {
    const up = wdAvg >= weAvg
    wdHint = `你在工作日的平均注意力比周末${up ? '高' : '低'}`
      + `（${wdAvg.toFixed(1)} vs ${weAvg.toFixed(1)}）——${up
        ? '课程时段更聚焦，周末可安排轻松的复习节奏保持手感。'
        : '周末干扰更多，试试把周末学习也放进固定时段。'}`
  }
  q('weekdayHost').innerHTML = `<div class="wrow">${grpTxt(dv.wd, '工作日（周一至周五）')}`
    + `${grpTxt(dv.we, '周末（周六/周日）')}</div>`
    + `<p class="hint" style="margin-top:8px">${wdHint}</p>`
  // 每周专注目标
  const week = ach ? (ach.week || {}) : {}
  const goalMin = week.goal_minutes ? Number(week.goal_minutes) : 600.0
  const weekFocus = Number(week.focus_minutes) || 0.0
  q('goalInput').value = String(f0(goalMin))
  q('goalBar').style.width =
    `${Math.min(100.0, weekFocus / Math.max(1.0, goalMin) * 100.0).toFixed(1)}%`
  q('goalHint').textContent = `本周已专注 ${weekFocus.toFixed(0)} 分钟 · `
    + '目标即时生效于成就徽章「周目标达成」、学习小组周目标卡与每日日报。达成后别忘了奖励自己。'
  // 解读与建议
  q('tipHost').innerHTML = tipHtml(data, days)
}

onMounted(() => {
  // 目标保存（语义同原页内 saveGoal 内联脚本）
  const msg = q('goalMsg')
  q('goalSave').addEventListener('click', async () => {
    const v = parseInt(q('goalInput').value || '0', 10)
    if (!(v >= 60)) {
      msg.textContent = '目标至少 60 分钟'
      msg.style.color = 'var(--warn)'
      return
    }
    try {
      const r = await fetch('/api/settings', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ weekly_goal_minutes: v }),
      })
      if (!r.ok) throw new Error('HTTP ' + r.status)
      msg.textContent = '已保存 ✓（成就与小组卡即时生效）'
      msg.style.color = 'var(--ok)'
    } catch (e) {
      msg.textContent = '保存失败：' + (e && e.message)
      msg.style.color = 'var(--alert)'
    }
  })

  // ?days=7/14/30 切换：chips 静态存在且可点击 —— URLSearchParams 更新后重 fetch 重渲染
  document.querySelectorAll('.actions [data-days]').forEach((a) => {
    a.addEventListener('click', (e) => {
      e.preventDefault()
      const d = Number(a.getAttribute('data-days'))
      const u = new URLSearchParams(location.search)
      u.set('days', String(d))
      history.replaceState(null, '', `${location.pathname}?${u.toString()}`)
      load(d)
    })
  })

  // 严格取数：非 2xx 视为失败，避免把服务端错误渲染成「没有数据」
  const getJson = async (url) => {
    const r = await fetch(url, { cache: 'no-store' })
    if (!r.ok) throw new Error('HTTP ' + r.status)
    return r.json()
  }

  const setLoadErr = (show, msg, retry) => {
    const el = document.getElementById('loadErr')
    if (!el) return
    el.style.display = show ? 'block' : 'none'
    if (!show) return
    const m = document.getElementById('loadErrMsg')
    if (m) m.textContent = '加载失败：' + (msg || '网络异常')
    const b = document.getElementById('loadRetry')
    if (b) b.onclick = () => { setLoadErr(false); retry() }
  }

  async function load(days) {
    const my = ++seq
    const [ovRes, achRes] = await Promise.allSettled([
      getJson(`/api/analytics/overview?days=${days}`),
      getJson('/api/achievements'),
    ])
    if (my !== seq) return // 已被更晚的切换取代，丢弃过期结果
    if (ovRes.status !== 'fulfilled' || !ovRes.value) {
      const why = ovRes.status === 'rejected' ? (ovRes.reason && ovRes.reason.message) : '空响应'
      setLoadErr(true, why, () => load(days))
      return
    }
    setLoadErr(false)
    const data = ovRes.value
    const ach = achRes.status === 'fulfilled' ? achRes.value : null
    render(data, ach, days)
  }

  // 服务端旧口径：days = max(7, min(30, int(days or 7)))
  const raw = parseInt(new URLSearchParams(location.search).get('days') || '7', 10)
  const days = Number.isFinite(raw) ? Math.max(7, Math.min(30, raw)) : 7
  load(days)
})
</script>

<template>
  <div style="display:contents"></div>
</template>
