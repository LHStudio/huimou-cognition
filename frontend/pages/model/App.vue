<script setup>
// /model 模型卡片：静态壳数据装配层。
// 照搬原 backend/api/reports.py `_model_card_html` 的渲染结构（id 容器在 index.html）。
// 取数来自 /api/model/card（后端 FileResponse 版语义不变）。
import { onMounted } from 'vue'

const pad2 = (n) => String(n).padStart(2, '0')
const toNum = (v) => Number(v) || 0
const isNum = (v) => (typeof v === 'number' || typeof v === 'string') && Number.isFinite(Number(v))

const signed2 = (v) => {
  const w = Number(v) || 0.0
  return (w < 0 ? '-' : '+') + Math.abs(w).toFixed(2)
}
const fmtG = (v) => {
  const n = Number(v)
  if (!Number.isFinite(n)) return String(v ?? '')
  return Number.isInteger(n) ? String(n) : String(parseFloat(n.toPrecision(6)))
}
const pct1 = (v) => `${(Number(v) * 100).toFixed(1)}%`
const pct0 = (v) => `${Math.round(Number(v) * 100)}%`
const _m = (d, k) => {
  const v = d ? d[k] : null
  if (!isNum(v)) return '--'
  const n = Number(v)
  return ['mcc', 'pr_auc'].includes(k) ? n.toFixed(3) : pct1(n)
}
// Python `float(x or dflt)` 语义：None/0/'' 均回退默认
const numOr = (v, dflt) => {
  if (v === null || v === undefined || v === '') return dflt
  const n = Number(v)
  return Number.isFinite(n) && n !== 0 ? n : dflt
}

const q = (id) => document.getElementById(id)

