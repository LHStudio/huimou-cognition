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

const distractionHtml = (data) => {
  const stats = data.human_labels || {}
  const byLabel = stats.by_label || {}
  const distracted = Math.max(0, Number(byLabel.distracted) || 0)
  const notDistracted = Math.max(0, Number(byLabel.not_distracted) || 0)
  const total = Math.max(0, Number(stats.total) || 0)
  const canTrain = total >= 5 && distracted > 0 && notDistracted > 0
  return `<section class="expr-workbench" aria-labelledby="distractionWorkbenchTitle">
  <div class="expr-workbench-head"><div>
    <h3 id="distractionWorkbenchTitle">把分心判断也标起来</h3>
    <p>对最近一个完整的 15 秒段点一次“有/没有分心”。系统自动绑定它之前 30 秒的特征；同一段重复点会修正原标签，不会重复造样本。</p>
  </div></div>
  <div class="expr-label-options" role="group" aria-label="校正刚过去15秒是否分心">
    <button type="button" class="expr-label-btn" data-distraction-label="distracted">刚才有分心</button>
    <button type="button" class="expr-label-btn" data-distraction-label="not_distracted">刚才没有分心</button>
  </div>
  <div class="expr-label-counts" aria-label="分心人工标签数量">
    <span class="expr-count">有分心 <b id="distractionCountPositive">${distracted}</b></span>
    <span class="expr-count">没有分心 <b id="distractionCountNegative">${notDistracted}</b></span>
    <span class="expr-count">已标注 <b id="distractionCountTotal">${total}</b></span>
  </div>
  <div class="expr-workbench-actions">
    <button type="button" class="btn" id="distractionTrainBtn" ${canTrain ? '' : 'disabled'}>用校正样本训练分心模型</button>
  </div>
  <p class="expr-privacy-note">只保存 10 维窗口特征、60×8 时序特征和标签，不保存截图/视频。人工校正训练的是分心时序模型，不会混入表情分类。</p>
  <p class="expr-workbench-status" id="distractionWorkbenchStatus" role="status" aria-live="polite">等待真实摄像头学习会话；至少 5 条且“有/没有分心”都出现后可手动训练。</p>
</section>`
}

