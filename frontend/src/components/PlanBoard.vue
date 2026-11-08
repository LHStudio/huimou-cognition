<script setup>
// 本周学习计划：进度条 / 勾选即存 / 重新生成 / 五色标签
import { computed } from 'vue'
import { useCoachStore } from '../store/coach'

const store = useCoachStore()
const items = computed(() => (store.plan && Array.isArray(store.plan.items)) ? store.plan.items : [])
const total = computed(() => items.value.length)
const done = computed(() => items.value.filter((x) => x && x.done).length)
const pct = computed(() => (total.value ? Math.round((done.value / total.value) * 100) : 0))

// tag 五色映射：中英别名都兼容，未知 tag 走默认灰
const TAG_CLS = {
  专注: 't-green', focus: 't-green',
  休息: 't-blue', break: 't-blue',
  复盘: 't-purple', review: 't-purple',
  弱点: 't-orange', weak: 't-orange',
  纠错: 't-red', fix: 't-red', 错题: 't-red'
}
function tagCls(tag) {
  if (!tag) return 't-dim'
  return TAG_CLS[String(tag).trim().toLowerCase()] || 't-dim'
}

async function regen() {
  if (store.planBusy) return
  store.notify(store.plan ? '正在重新生成计划…' : '正在生成计划…')
  await store.generatePlan()
}

// 清空为破坏性操作：先确认
async function clearAll() {
  if (!total.value) return
  if (window.confirm('确定清空本周学习计划？')) await store.clearPlan()
}
</script>

<template>
  <section class="card plan">
    <header class="head">
      <span class="title">本周学习计划</span>
      <span v-if="store.plan && store.plan.created_at" class="ago">
        {{ new Date(store.plan.created_at * 1000).toLocaleDateString('zh-CN', { month: 'numeric', day: 'numeric' }) }} 生成
      </span>
      <button
        class="mini"
        type="button"
        :disabled="store.planBusy"
        :title="store.planBusy ? '生成中…' : '由 AI 重新生成一份计划'"
        @click="regen"
      >{{ store.planBusy ? '生成中' : '↻' }} 重新生成</button>
    </header>

    <div v-if="total" class="progress">
      <div class="bar"><i :style="{ width: pct + '%' }"></i></div>
      <span class="num">{{ done }}/{{ total }}</span>
      <button class="mini subtle" type="button" title="清空计划" @click="clearAll">清空</button>
    </div>

    <ul v-if="total" class="list">
      <li v-for="it in items" :key="it.id">
        <input
          type="checkbox"
          class="tick"
          :id="'plan-' + it.id"
          :checked="!!(it && it.done)"
          @change="store.toggleItem(it.id)"
        >
        <label :for="'plan-' + it.id" class="text" :title="it && it.text">{{ it ? it.text : '' }}</label>
        <span v-if="it && it.tag" class="tag" :class="tagCls(it.tag)">{{ it.tag }}</span>
      </li>
    </ul>

    <p v-else class="empty">聊两句或点「生成学习计划」，让 AI 给你排一份可执行的周计划。</p>
  </section>
</template>

<style scoped>
.plan { padding: 13px 16px; }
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
.ago {
  font-size: 10.5px;
  color: var(--dim);
  opacity: .8;
}
.mini {
  margin-left: auto;
  background: transparent;
  border: 1px solid var(--line);
  border-radius:var(--r-pill);
  color: var(--muted);
  font-size: 11px;
  padding: 3px 10px;
  cursor: pointer;
  font-family: inherit;
  white-space: nowrap;
}
.mini:hover:not(:disabled) {
  color: var(--accent);
  border-color: var(--accent);
}
.mini:disabled { opacity: .5; cursor: wait; }
.mini.subtle {
  margin-left: 0;
  border-color: transparent;
  color: var(--dim);
}
.mini.subtle:hover {
  color: var(--alert);
  border-color: var(--danger-brd);
}

.progress {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 10px;
}
.bar {
  flex: 1 1 auto;
  height: 6px;
  border-radius:var(--r-pill);
  background: var(--card-hover);
  border: 1px solid var(--line-soft);
  overflow: hidden;
}
.bar i {
  display: block;
  height: 100%;
  background: var(--accent-grad);
  border-radius: inherit;
  transition: width .3s;
}
.num {
  font-size: 11px;
  color: var(--muted);
  font-family: var(--mono);
}

.list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.list li {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 8px;
  border-radius: var(--radius-sm);
  font-size: 13px;
}
.list li:hover { background: var(--card-hover); }
.tick {
  accent-color: var(--accent);
  width: 15px;
  height: 15px;
  flex: 0 0 auto;
  cursor: pointer;
}
.text {
  flex: 1 1 auto;
  min-width: 0;
  cursor: pointer;
  color: var(--text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
/* 已完成项降对比度 */
li:has(.tick:checked) .text {
  color: var(--dim);
  text-decoration: line-through;
}
.tag {
  flex: 0 0 auto;
  font-size: 10px;
  padding: 2px 8px;
  border-radius:var(--r-pill);
  border: 1px solid transparent;
}
/* 五色标签：green/blue/red 走全站 chip 三件套令牌；purple/orange 系统暂无
   对应令牌，组件级保留（浅色主题用更深的同色相文字保可读性） */
.t-green { color: var(--chip-ok-txt); background: var(--chip-ok-bg); border-color: var(--chip-ok-brd); }
.t-blue { color: var(--chip-info-txt); background: var(--chip-info-bg); border-color: var(--chip-info-brd); }
.t-purple { color: #c084fc; background: rgba(192, 132, 252, 0.12); border-color: rgba(192, 132, 252, 0.3); }
.t-orange { color: #fb923c; background: rgba(251, 146, 60, 0.12); border-color: rgba(251, 146, 60, 0.3); }
.t-red { color: var(--chip-alert-txt); background: var(--chip-alert-bg); border-color: var(--chip-alert-brd); }
.t-dim { color: var(--muted); background: var(--card-hover); border-color: var(--line); }
html[data-theme="light"] .t-purple { color: var(--fatigued-txt); }
html[data-theme="light"] .t-orange { color: var(--warn); }

.empty {
  margin: 6px 0 2px;
  font-size: 12.5px;
  color: var(--dim);
  line-height: 1.7;
}
</style>
