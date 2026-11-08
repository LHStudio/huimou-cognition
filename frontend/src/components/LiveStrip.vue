<script setup>
// 实时数据条：2s 轮询 /api/live，连续失败 3 次后退避 10s 并隐藏数值
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { fetchLive } from '../api/client'

const snap = ref(null)      // 最近一次成功快照
const broken = ref(false)   // 数据通道异常
let fails = 0
let timer = 0

// 状态 → 颜色
const STATE_COLOR = {
  normal: 'var(--ok)',
  focused: 'var(--ok)',
  distracted: 'var(--alert)',
  fatigued: 'var(--warn)',
  looking_away: 'var(--warn)',
  drowsy: 'var(--warn)'
}

function setState(s) {
  snap.value = s
  fails = 0
  broken.value = false
  ensureInterval(2000)
}

function fail() {
  fails += 1
  if (fails >= 3) {
    broken.value = true
    ensureInterval(10000) // 退避轮询，通道恢复后自动提速
  }
}

function ensureInterval(ms) {
  if (timer && curMs === ms) return
  clearInterval(timer)
  timer = 0
  curMs = ms
  timer = setInterval(poll, ms)
}
let curMs = 0

async function poll() {
  try {
    // /api/live 返回 { session: {...} } 信封；状态条只需要会话快照本身。
    // 旧实现把整个信封塞进 setState，snap.session_active / snap.score 恒为
    // undefined -> 实时条 100% 恒待机。解包放在消费点，保持 fetchLive 薄封装。
    const h = await fetchLive()
    setState(h.session || {})
  } catch {
    fail()
  }
}

const active = computed(() => snap.value && !!snap.value.session_active)
const scoreText = computed(() => {
  const v = snap.value && snap.value.score
  return typeof v === 'number' && isFinite(v) ? v.toFixed(1) : '--'
})
const stateLabel = computed(() =>
  (snap.value && snap.value.state_label) || (snap.value && snap.value.state) || ''
)
const stateColor = computed(() => STATE_COLOR[snap.value && snap.value.state] || 'var(--info)')

// 预警：risk 为 0~1 浮点
const risk = computed(() => {
  const f = snap.value && snap.value.forecast
  const r = f && f.risk
  return typeof r === 'number' && isFinite(r) ? Math.max(0, Math.min(1, r)) : null
})
const leadText = computed(() => {
  const f = snap.value && snap.value.forecast
  const s = f && f.lead_s
  return typeof s === 'number' && isFinite(s) ? `${Math.round(s)}s` : ''
})
const tip = computed(() => {
  if (broken.value) return '实时数据不可用（后端未启动或网络异常），正在低频重试'
  if (!active.value) return '开始会话后这里显示实时注意力分数与分心预警'
  const parts = [`分数 ${scoreText.value}`, stateLabel.value]
  if (risk.value != null) parts.push(`30 秒分心风险 ${Math.round(risk.value * 100)}%${leadText.value ? `（提前 ${leadText.value}）` : ''}`)
  const p = snap.value.pomodoro
  if (p && p.active) parts.push(`番茄：${p.phase || ''} ${p.left_mmss || p.mmss || ''}`)
  return parts.join(' · ')
})

onMounted(() => {
  poll()
  ensureInterval(2000)
})
onBeforeUnmount(() => {
  clearInterval(timer)
  timer = 0
})
</script>

<template>
  <section class="card live" :title="tip">
    <header class="head">
      <span class="title">实时状态</span>
      <i v-if="active" class="pulse-dot"></i>
      <span v-else class="idle-tag">待机</span>
    </header>

    <template v-if="broken">
      <div class="broken">实时数据暂不可用，正在低频重试…</div>
    </template>
    <template v-else>
      <div class="main-row">
        <div class="score">{{ scoreText }}</div>
        <div class="side">
          <span v-if="stateLabel" class="state" :style="{ color: stateColor }">
            <i class="dot" :style="{ background: stateColor }"></i>{{ stateLabel }}
          </span>
          <span v-if="active" class="sub">注意力分数</span>
        </div>
      </div>

      <div v-if="risk != null && active" class="risk">
        <div class="risk-bar"><i :style="{ width: Math.round(risk * 100) + '%' }"></i></div>
        <span class="risk-text">
          分心预警 {{ Math.round(risk * 100) }}%<template v-if="leadText"> · 提前 {{ leadText }}</template>
        </span>
      </div>

      <!-- 番茄钟（字段防御式渲染） -->
      <div
        v-if="snap && snap.pomodoro && snap.pomodoro.active"
        class="pomo"
      >🍅 {{ snap.pomodoro.phase || '进行中' }} {{ snap.pomodoro.left_mmss || snap.pomodoro.mmss || '' }}</div>
    </template>

    <div v-if="!broken && !active" class="idle-tip">当前无进行中会话</div>
  </section>
</template>

<style scoped>
.live { padding: 13px 16px; }
.head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
}
.title {
  font-size: 12px;
  color: var(--dim);
  letter-spacing: .5px;
}
/* 状态点辉光：附加动效，属「语义状态点色可留」类（跟随 --ok 同色系，两主题可读） */
.pulse-dot {
  width: 7px; height: 7px;
  border-radius: 50%;
  background: var(--ok);
  box-shadow: 0 0 8px rgba(52, 211, 153, 0.6);
  animation: pulse 1.6s infinite;
}
@keyframes pulse {
  0%, 100% { opacity: 1; }
  50% { opacity: .45; }
}
@media (prefers-reduced-motion: reduce) {
  .pulse-dot { animation: none; }
}
.idle-tag {
  font-size: 10.5px;
  color: var(--away);
  border: 1px solid var(--line);
  border-radius:var(--r-pill);
  padding: 2px 9px;
  margin-left: auto;
}

.main-row {
  display: flex;
  align-items: baseline;
  gap: 12px;
}
.score {
  font-size: 42px;
  font-weight: 800;
  font-family: var(--mono);
  line-height: 1;
  background: var(--accent-grad);
  -webkit-background-clip: text;
  background-clip: text;
  color: transparent;
}
.side { display: flex; flex-direction: column; gap: 3px; }
.state {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  font-weight: 600;
}
.state .dot { width: 7px; height: 7px; }
.sub { font-size: 11px; color: var(--dim); }

.risk {
  margin-top: 10px;
  display: flex;
  align-items: center;
  gap: 10px;
}
.risk-bar {
  flex: 1 1 auto;
  height: 6px;
  border-radius:var(--r-pill);
  background: var(--card-hover);
  overflow: hidden;
  border: 1px solid var(--line-soft);
}
.risk-bar i {
  display: block;
  height: 100%;
  border-radius: inherit;
  background: linear-gradient(90deg, var(--warn), var(--alert));
  transition: width .3s;
}
.risk-text { font-size: 11.5px; color: var(--muted); white-space: nowrap; }

.pomo {
  margin-top: 10px;
  font-size: 12.5px;
  color: var(--chip-info-txt);
  background: var(--chip-info-bg);
  border: 1px solid var(--chip-info-brd);
  border-radius: var(--radius-sm);
  padding: 6px 10px;
  display: inline-block;
}
.broken {
  font-size: 12.5px;
  color: var(--dim);
  padding: 8px 0 2px;
}
.idle-tip {
  margin-top: 8px;
  font-size: 12.5px;
  color: var(--dim);
}
</style>