const ehHtml = (data) => {
  const eh = data.expression_head || {}
  const labels = ['neutral', 'thinking', 'confused', 'bored', 'happy']
  const ehCn = { neutral: '中性', thinking: '思索', confused: '困惑', bored: '无聊', happy: '愉悦' }
  const humanByLabel = eh.human_by_label || {}
  const humanCount = Math.max(0, Number(eh.human) || 0)
  const coveredLabels = labels.filter((label) => Number(humanByLabel[label]) > 0).length
  const canTrainFromHuman = humanCount >= 5 && coveredLabels >= 2
  const sourceCode = String(eh.source || '')
  const sourceLabel = ({ distill: '规则蒸馏冷启动', mixed: '规则蒸馏 + 本地样本', samples: '本地样本' })[sourceCode]
    || (sourceCode ? '本地权重' : '尚无训练权重')
  const labelButtons = labels.map((label) => `<button type="button" class="expr-label-btn"
      data-expr-label="${label}" aria-pressed="false">${ehCn[label] ?? label}</button>`).join('')
  const labelCounts = labels.map((label) => `<span class="expr-count">${ehCn[label] ?? label}
      <b id="exprCount_${label}">${Math.max(0, Number(humanByLabel[label]) || 0)}</b></span>`).join('')
  const realEval = eh.real_eval || {}
  const humanEval = eh.human_eval || {}
  const disEval = eh.distill_eval || {}
  const hasHumanEval = Number(humanEval.n) >= 10 && Array.isArray(humanEval.confusion)
  const visibleEval = hasHumanEval ? humanEval : realEval
  const realCm = visibleEval.confusion || null
  const distillCm = disEval.confusion || eh.confusion || null
  const cm = realCm || distillCm
  const cmTitle = hasHumanEval ? '人工留出标签 / 预测' : (realCm ? '本地混合标签 / 预测' : '蒸馏合成标签 / 预测')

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
    ehTable = `<table class="cmp"><thead><tr><th>${cmTitle}</th>${ths}</tr></thead><tbody>${ehRows}</tbody></table>`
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
  const displayAcc = visibleEval.accuracy ?? disEval.accuracy ?? eh.val_acc
  const vaAcc = isNum(displayAcc) ? pct1(displayAcc) : '--'
  const accuracyLabel = hasHumanEval ? '人工标签留出准确率' : realCm ? '本地混合留出准确率' : distillCm ? '蒸馏自洽准确率' : '留出集准确率'
  const evalRows = (visibleEval.confusion || []).map((row) => row.reduce((sum, value) => sum + (Number(value) || 0), 0))
  const evalN = evalRows.reduce((sum, value) => sum + value, 0)
  const majorityBaseline = evalN ? Math.max(...evalRows) / evalN : null
  const evaluationCaution = realCm && !hasHumanEval
    ? `<p class="hint" style="color:var(--warn)">⚠ 当前 ${visibleEval.n ?? evalN} 条准确率留出样本混合了自动规则标签与人工标签，不是纯人工测试集。多数类基线 ${majorityBaseline == null ? '--' : pct1(majorityBaseline)}；人工标签留出仅 ${humanEval.n ?? 0} 条（至少 10 条后单独显示），不要把这个混合准确率当成真实泛化准确率。</p>`
    : (hasHumanEval
        ? '<p class="hint">人工标签留出已单独统计，但当前仍按样本随机切分、未按录制场次隔离；请把它作为方向性信号，不等同于跨场次/跨人泛化。</p>'
        : '')
  const disAcc = isNum(disEval.accuracy) ? pct1(disEval.accuracy) : '--'
  return `<p class="hint">表情识别采用「规则公式 + 自训练分类头」双路融合（各占 50%）：
规则公式保证可解释与开箱即用，分类头从 12 维 blendshape 特征上学习，
支持规则采样与人工标注的增量训练。</p>
<section class="expr-workbench" aria-labelledby="exprWorkbenchTitle">
  <div class="expr-workbench-head">
    <div><h3 id="exprWorkbenchTitle">学习时采一帧，人工校正表情</h3>
      <p>直接点一个表情标签：一次点击同时采集当前有效画面、保存对应面部特征与人工标签。</p></div>
  </div>
  <div class="expr-workbench-grid">
    <figure class="expr-preview" id="exprPreview">
      <div class="expr-preview-empty" id="exprPreviewEmpty">摄像头画面采集后会临时显示在这里</div>
      <img id="exprPreviewImage" alt="待人工标注的当前摄像头画面" hidden>
      <figcaption id="exprFrameMeta">尚未采集画面</figcaption>
    </figure>
    <div class="expr-label-panel">
      <p class="expr-label-title">这帧最接近哪种表情？点一下就提交</p>
      <div class="expr-label-options" role="group" aria-label="选择表情标签">${labelButtons}</div>
      <div class="expr-label-counts" aria-label="各类别人工标注数量">${labelCounts}</div>
      <div class="expr-workbench-actions">
        <button type="button" class="btn" id="exprTrainBtn" ${canTrainFromHuman ? '' : 'disabled'}>用人工样本训练</button>
      </div>
      <p class="expr-train-hint">已标注 <span id="exprHumanCount">${humanCount}</span> 条；至少 5 条且覆盖 2 类后可训练。建议每类积累更多样本。</p>
      <p class="expr-privacy-note">图片只在本机页面临时预览，不会保存截图；写入样本库的只有 12 维面部动作系数与所选标签。
        这是表情分类训练，不会改变分心时序预测模型。</p>
      <p class="expr-workbench-status" id="exprWorkbenchStatus" role="status" aria-live="polite">准备就绪</p>
    </div>
  </div>
</section>
<div class="kpis" style="margin:12px 0">
  <div class="kpi"><div class="v">${sourceLabel}</div>
    <div class="l">当前权重训练来源</div><div class="s">线上权重未加载公开集候选</div></div>
  <div class="kpi"><div class="v">${eh.samples ?? 0}</div>
    <div class="l">样本库条数</div><div class="s">其中人工标注 ${eh.human ?? 0} 条</div></div>
  <div class="kpi"><div class="v">${vaAcc}</div>
    <div class="l">${accuracyLabel}</div><div class="s">${realCm ? `${visibleEval.n ?? 0} 条留出样本 · 多数类基线 ${majorityBaseline == null ? '--' : pct1(majorityBaseline)}` : '只说明能复现规则，不代表真实泛化'}</div></div>
</div>
${evaluationCaution}${ehTable}
<p class="legend">数据来源：冷启动样本由项目内置表情规则生成并自动打标，不是开源数据集；运行中还会写入本地规则样本，人工标签权重为 3（规则样本权重为 1）。
蒸馏留出准确率 ${disAcc} 只反映模型复现规则的自洽性，不等于真实识别效果；本地留出集也可能含规则生成的伪标签，人工标注数量见上方。</p>`
}

