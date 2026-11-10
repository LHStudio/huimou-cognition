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

// ---- 页首「训练进度」卡：两套模型各一行 ----
// 状态机：idle(样本积累进度) / busy(条纹流动+已用秒数) / done(满格✔+结果) / error(红条)
const tpState = {}
function tpSet(model, state, chipText, text, pct) {
  const fill = q(`tpFill${model}`)
  const chip = q(`tpChip${model}`)
  const txt = q(`tpText${model}`)
  if (!fill || !chip || !txt) return
  if (tpState[model]?.timer) { clearInterval(tpState[model].timer); tpState[model].timer = null }
  const suffix = state === 'busy' ? ' is-busy' : state === 'done' ? ' is-done' : state === 'error' ? ' is-error' : ''
  fill.className = `tp-fill${suffix}`
  chip.className = `tp-chip${suffix}`
  chip.textContent = chipText
  txt.textContent = text
  fill.style.width = `${Math.max(0, Math.min(100, Number(pct) || 0)).toFixed(1)}%`
  tpState[model] = { state }
}
function tpBusy(model, name) {
  const startedAt = Date.now()
  tpSet(model, 'busy', '训练中', `${name}正在训练，已用 0 秒…`, 8)
  const timer = setInterval(() => {
    const sec = Math.floor((Date.now() - startedAt) / 1000)
    // 后端是一次性 POST、没有百分比回报，用渐近动画：随时间逼近 95%，绝不假装完成
    const pct = 95 * (1 - Math.exp(-sec / 25))
    const fill = q(`tpFill${model}`)
    const txt = q(`tpText${model}`)
    if (fill) fill.style.width = `${pct.toFixed(1)}%`
    if (txt) txt.textContent = `${name}正在训练，已用 ${sec} 秒；完成后此条自动满格并显示结果，请勿关闭页面。`
  }, 500)
  tpState[model] = { state: 'busy', timer }
}
function tpDone(model, text) {
  const d = new Date()
  tpSet(model, 'done', `✔ 训练完成 ${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`, text, 100)
}
function tpError(model, text) {
  tpSet(model, 'error', '✖ 训练失败', text, 100)
}

// 每次模型卡片刷新后同步两条进度行的“静息态”（不打断进行中的 busy 动画）
function renderTrainRows(data) {
  // -- 分心预测模型行 --
  if (tpState.Distraction?.state !== 'busy') {
    const nSamples = Math.trunc(toNum(data.samples))
    const minN = Math.trunc(numOr(data.min_samples, 60))
    if (data.training) {
      tpSet('Distraction', 'busy', '后台自动重训中', '会话结束后自动增量重训进行中；本页面会自动刷新到训练完成。', 60)
    } else if (data.trained) {
      tpSet('Distraction', 'done', '✔ 已训练',
        `更新于 ${data.updated_at ? fmtTsLocal(data.updated_at) : '--'} · 训练样本 ${nSamples} 条 · `
        + `训练集准确率 ${isNum(data.accuracy) ? pct1(data.accuracy) : '--'}（分心模型口径，不与表情识别率比较）`, 100)
    } else {
      tpSet('Distraction', 'idle', '样本积累中',
        `样本进度 ${nSamples} / ${minN} 条；攒够后会话结束自动增量训练，当前条显示积累进度。`,
        minN > 0 ? (nSamples / minN) * 100 : 0)
    }
  }
  // -- 表情分类模型行 --
  if (tpState.Expression?.state !== 'busy') {
    const eh = data.expression_head || {}
    const byLabel = eh.human_by_label || {}
    const humanCount = Object.values(byLabel).reduce((s, n) => s + (Number(n) || 0), 0)
    const covered = Object.values(byLabel).filter((n) => Number(n) > 0).length
    const trained = Boolean(eh.source) || isNum(eh.val_acc)
    if (trained) {
      const humanEval = eh.human_eval || {}
      const publicEval = eh.public_eval || {}
      const showAcc = Number(humanEval.n) >= 10 && isNum(humanEval.accuracy) ? humanEval
        : (Number(publicEval.n) >= 10 && isNum(publicEval.accuracy) ? publicEval : null)
      const accTxt = showAcc ? pct1(showAcc.accuracy) : (isNum(eh.val_acc) ? pct1(eh.val_acc) : '--')
      const accSrc = showAcc ? (showAcc === humanEval ? '人工留出' : '公开集外部留出') : '随机验证集'
      // 宏平均 F1 必须与准确率来自同一评估集，避免同页两个「宏平均 F1」打架
      const f1Val = showAcc ? showAcc.macro_f1 : eh.macro_f1
      const f1Txt = isNum(f1Val) ? pct1(f1Val) : '--'
      const srcLabel = ({ distill: '规则蒸馏冷启动', mixed: '规则蒸馏 + 本地样本 + 公开集', public: '公开集 + 本地样本', samples: '本地样本' })[String(eh.source || '')]
        || (eh.source ? '本地权重' : '--')
      tpSet('Expression', 'done', '✔ 已训练',
        `权重来源：${srcLabel} · 人工标注 ${humanCount} 条 · ${accSrc}：准确率 ${accTxt} / 宏平均 F1 ${f1Txt}（表情模型口径，不与分心模型准确率比较）`, 100)
    } else {
      const gatePct = (Math.min(humanCount, 5) / 5) * 50 + (Math.min(covered, 2) / 2) * 50
      tpSet('Expression', 'idle', '未训练（样本不足）',
        `人工标注 ${humanCount}/5 条 · 覆盖表情 ${covered}/2 类；满足后点右列「用人工样本训练」，当前条显示训练门槛进度。`,
        gatePct)
    }
  }
}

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

