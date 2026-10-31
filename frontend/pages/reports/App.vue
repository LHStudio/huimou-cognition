<script setup>
// 报告列表宿主：静态 index.html 已承载骨架与筛选栏，这里只负责取数与渲染逻辑。
// 渲染规则与旧服务端 helper（backend/api/reports.py `_reports_list_html` / 列表脚本）等价。
import { onMounted } from 'vue'

function esc(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;')
}

function fmtStart(ts) {
  const t = ts ? new Date(Number(ts) * 1000) : null
  if (!t || isNaN(t.getTime())) return '--'
  const p = (n) => String(n).padStart(2, '0')
  return `${t.getFullYear()}-${p(t.getMonth() + 1)}-${p(t.getDate())} ${p(t.getHours())}:${p(t.getMinutes())}`
}

function fmtDur(sec) {
  const d = Math.max(0, Number(sec || 0))
  return `${Math.floor(d / 60)}分${String(Math.floor(d % 60)).padStart(2, '0')}秒`
}

async function deleteSession(sid) {
  return fetch('/api/session/' + encodeURIComponent(sid), { method: 'DELETE' })
}

onMounted(async () => {
  let data
  try {
    // limit 从 URL 透传（「加载更早的会话」链接以 /reports?limit=N 方式翻页）
    const lim = parseInt(new URLSearchParams(window.location.search).get('limit') || '60', 10)
    const limQ = Number.isFinite(lim) && lim ? Math.min(300, Math.max(20, lim)) : 60
    const resp = await fetch('/api/reports/list?limit=' + limQ)
    data = await resp.json()
  } catch (e) {
    document.getElementById('hint').textContent = '加载失败：' + (e && e.message)
    return
  }
  const sessions = data.sessions || []
  const limit = data.limit || 60

  // ---- 统计条（与旧 helper 的 4 张 KPI 相同口径）----
  let totalDur = 0.0
  const scored = []
  for (const s of sessions) {
    totalDur += Number(s.duration || 0.0)
    if (s.avg_score != null) scored.push([Number(s.avg_score), String(s.id)])
  }
  const best = scored.slice().sort((a, b) => b[0] - a[0])[0]
  const bestHtml = best
    ? `<a href="/report/${esc(best[1])}">${esc(best[1])}（${best[0].toFixed(1)} 分）</a>` : '--'
  const hh = Math.floor(totalDur / 3600)
  const mm = Math.floor((totalDur % 3600) / 60)
  document.getElementById('kpis').innerHTML = [
    `<div class="kpi"><div class="value accent">${sessions.length}</div><div class="label">会话总数</div><div class="foot">本次加载 ${limit} 条上限</div></div>`,
    `<div class="kpi"><div class="value accent">${hh}h${String(mm).padStart(2, '0')}m</div><div class="label">累计学习时长</div><div class="foot">列表内合计</div></div>`,
    `<div class="kpi"><div class="value">${scored.length}</div><div class="label">有效评分会话</div><div class="foot">已生成学习报告</div></div>`,
    `<div class="kpi"><div class="value" style="font-size:17px">${bestHtml}</div><div class="label">最佳会话</div><div class="foot">按平均注意力</div></div>`,
  ].join('')

  // ---- 列表行 ----
  const rowsHtml = sessions.map((s) => {
    const sid = String(s.id)
    const sm = s.summary || {}
    const fr = sm.focus_ratio
    const frTxt = (typeof fr === 'number' && isFinite(fr)) ? `${(fr * 100).toFixed(0)}%` : '-'
    const riskN = Number(sm.risk_events || 0)
    const mode = s.mode === 'demo' ? '演示' : '摄像头'
    const avgTxt = s.avg_score == null ? '-' : Number(s.avg_score).toFixed(1)
    return `<tr data-sid="${esc(sid)}" data-mode="${esc(s.mode || '')}" data-score="${esc(avgTxt)}">`
      + `<td class="ck"><input type="checkbox" class="pick" data-sid="${esc(sid)}"></td>`
      + `<td><a href="/report/${esc(sid)}">${esc(sid)}</a></td>`
      + `<td>${esc(fmtStart(s.started_at))}</td>`
      + `<td class="num">${esc(fmtDur(s.duration))}</td>`
      + `<td class="num">${esc(avgTxt)}</td>`
      + `<td class="num">${esc(frTxt)}</td>`
      + `<td class="num">${riskN || '-'}</td>`
      + `<td>${mode}</td>`
      + `<td class="ops">`
      + `<a class="btn sm" href="/api/session/${esc(sid)}/export.csv" title="导出该会话逐秒指标（Excel 兼容）">CSV</a> `
      + `<button class="del" data-sid="${esc(sid)}" title="删除该会话及其全部数据">删除</button></td></tr>`
  }).join('') || '<tr><td colspan="9" class="empty">暂无历史会话</td></tr>'
  document.getElementById('rows').innerHTML = rowsHtml

  const n = sessions.length
  document.getElementById('hint').innerHTML =
    `共 ${n} 个会话（按 ${limit} 条上限加载）。删除操作不可恢复，批量删除前建议先「导出列表 CSV」备份。`
    + ((n >= limit && limit < 300)
      ? `<a class="btn sm" href="/reports?limit=${Math.min(300, limit + 120)}" style="margin-left:10px">加载更早的会话（已到 ${limit} 条上限）</a>`
      : '')

  // ---- 搜索 / 过滤 / 排序（与旧脚本等价）----
  const tbody = document.getElementById('rows')
  const q = document.getElementById('q')
  const modeSel = document.getElementById('modeSel')
  const sortSel = document.getElementById('sortSel')
  function applyFilters() {
    const kw = q.value.trim().toLowerCase()
    const mode = modeSel.value
    const sort = sortSel.value
    const trs = [...tbody.querySelectorAll('tr[data-sid]')]
    trs.forEach((tr) => {
      const okKw = !kw || (tr.dataset.sid || '').toLowerCase().includes(kw)
      const okMode = !mode || tr.dataset.mode === mode
      tr.style.display = (okKw && okMode) ? '' : 'none'
    })
    if (sort === 'score' || sort === 'dur') {
      trs.sort((a, b) => {
        if (sort === 'score') return (parseFloat(b.dataset.score) || 0) - (parseFloat(a.dataset.score) || 0)
        const toS = (t) => {
          const mTxt = /([0-9]+)分([0-9]+)秒/.exec(t.children[3].textContent)
          return mTxt ? (+mTxt[1]) * 60 + (+mTxt[2]) : 0
        }
        return toS(b) - toS(a)
      })
      trs.forEach((tr) => tbody.appendChild(tr))
    }
  }
  q.addEventListener('input', applyFilters)
  modeSel.addEventListener('change', applyFilters)
  sortSel.addEventListener('change', applyFilters)

  // ---- 多选批量删除 / 单条删除 ----
  const bulkBtn = document.getElementById('bulkDel')
  const picked = () => [...tbody.querySelectorAll('input.pick:checked')]
  function syncBulk() {
    const k = picked().length
    bulkBtn.disabled = !k
    bulkBtn.textContent = '删除选中（' + k + '）'
  }
  tbody.addEventListener('change', (e) => {
    if (!e.target.classList.contains('pick')) return
    e.target.closest('tr').classList.toggle('sel', e.target.checked)
    syncBulk()
  })
  document.getElementById('pickAll').addEventListener('change', (e) => {
    const on = e.target.checked
    tbody.querySelectorAll('tr[data-sid]').forEach((tr) => {
      if (tr.style.display === 'none') return // 只选当前可见行
      tr.querySelector('input.pick').checked = on
      tr.classList.toggle('sel', on)
    })
    syncBulk()
  })
  bulkBtn.addEventListener('click', async () => {
    const ids = picked().map((i) => i.dataset.sid)
    if (!ids.length) return
    if (!confirm('确定删除选中的 ' + ids.length + ' 个会话？此操作不可恢复，建议先导出备份。')) return
    bulkBtn.disabled = true
    let ok = 0, fail = 0
    for (const sid of ids) {
      try {
        const res = await deleteSession(sid)
        if (res.ok) {
          ok++
          const tr = tbody.querySelector('tr[data-sid="' + sid.replace(/"/g, '\\"') + '"]')
          if (tr) tr.remove()
        } else fail++
      } catch (e) { fail++ }
    }
    alert('批量删除完成：成功 ' + ok + ' 个' + (fail ? '，失败 ' + fail + ' 个' : ''))
    syncBulk()
  })
  tbody.addEventListener('click', async (ev) => {
    const btn = ev.target.closest('button.del')
    if (!btn) return
    const sid = btn.dataset.sid || ''
    if (!confirm('确定删除会话 ' + sid + ' 的全部数据？此操作不可恢复。')) return
    btn.disabled = true
    try {
      const res = await deleteSession(sid)
      if (res.ok) {
        const tr = btn.closest('tr')
        if (tr) tr.remove()
      } else {
        const d = await res.json().catch(() => ({}))
        alert('删除失败：' + (d.detail || res.status))
        btn.disabled = false
      }
    } catch (e) {
      alert('删除失败：' + e.message)
      btn.disabled = false
    }
  })
})
</script>

<template>
  <div style="display:contents"></div>
</template>