function bindExpressionWorkbench(eh) {
  const labelButtons = [...document.querySelectorAll('[data-expr-label]')]
  const trainBtn = q('exprTrainBtn')
  const status = q('exprWorkbenchStatus')
  const image = q('exprPreviewImage')
  const empty = q('exprPreviewEmpty')
  const frameMeta = q('exprFrameMeta')
  if (!labelButtons.length || !trainBtn || !status || !image || !empty || !frameMeta) return

  let busy = false
  const humanByLabel = { ...(eh.human_by_label || {}) }
  const labelCn = { neutral: '中性', thinking: '思索', confused: '困惑', bored: '无聊', happy: '愉悦' }
  const setStatus = (message, error = false) => {
    status.textContent = message
    status.classList.toggle('is-error', error)
  }
  const canTrain = () => Object.values(humanByLabel).filter((n) => Number(n) > 0).length >= 2
    && Object.values(humanByLabel).reduce((sum, n) => sum + (Number(n) || 0), 0) >= 5
  const updateActions = () => {
    labelButtons.forEach((button) => { button.disabled = busy })
    trainBtn.disabled = busy || !canTrain()
    q('exprHumanCount').textContent = String(Object.values(humanByLabel)
      .reduce((sum, n) => sum + (Number(n) || 0), 0))
  }

  labelButtons.forEach((button) => {
    button.addEventListener('click', async () => {
      if (busy) return
      const label = button.dataset.exprLabel || ''
      busy = true
      setStatus('正在一次完成画面采集和标注…')
      updateActions()
      try {
        const response = await fetch('/api/expression/label-current', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ label }), cache: 'no-store',
        })
        const result = await response.json()
        if (!response.ok || !result.ok) throw new Error(result.detail || result.message || `HTTP ${response.status}`)
        humanByLabel[label] = (Number(humanByLabel[label]) || 0) + 1
        const count = q(`exprCount_${label}`)
        if (count) count.textContent = String(humanByLabel[label])
        image.src = result.image
        image.hidden = false
        empty.hidden = true
        frameMeta.textContent = `画面序号 ${result.frame_seq} · ${labelCn[label]} · 特征滞后 ${result.feature_age_s}s`
        setStatus(`已记为“${labelCn[label]}”。截图只临时预览，未写入磁盘。`)
      } catch (error) {
        setStatus(error.message || '标注失败，请检查摄像头后重试。', true)
      } finally {
        busy = false
        updateActions()
      }
    })
  })

  trainBtn.addEventListener('click', async () => {
    if (!canTrain()) return
    busy = true
    updateActions()
    const retainedImage = image.src
    const retainedMeta = frameMeta.textContent
    const startedAt = Date.now()
    setStatus('模型计算中：正在用蒸馏、在线规则与人工样本训练。')
    const progressTimer = setInterval(() => {
      setStatus(`模型计算中，已用 ${Math.floor((Date.now() - startedAt) / 1000)} 秒；完成后会自动更新模型卡片。`)
    }, 1000)
    try {
      const response = await fetch('/api/expression/train', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ require_human: true }),
      })
      const result = await response.json()
      if (!response.ok || !result.ok) throw new Error(result.detail || result.error || `HTTP ${response.status}`)
      await loadCard()
      const latestImage = q('exprPreviewImage')
      const latestMeta = q('exprFrameMeta')
      if (retainedImage && latestImage && latestMeta) {
        latestImage.src = retainedImage
        latestImage.hidden = false
        q('exprPreviewEmpty').hidden = true
        latestMeta.textContent = retainedMeta
      }
      const humanEval = result.meta?.human_eval
      const realEval = result.meta?.real_eval
      const realResult = humanEval && Number(humanEval.n) >= 10 && Number.isFinite(Number(humanEval.accuracy))
        ? `人工标注留出准确率 ${(Number(humanEval.accuracy) * 100).toFixed(1)}%（${humanEval.n} 条）`
        : `人工标注留出样本不足 10 条；混合规则/人工留出 ${(Number(realEval?.accuracy || 0) * 100).toFixed(1)}%（${realEval?.n || 0} 条，仅供参考）`
      const latestStatus = q('exprWorkbenchStatus')
      if (latestStatus) latestStatus.textContent = `训练完成：纳入 ${result.meta?.human_samples ?? 0} 条人工样本；${realResult}。`
    } catch (error) {
      setStatus(error.message || '训练失败，请稍后重试。', true)
    } finally {
      clearInterval(progressTimer)
      busy = false
      updateActions()
    }
  })

  updateActions()
}