const ehParts = (data) => {
  const eh = data.expression_head || {}
  const labels = ['neutral', 'thinking', 'confused', 'bored', 'happy']
  const ehCn = { neutral: '中性', thinking: '思索', confused: '困惑', bored: '无聊', happy: '愉悦' }
  const humanByLabel = eh.human_by_label || {}
  const humanCount = Math.max(0, Number(eh.human) || 0)
  const coveredLabels = labels.filter((label) => Number(humanByLabel[label]) > 0).length
  const canTrainFromHuman = humanCount >= 5 && coveredLabels >= 2
  const sourceCode = String(eh.source || '')
  const sourceLabel = ({ distill: '规则蒸馏冷启动', mixed: '规则蒸馏 + 本地样本 + 公开集', public: '公开集 + 本地样本', samples: '本地样本' })[sourceCode]
    || (sourceCode ? '本地权重' : '尚无训练权重')
  const labelButtons = labels.map((label) => `<button type="button" class="expr-label-btn"
      data-expr-label="${label}" aria-pressed="false">${ehCn[label] ?? label}</button>`).join('')
  const labelCounts = labels.map((label) => `<span class="expr-count">${ehCn[label] ?? label}
      <b id="exprCount_${label}">${Math.max(0, Number(humanByLabel[label]) || 0)}</b></span>`).join('')
  const realEval = eh.real_eval || {}
  const humanEval = eh.human_eval || {}
  const publicEval = eh.public_eval || {}
  const disEval = eh.distill_eval || {}
  const hasHumanEval = Number(humanEval.n) >= 10 && Array.isArray(humanEval.confusion)
  const hasPublicEval = Number(publicEval.n) >= 10 && Array.isArray(publicEval.confusion)
  // 评估口径优先级：纯人工留出 > 公开集外部留出 > 本地混合留出（旧口径）> 蒸馏自洽
  const evalTier = hasHumanEval ? 'human'
    : hasPublicEval ? 'public'
      : (Array.isArray(realEval.confusion) ? 'real' : 'distill')
  const visibleEval = ({ human: humanEval, public: publicEval, real: realEval, distill: disEval })[evalTier]
  const realCm = visibleEval.confusion || null
  const distillCm = disEval.confusion || eh.confusion || null
  const cm = realCm || distillCm
  const cmTitle = ({ human: '纯人工留出标签 / 预测',
    public: '公开集外部留出 / 预测（弱监督代理标签）',
    real: '本地混合标签 / 预测', distill: '蒸馏合成标签 / 预测' })[evalTier]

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
  const p1 = (v) => (isNum(v) ? pct1(v) : '--')
  const displayAcc = visibleEval.accuracy ?? disEval.accuracy ?? eh.val_acc
  const vaAcc = p1(displayAcc)
  const evalName = ({ human: '纯人工标注留出', public: '公开集外部留出',
    real: '本地混合留出', distill: '蒸馏自洽留出' })[evalTier]
  const accuracyLabel = `表情模型 · ${evalName}准确率`
  const evalRows = (visibleEval.confusion || []).map((row) => row.reduce((sum, value) => sum + (Number(value) || 0), 0))
  const evalN = evalRows.reduce((sum, value) => sum + value, 0)
  const pickNum = (...vs) => {
    for (const v of vs) if (isNum(v)) return Number(v)
    return null
  }
  const majorityBaseline = pickNum(visibleEval.majority_baseline) ?? (evalN ? Math.max(...evalRows) / evalN : null)
  const macroF1 = pickNum(visibleEval.macro_f1, eh.macro_f1)
  const balancedAcc = pickNum(visibleEval.balanced_acc, eh.balanced_acc)
  const qualityLabel = `表情模型 · 宏平均 F1（五类均衡）`
  const qualityVal = p1(macroF1)
  const qualitySub = `${evalName} ${visibleEval.n ?? evalN} 条 · 平衡准确率 ${p1(balancedAcc)}`
  const evaluationCaution = evalTier === 'real'
    ? `<p class="hint" style="color:var(--warn)">⚠ 当前 ${visibleEval.n ?? evalN} 条留出样本混合了自动规则伪标签与人工标签，不是纯人工测试集。多数类基线 ${p1(majorityBaseline)}；纯人工留出 ${humanEval.n ?? 0} 条、公开集外部留出 ${publicEval.n ?? 0} 条。不要把这个混合准确率当成真实泛化准确率。</p>`
    : (evalTier === 'public'
      ? '<p class="hint">公开集为 CREMA-D / SAVEE / RAVDESS 等演员表演片段的 MediaPipe 52 维 blendshape 序列，7 类基本情绪按弱监督规则映射到本项目的 5 类学习状态（不是人工标注的「困惑/无聊/思索」）。它按场次/演员整体留出，可作为跨人泛化的方向性信号，标签本身仍有噪声。</p>'
      : (evalTier === 'human'
        ? '<p class="hint">纯人工标注按类分层留出、训练期完全隔离，是当前最可信的本地信号；但它仍来自同一批录制会话，不等同于跨人泛化。</p>'
        : '<p class="hint">蒸馏留出只说明模型能复现内置规则，不代表真实识别效果。</p>'))
  const disAcc = isNum(disEval.accuracy) ? pct1(disEval.accuracy) : '--'
  const workbench = `<p class="hint">表情识别采用「规则公式 + 自训练分类头」双路融合（各占 50%）：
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
</section>`
  const stats = `<div class="kpis" style="margin:12px 0">
  <div class="kpi"><div class="v">${sourceLabel}</div>
    <div class="l">当前权重训练来源</div><div class="s">${eh.public_samples ? `含公开集 ${eh.public_samples} 帧 · ${eh.public_train_clips ?? 0} 段训练片段` : '尚未加载公开集样本'}</div></div>
  <div class="kpi"><div class="v">${eh.samples ?? 0}</div>
    <div class="l">本地样本库条数</div><div class="s">人工标注 ${eh.human ?? 0} 条 · 规则伪标注按类封顶 ${eh.rule_cap_per_class ?? 800} 条（丢弃 ${eh.rule_dropped ?? 0}）</div></div>
  <div class="kpi"><div class="v">${vaAcc}</div>
    <div class="l">${accuracyLabel}</div><div class="s">${visibleEval.n ?? evalN} 条留出 · 多数类基线 ${p1(majorityBaseline)}</div></div>
  <div class="kpi"><div class="v">${qualityVal}</div>
    <div class="l">${qualityLabel}</div><div class="s">${qualitySub}</div></div>
</div>
${evaluationCaution}${ehTable}
<p class="legend">数据来源：冷启动样本由项目内置表情规则生成并自动打标；运行中还会写入本地规则样本（按类封顶，避免同一套规则自证），人工标签权重为 3、规则样本权重为 1。
本次训练另接入公开数据集 <b>${eh.public_dataset || 'myned-ai/audio2face-mediapipe-arkit-teacher（CC-BY-NC-4.0，非商用）'}</b> 的 MediaPipe 52 维 blendshape 序列，经同一 12 维特征抽取后作为弱监督代理标签，权重 1.2；公开集 validation/test 分卷按场次/演员整体留出，只用于外部评估，不参与训练与随机验证切分。
蒸馏留出准确率 ${disAcc} 只反映模型复现规则的自洽性，不等于真实识别效果；<b>单一 accuracy 会被 neutral 多数类刷高</b>，所以本卡片同时给出宏平均 F1 与平衡准确率。<br>
<b>关于「识别率对不上」：</b>页首 KPI 的「分心模型 · 训练集准确率」属于底部「模型分析合览」的分心预测模型（训练集回放口径），
这里的「${accuracyLabel}」属于本通栏「表情模型评估（合览）」的表情分类模型（留出集口径）。两套模型、两种口径，表情这里数值更低是正常现象，二者不可直接比较；
想看表情模型的真实水平，优先看纯人工标注留出（≥10 条后自动单列）与公开集外部留出，并以宏平均 F1 / 平衡准确率为主要质量指标。</p>`
  return { workbench, stats }
}