const fmtTsLocal = (sec) => {
  const d = new Date(Number(sec) * 1000)
  if (Number.isNaN(d.getTime())) return '--'
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} `
    + `${pad2(d.getHours())}:${pad2(d.getMinutes())}`
}

const btHtml = (bt) => {
  if (bt.predictions || bt.events) {
    return `近 ${bt.days ?? 7} 天覆盖 <b>${bt.sessions ?? 0}</b> 次会话：触发预警 `
      + `<b>${bt.predictions ?? 0}</b> 次，匹配分心事件 <b>${bt.hits ?? 0}/${bt.events ?? 0}</b>；`
      + `未来 ${Math.trunc(numOr(bt.horizon_s, 15))} 秒事件召回率 <b>${pct0(bt.recall)}</b>，`
      + `告警精确率 <b>${pct0(bt.precision)}</b>，F1 <b>${pct0(bt.f1)}</b>；`
      + `未匹配告警 ${(bt.predictions ?? 0) - (bt.hits ?? 0)} 次。`
  }
  return `近 ${bt.days ?? 7} 天没有触发过达到阈值（风险 ≥ `
    + `${pct0(numOr(bt.threshold, 0.65))}）的高风险预警，或事件样本量不足；`
    + '继续积累会话后这里会显示事件级回测结果。'
}

const cmpHtml = (data, tName, tArch) => {
  const comp = data.comparison || {}
  if (!(comp.logistic && comp.temporal)) {
    return '<p class="hint">样本量不足，尚未进行双模型对比；继续积累会话后这里会显示'
      + '时序模型与逻辑回归在同一时间切分上的回测结果。</p>'
  }
  const lrow = comp.logistic
  const trow = comp.temporal
  const erow = comp.ensemble || {}
  const thr = Number(comp.threshold ?? 0.65).toFixed(2)
  const tThr = Number(comp.temporal_threshold ?? 0.65).toFixed(2)
  const mkRow = (label, key) => `<tr><td>${label}</td><td>${_m(lrow, key)}</td><td>${_m(trow, key)}</td><td>${_m(erow, key)}</td></tr>`
  const rows = [
    mkRow('准确率 Accuracy', 'accuracy'),
    mkRow('命中率 Precision', 'precision'),
    mkRow('召回率 Recall', 'recall'),
    mkRow('F1', 'f1'),
    mkRow('MCC', 'mcc'),
    mkRow('PR-AUC', 'pr_auc'),
    mkRow('虚警率 False-Alarm', 'false_alarm_rate'),
    `<tr><td>多数类基线 Accuracy</td><td>${_m(lrow.majority_baseline, 'accuracy')}</td><td>${_m(trow.majority_baseline, 'accuracy')}</td><td>${_m(erow.majority_baseline, 'accuracy')}</td></tr>`,

    `<tr><td>判定阈值</td><td>${thr}</td><td>${tThr}（验证集按虚警率标定）</td><td>${thr}（同基线口径）</td></tr>`,
  ]
  const tp = data.temporal || {}
  const reliabilityNote = comp.evaluation_reliable
    ? ''
    : '<p class="hint" style="color:var(--warn)">⚠ 当前回测少数类样本不足（需测试集正、负类各至少 8 条），以下指标波动较大，仅供参考；建议积累并使用人工标注数据验证。</p>'
  const metricWarnings = ['logistic', 'temporal', 'ensemble']
    .flatMap((name) => (comp[name]?.perfect_score_warning || []).map((w) => `${name}: ${w}`))
  const warningNote = metricWarnings.length
    ? `<p class="hint" style="color:var(--warn)">⚠ ${metricWarnings.join('；')}</p>`
    : ''
  return reliabilityNote + warningNote + `<table class="cmp"><thead><tr><th>指标（时间 ${comp.split ?? 'time_70_30'} 切分，测试 ${comp.test_samples ?? 0} 条）</th>`
    + `<th>逻辑回归（基线）</th><th>${tName}</th><th>集成（校准后平均）</th></tr></thead>`
    + `<tbody>${rows.join('')}</tbody></table>`
    + `<p class="legend">选型规则：${comp.rule ?? '--'} —— 预警系统宁可漏报也不误报，`
    + `因此虚警率是硬约束。当前在线推理模型：<b>${comp.active}</b> `
    + '<span style="color:var(--accent-2)">✔ 在线推理中</span>。'
    + `时序模型（${tArch || 'conv1d'}）共 ${tp.params ?? 0} 个参数、`
    + `纯 NumPy 前向推理、权重以 JSON 落盘，训练耗时 ${tp.trained_s ?? 0} 秒；`
    + '推理前经 Platt 概率校准，使两个模型的概率处于同一尺度，'
    + '下游阈值规则（预警事件、自适应番茄钟）才可互换使用。</p>'
}

const ehHtml = (data) => {
  const eh = data.expression_head || {}
  const labels = eh.labels || ['neutral', 'thinking', 'confused', 'bored', 'happy']
  const ehCn = { neutral: '中性', thinking: '思索', confused: '困惑', bored: '无聊', happy: '愉悦' }
  const realEval = eh.real_eval || {}
  const disEval = eh.distill_eval || {}
  const cm = realEval.confusion ?? eh.confusion

  let ehRows = ''
  if (cm) {
    for (let i = 0; i < labels.length; i++) {
      const row = i < cm.length ? (cm[i] || []) : []
      const cells = row.map((v, j) =>
        `<td style="${j === i ? 'background:var(--chip-ok-brd);color:var(--chip-ok-txt)' : (v ? 'background:var(--chip-alert-brd);color:var(--chip-alert-txt)' : '')}">${v}</td>`)
      ehRows += `<tr><td>${ehCn[labels[i]] ?? labels[i]}</td>${cells.join('')}</tr>`
    }
  }
  let ehTable
  if (ehRows) {
    const ths = labels.map((n) => `<th>${ehCn[n] ?? n}</th>`).join('')
    ehTable = `<table class="cmp"><thead><tr><th>真实 / 预测</th>${ths}</tr></thead><tbody>${ehRows}</tbody></table>`
    // 混淆矩阵 → 各类别 精确率/召回率/F1（行=真实，列=预测）
    const nCls = labels.length
    const colSums = new Array(nCls).fill(0.0)
    const prRows = []
    for (let i = 0; i < Math.min(nCls, cm.length); i++) {
      const rw = cm[i] || []
      const rowSum = rw.reduce((a, v) => a + (Number(v) || 0), 0)
      const tp = i < rw.length ? Number(rw[i]) : 0.0
      for (let j = 0; j < Math.min(nCls, rw.length); j++) colSums[j] += Number(rw[j]) || 0
      prRows.push([i, tp, rowSum > 0 ? tp / rowSum : null])
    }
    const cells = prRows.map(([i, tp, rec]) => {
      const prec = colSums[i] > 0 ? tp / colSums[i] : null
      const f1 = prec && rec && prec + rec > 0 ? (2 * prec * rec) / (prec + rec) : null
      const p3 = (v) => (v !== null && v !== undefined ? `${Math.round(v * 100)}%` : '--')
      return `<tr><td>${ehCn[labels[i]] ?? labels[i]}</td><td>${p3(prec)}</td><td>${p3(rec)}</td><td>${p3(f1)}</td></tr>`
    })
    ehTable += `<table class="cmp" style="margin-top:10px"><thead><tr><th>类别</th>`
      + '<th>精确率 Precision</th><th>召回率 Recall</th><th>F1</th></tr></thead><tbody>'
      + cells.join('')
      + '</tbody></table>'
      + '<p class="legend">精确率=判成该表情时真的是该表情的比例；召回率=该表情被正确识别的比例。'
      + '哪一行召回率低，就重点补充哪个表情的人工标注样本。</p>'
  } else {
    ehTable = "<p class='hint'>混淆矩阵：尚未积累真实样本（摄像头模式使用一段时间后自动出现）。</p>"
  }
  const vaAcc = isNum(eh.val_acc) ? pct1(eh.val_acc) : '--'
  const disAcc = isNum(disEval.accuracy) ? pct1(disEval.accuracy) : '--'
  return `<p class="hint">表情识别采用「规则公式 + 自训练分类头」双路融合（各占 50%）：