function bindDistractionWorkbench(data) {
  const buttons = [...document.querySelectorAll('[data-distraction-label]')]
  const trainBtn = q('distractionTrainBtn')
  const status = q('distractionWorkbenchStatus')
  if (!buttons.length || !trainBtn || !status) return
  let stats = { ...(data.human_labels || {}) }
  let busy = false
  const labelsCn = { distracted: '有分心', not_distracted: '没有分心' }
  const updateCounts = () => {
    const by = stats.by_label || {}
    const positive = Number(by.distracted) || 0
    const negative = Number(by.not_distracted) || 0
    q('distractionCountPositive').textContent = String(positive)
    q('distractionCountNegative').textContent = String(negative)
    q('distractionCountTotal').textContent = String(Number(stats.total) || 0)
    buttons.forEach((button) => { button.disabled = busy })
    trainBtn.disabled = busy || Number(stats.total) < 5 || positive < 1 || negative < 1
  }
  const setStatus = (message, error = false) => {
    status.textContent = message
    status.classList.toggle('is-error', error)
  }
  buttons.forEach((button) => {
    button.addEventListener('click', async () => {
      if (busy) return
      const label = button.dataset.distractionLabel || ''
      busy = true
      updateCounts()
      setStatus('正在绑定最近 30 秒特征与刚过去 15 秒的判断…')
      try {
        const response = await fetch('/api/distraction/label-current', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ label }), cache: 'no-store',
        })
        const result = await response.json()
        if (!response.ok || !result.ok) throw new Error(result.detail || `HTTP ${response.status}`)
        stats = result.stats || stats
        const interval = `${result.target_start_s}–${result.target_end_s}s`
        setStatus(result.replaced
          ? `${interval} 的标签已修正为“${labelsCn[label]}”。`
          : `${interval} 已标为“${labelsCn[label]}”；只保存数值特征，不保存视频。`)
      } catch (error) {
        setStatus(error.message || '校正失败；需要真实摄像头学习会话。', true)
      } finally {
        busy = false
        updateCounts()
      }
    })
  })
  trainBtn.addEventListener('click', async () => {
    if (busy || trainBtn.disabled) return
    busy = true
    updateCounts()
    const startedAt = Date.now()
    setStatus('模型计算中：正在用会话标签与人工校正样本重训分心模型。')
    const progressTimer = setInterval(() => {
      setStatus(`模型计算中，已用 ${Math.floor((Date.now() - startedAt) / 1000)} 秒；完成后会自动更新模型卡片。`)
    }, 1000)
    try {
      const response = await fetch('/api/distraction/train', { method: 'POST', cache: 'no-store' })
      const result = await response.json()
      if (!response.ok || !result.ok) throw new Error(result.detail || `HTTP ${response.status}`)
      await loadCard()
      const refreshed = q('distractionWorkbenchStatus')
      if (refreshed) refreshed.textContent = `训练完成：共用 ${result.meta.samples} 个有效窗口，其中人工标签 ${result.meta.human_labels?.total ?? 0} 条。`
    } catch (error) {
      setStatus(error.message || '训练失败，请继续积累样本后重试。', true)
    } finally {
      clearInterval(progressTimer)
      busy = false
      updateCounts()
    }
  })
  updateCounts()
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
  q('feedbackHost').innerHTML = distractionHtml(data)
  bindDistractionWorkbench(data)
  q('ehHost').innerHTML = ehHtml(data)
  bindExpressionWorkbench(data.expression_head || {})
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