const ehWorkbenchHtml = (data) => ehParts(data).workbench
const ehStatsHtml = (data) => ehParts(data).stats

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
    tpBusy('Expression', '表情分类模型')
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
      const publicEval = result.meta?.public_eval
      const realEval = result.meta?.real_eval
      const showAcc = humanEval && Number(humanEval.n) >= 10 && Number.isFinite(Number(humanEval.accuracy)) ? humanEval
        : (publicEval && Number(publicEval.n) >= 10 && Number.isFinite(Number(publicEval.accuracy)) ? publicEval : null)
      const accName = showAcc ? (showAcc === humanEval ? '人工标注' : '公开集外部') : '本地混合规则/人工'
      const fallbackEval = showAcc || realEval || {}
      // 准确率与宏平均 F1 必须取自同一评估集，避免同页/同句两个口径打架
      const f1Val = Number.isFinite(Number(fallbackEval.macro_f1)) ? (Number(fallbackEval.macro_f1) * 100).toFixed(1) + '%' : '--'
      const realResult = `${accName}留出：准确率 ${(Number(fallbackEval.accuracy || 0) * 100).toFixed(1)}%（${fallbackEval.n || 0} 条）`
        + ` / 宏平均 F1 ${f1Val}`
        + (showAcc ? '' : '；纯人工/公开集留出样本不足 10 条，仅供参考')
      const latestStatus = q('exprWorkbenchStatus')
      if (latestStatus) latestStatus.textContent = `训练完成：纳入 ${result.meta?.human_samples ?? 0} 条人工样本、${result.meta?.public_samples ?? 0} 帧公开集；${realResult}。`
      tpDone('Expression', `纳入 ${result.meta?.human_samples ?? 0} 条人工样本 · ${result.meta?.public_samples ?? 0} 帧公开集 · ${realResult}。下方模型卡片已同步刷新。`)
    } catch (error) {
      setStatus(error.message || '训练失败，请稍后重试。', true)
      tpError('Expression', error.message || '训练失败，请稍后重试。')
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
    tpBusy('Distraction', '分心预测模型')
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
      tpDone('Distraction', `共用 ${result.meta.samples} 个有效窗口训练，其中人工校正标签 ${result.meta.human_labels?.total ?? 0} 条。底部模型分析合览已同步刷新。`)
    } catch (error) {
      setStatus(error.message || '训练失败，请继续积累样本后重试。', true)
      tpError('Distraction', error.message || '训练失败，请继续积累样本后重试。')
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
      + `<div class="l">分心模型 · 来源</div><div class="s">更新于 ${updatedTxt}</div></div>`,
    `<div class="kpi"><div class="v">${data.samples ?? 0}</div>`
      + `<div class="l">分心模型 · 训练样本数</div><div class="s">窗口 ${data.window_s}s · `
      + `正样本率 ${posRate}</div></div>`,
    `<div class="kpi"><div class="v">${accTxt}</div>`
      + '<div class="l">分心模型 · 训练集准确率</div><div class="s">训练后回放参考值 · 与表情识别率是两套模型，不可直接比较</div></div>',
    `<div class="kpi"><div class="v">${hitTxt}</div>`
      + '<div class="l">分心模型 · 近 7 天事件召回率</div><div class="s">'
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
  q('ehHost').innerHTML = ehWorkbenchHtml(data)
  q('ehStatsHost').innerHTML = ehStatsHtml(data)
  bindExpressionWorkbench(data.expression_head || {})
  q('mWindow').textContent = String(data.window_s ?? '--')
  q('mHorizon').textContent = String(hz)
  q('mInterval').textContent = fmtG(numOr(data.interval_s, 2.0))

  // 页首训练进度行（静息态同步；不打断点击训练触发的 busy 动画）
  renderTrainRows(data)
}

// 失败不再静默：骨架占位之外给出可见错误与重试入口
let trainPollTimer = null
async function loadCard() {
  const box = document.getElementById('loadErr')
  try {
    const r = await fetch('/api/model/card', { cache: 'no-store' })
    if (!r.ok) throw new Error('HTTP ' + r.status)
    const data = await r.json()
    if (!data || typeof data !== 'object') throw new Error('返回格式异常')
    render(data)
    // 后台自动重训中：每 5 秒轮询一次，直到 training 结束（进度条随刷新变为 ✔ 已训练）
    if (data.training && !trainPollTimer) {
      trainPollTimer = setTimeout(() => { trainPollTimer = null; loadCard() }, 5000)
    }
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
