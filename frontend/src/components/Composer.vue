<script setup>
// 输入区：自适应高度、字数、Enter/Shift+Enter、发送/停止、全局快捷键
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useCoachStore } from '../store/coach'

const store = useCoachStore()
const text = ref('')
const ta = ref(null)
const MAX = 300
const MAX_H = 138 // 约 6 行

const canSend = computed(() => !!text.value.trim() && !store.sending)

// 自适应高度（CSS max-height 兜底，滚动条自动出现）
function autoGrow() {
  const el = ta.value
  if (!el) return
  el.style.height = 'auto'
  el.style.height = Math.min(el.scrollHeight, MAX_H) + 'px'
}

function send() {
  if (!canSend.value) return
  const q = text.value
  text.value = ''
  autoGrow()
  store.ask(q)
}

function onKey(e) {
  // Enter 发送 / Shift+Enter 换行；输入法组合中不抢 Enter
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
    e.preventDefault()
    send()
  }
}

// 全局快捷键：/ 或 i 聚焦输入框（输入中不生效）；Esc 中断流式回复
function hotKey(e) {
  if (e.key === 'Escape') {
    if (store.sending) store.stop()
    if (ta.value) ta.value.blur()
    return
  }
  const tag = (e.target && e.target.tagName) || ''
  if (tag === 'TEXTAREA' || tag === 'INPUT' || (e.target && e.target.isContentEditable)) return
  if (e.metaKey || e.ctrlKey || e.altKey) return
  if (e.key === '/' || e.key === 'i' || e.key === 'I') {
    e.preventDefault()
    ta.value && ta.value.focus()
  }
}

onMounted(() => window.addEventListener('keydown', hotKey))
onBeforeUnmount(() => window.removeEventListener('keydown', hotKey))
</script>

<template>
  <form class="composer" @submit.prevent="send">
    <textarea
      ref="ta"
      v-model="text"
      class="input"
      rows="1"
      :maxlength="MAX"
      placeholder="问问 AI 教练…（Enter 发送，Shift+Enter 换行，/ 或 i 聚焦）"
      @input="autoGrow"
      @keydown="onKey"
    ></textarea>

    <div class="bar">
      <span class="count" :class="{ over: text.length >= MAX }">{{ text.length }}/{{ MAX }}</span>
      <button
        v-if="store.sending"
        type="button"
        class="btn danger small"
        @click="store.stop()"
      >■ 停止</button>
      <button
        v-else
        type="submit"
        class="btn primary small"
        :disabled="!canSend"
      >发送</button>
    </div>
  </form>
</template>

<style scoped>
.composer {
  background: var(--card);
  border: 1px solid var(--line-soft);
  border-radius: var(--radius);
  box-shadow: var(--shadow);
  padding: 10px 12px 8px;
  display: flex;
  flex-direction: column;
}
.input {
  width: 100%;
  resize: none;
  border: none;
  outline: none;
  background: transparent;
  color: var(--text);
  font-family: inherit;
  font-size: 14px;
  line-height: 1.6;
  min-height: 24px;
  padding: 2px 4px;
  overflow-y: auto;
}
.input::placeholder { color: var(--dim); }
.bar {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-top: 6px;
}
.count {
  font-size: 11px;
  color: var(--dim);
  font-family: var(--mono);
}
.count.over { color: var(--warn); }
.bar .btn { margin-left: auto; }
</style>
