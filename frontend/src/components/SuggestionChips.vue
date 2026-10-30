<script setup>
// 示例问题与快捷动作：点击即发送；「生成学习计划」触发计划生成
import { computed } from 'vue'
import { useCoachStore } from '../store/coach'

const store = useCoachStore()
const samples = computed(() => (store.status && Array.isArray(store.status.samples)) ? store.status.samples : [])

function askSample(q) {
  if (store.sending || !q) return
  store.ask(q)
}

async function makePlan() {
  if (store.planBusy || store.sending) return
  store.notify('正在生成新计划…')
  await store.generatePlan()
}
</script>

<template>
  <section class="card chips">
    <span class="label">试试这样问</span>
    <button
      v-for="q in samples"
      :key="q"
      type="button"
      class="chip"
      :disabled="store.sending"
      @click="askSample(q)"
    >{{ q }}</button>

    <button
      type="button"
      class="chip special"
      :disabled="store.planBusy || store.sending"
      :title="store.planBusy ? '正在生成…' : '由 AI 结合最近的学习数据生成一份可执行的周计划'"
      @click="makePlan"
    >
      {{ store.planBusy ? '生成中…' : '📅 生成学习计划' }}
    </button>
  </section>
</template>

<style scoped>
.chips {
  padding: 12px 14px;
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
}
.label {
  font-size: 11px;
  color: var(--dim);
  letter-spacing: .5px;
  width: 100%;
  margin-bottom: 2px;
}
.chip {
  font-size: 12.5px;
  color: var(--muted);
  background: var(--card-2);
  border: 1px solid var(--line-soft);
  border-radius: 999px;
  padding: 6px 12px;
  cursor: pointer;
  font-family: inherit;
  transition: color .15s, border-color .15s, background .15s;
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.chip:hover:not(:disabled) {
  color: var(--text);
  border-color: var(--accent);
  background: var(--card-hover);
}
.chip:disabled { opacity: .5; cursor: not-allowed; }
.chip.special {
  color: var(--accent);
  border-color: rgba(45, 212, 191, 0.4);
}
</style>