规则公式保证可解释与开箱即用，分类头从 12 维 blendshape 特征上学习，
支持规则采样与人工标注的增量训练。</p>
<div class="kpis" style="margin:12px 0">
  <div class="kpi"><div class="v">${eh.source ?? '未训练'}</div>
    <div class="l">分类头来源</div><div class="s">蒸馏 / 在线 / 人工</div></div>
  <div class="kpi"><div class="v">${eh.samples ?? 0}</div>
    <div class="l">样本库条数</div><div class="s">其中人工标注 ${eh.human ?? 0} 条</div></div>
  <div class="kpi"><div class="v">${vaAcc}</div>
    <div class="l">留出集准确率</div><div class="s">真实样本优先，缺失时为蒸馏自洽性</div></div>
</div>
${ehTable}
<p class="legend">说明：蒸馏样本上的留出集准确率 ${disAcc}
反映的是「网络能否复现规则口径」的自洽性检查；真实泛化能力以真实采集/人工标注样本的
混淆矩阵为准（行=真实表情，列=模型预测，对角线为正确）。</p>`
}

const render = (data) => {
  const feats = data.features || []
  const bt = data.backtest_7d || {}
  const trained = !!data.trained
  const srcLabel = trained ? '已训练（增量重训）' : '启发式标定（样本积累中）'
  const acc = data.accuracy
  const accTxt = isNum(acc) ? pct1(acc) : '--'
  const hitTxt = isNum(bt.recall) ? pct0(bt.recall) : '--'
  const updatedTxt = data.updated_at ? fmtTsLocal(data.updated_at) : '--'
  const warnThr = numOr(data.warn_threshold, 0.65)
  const hz = Math.trunc(numOr(data.horizon_s, 15))

  // KPI
  const posRate = isNum(data.pos_rate) ? pct0(data.pos_rate) : '--'
  q('kpisHost').innerHTML = [
    `<div class="kpi"><div class="v" style="font-size:19px">${srcLabel}</div>`
      + `<div class="l">模型来源</div><div class="s">更新于 ${updatedTxt}</div></div>`,
    `<div class="kpi"><div class="v">${data.samples ?? 0}</div>`
      + `<div class="l">训练样本数</div><div class="s">窗口 ${data.window_s}s · `
      + `正样本率 ${posRate}</div></div>`,
    `<div class="kpi"><div class="v">${accTxt}</div>`
      + '<div class="l">训练集准确率</div><div class="s">训练后回放参考值</div></div>',
    `<div class="kpi"><div class="v">${hitTxt}</div>`
      + '<div class="l">近 7 天事件召回率</div><div class="s">'
      + `${bt.hits ?? 0}/${bt.events ?? 0} 个分心事件被提前预警</div></div>`,
    `<div class="kpi"><div class="v">${pct0(warnThr)}</div>`
      + `<div class="l">预警风险阈值</div><div class="s">提前 ${hz} 秒预警</div></div>`,
  ].join('')

  // 双模型对比
  const tArch = String((data.temporal || {}).arch ?? '')
  const tName = /lstm/i.test(tArch) ? 'LSTM（自研）' : '时序卷积 1D-CNN（自研）'
  q('cmpHost').innerHTML = cmpHtml(data, tName, tArch)

  // 特征权重条
  const maxAbs = Math.max(1e-6, ...feats.map((f) => Math.abs(toNum(f.w))))
  const rows = [...feats]
    .sort((a, b) => Math.abs(toNum(b.w)) - Math.abs(toNum(a.w)))
    .map((f) => {
      const w = toNum(f.w)
      const hw = toNum(f.heuristic_w)
      const pct = (Math.abs(w) / maxAbs) * 100.0
      const hpct = (Math.abs(hw) / maxAbs) * 100.0
      const color = w >= 0 ? '#f59e0b' : '#22c55e' // 语义状态色：条形填充，两主题均可读
      const txtColor = w >= 0 ? 'var(--warn)' : 'var(--ok)' // 数值是正文文字，走语义令牌保证浅色可读
      const marker = trained && Math.abs(hw) > 1e-6
        ? `<u style="left:${Math.min(100.0, hpct).toFixed(1)}%" title="启发式权重 ${signed2(hw)}"></u>`
        : ''
      return `<div class="frow"><div class="fname">${f.label}`
        + `<span class="fkey">${f.key}</span></div>`
        + `<div class="fbar"><i style="width:${pct.toFixed(1)}%;background:${color}"></i>${marker}</div>`
        + `<div class="fval" style="color:${txtColor}">${signed2(w)}</div></div>`
    })
  const barsHtml = rows.join('') || '<p class="hint">暂无特征权重</p>'
  const barsLegend = trained
    ? '<p class="legend">橙色/绿色条=当前模型权重（正=提高分心风险，负=降低）；'
      + '<span style="color:var(--info)">蓝色竖线</span>=人工标定的启发式权重参考，'
      + '两者差距越大说明模型从你的历史数据里学到的个性化模式越多。</p>'
    : ''
  q('barsHost').innerHTML = barsHtml + barsLegend

  const nSamples = Math.trunc(toNum(data.samples))
  const minN = Math.trunc(numOr(data.min_samples, 60))
  q('minSamples').textContent = String(minN)
  const trainTip = trained
    ? `训练样本已达阈值（${nSamples} / ${minN} 条），每次会话结束会用 SQLite 历史记录`
      + '自动增量重训，模型随使用越来越懂你。'
    : `样本进度 <b>${nSamples} / ${minN}</b> 条 —— 再积累 <b>${Math.max(0, minN - nSamples)}</b> 条即可自动开始增量训练。`
      + '正常使用摄像头学习（会话结束后自动积累），无需任何手动操作。'
  q('trainTipHost').innerHTML = `<div class="tip">${trainTip}</div>`

  // 近 7 天预警回测
  q('btHost').innerHTML = btHtml(bt)
  q('horizonA').textContent = String(hz)
  q('thrA').textContent = String(Math.round(warnThr * 100))
  q('horizonB').textContent = String(hz)

  // 沙盒
  const bias = numOr(data.bias, 0.0)
  const grid = q('sbGrid')
  grid.innerHTML = [...feats]
    .sort((a, b) => Math.abs(toNum(b.w)) - Math.abs(toNum(a.w)))
    .map((f) => `<div class="sb-row"><span class="sb-name">${f.label}`
      + `<span class="fkey">${f.key} · w=${signed2(toNum(f.w))}</span></span>`
      + `<input type="range" min="-3" max="3" step="0.1" value="0" data-w="${toNum(f.w).toFixed(4)}" />`
      + `<span class="sb-val" id="v_${f.key}">0.0</span></div>`)
    .join('')
  const sbFill = q('sbFill')
  const sbRisk = q('sbRisk')
  const sbVerdict = q('sbVerdict')
  const sbox = () => {
    let z = bias
    grid.querySelectorAll('input[type=range]').forEach((r) => {
      z += parseFloat(r.dataset.w) * parseFloat(r.value)
    })
    grid.querySelectorAll('.sb-row').forEach((row) => {
      const r = row.querySelector('input[type=range]')
      row.querySelector('.sb-val').textContent = parseFloat(r.value).toFixed(1)
    })
    const p = 1 / (1 + Math.exp(-z))
    sbRisk.textContent = `${Math.round(p * 100)}%`
    sbFill.style.width = `${(p * 100).toFixed(1)}%`
    if (p >= warnThr) {
      sbVerdict.textContent = '高风险区 → 会触发预警'
      sbVerdict.className = 'sb-bad'
    } else if (p >= warnThr * 0.6) {
      sbVerdict.textContent = '临界区 → 注意状态'
      sbVerdict.className = 'sb-mid'
    } else {
      sbVerdict.textContent = '安全区'
      sbVerdict.className = 'sb-ok'
    }
  }
  q('sbThr').style.left = `${(warnThr * 100).toFixed(0)}%`
  q('sbLegend').innerHTML = `黑色竖线为在线预警阈值（${Math.round(warnThr * 100)}%）——超过它系统就会提前 15 秒提醒你。`
    + '试着把「分数斜率」拉高或「闭眼占比」拉大，看风险怎么飙升；再把它们归零看模型如何回到安全区。'
  grid.addEventListener('input', sbox)
  sbox()

  // 工作原理
  q('ehHost').innerHTML = ehHtml(data)
  q('mWindow').textContent = String(data.window_s ?? '--')
  q('mHorizon').textContent = String(hz)
  q('mInterval').textContent = fmtG(numOr(data.interval_s, 2.0))
}

// 失败不再静默：骨架占位之外给出可见错误与重试入口
async function loadCard() {
  const box = document.getElementById('loadErr')
  try {
    const r = await fetch('/api/model/card', { cache: 'no-store' })
    if (!r.ok) throw new Error('HTTP ' + r.status)
    const data = await r.json()
    if (!data || typeof data !== 'object') throw new Error('返回格式异常')
    render(data)
    if (box) box.style.display = 'none'
  } catch (e) {
    if (!box) return
    box.style.display = 'block'
    const m = document.getElementById('loadErrMsg')
    if (m) m.textContent = '模型卡片加载失败：' + ((e && e.message) || '网络异常')
    const b = document.getElementById('loadRetry')
    if (b) b.onclick = () => loadCard()
  }
}

onMounted(() => loadCard())
</script>

<template>
  <div style="display:contents"></div>
</template>
