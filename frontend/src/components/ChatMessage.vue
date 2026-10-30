<script setup>
// 单条消息：user 右侧纯文本 / assistant 左侧受限 Markdown；流式态与角标
import { computed, ref } from 'vue'
import ToolChips from './ToolChips.vue'
import { renderMd } from '../utils/md'

const props = defineProps({
  msg: { type: Object, required: true }
})

const isUser = computed(() => props.msg.role === 'user')
// assistant 正文走受限 Markdown（内部先整体转义，安全）；user 正文走纯文本插值
const html = computed(() => (isUser.value ? '' : renderMd(props.msg.text)))

const PHASE_LABEL = { thinking: '正在思考…', tooling: '正在调用工具…' }
const phaseText = computed(() => PHASE_LABEL[props.msg.phase] || '正在思考…')

// 角标文案：来源 / 模型
const metaText = computed(() => {
  if (isUser.value) return ''
  if (props.msg.source === 'offline') return '本地规则引擎'
  if (props.msg.source === 'llm') return props.msg.model ? `云端 · ${props.msg.model}` : '云端'
  if (props.msg.model) return props.msg.model
  return ''
})

const copied = ref(false)
let copyTimer = 0
async function copyMsg() {
  try {
    await navigator.clipboard.writeText(props.msg.text)
    copied.value = true
    clearTimeout(copyTimer)
    copyTimer = setTimeout(() => { copied.value = false }, 1400)
  } catch {
    // 剪贴板不可用（非安全上下文）时静默失败
  }
}
</script>

<template>
  <article class="msg" :class="isUser ? 'is-user' : 'is-bot'">
    <div class="bubble">
      <ToolChips v-if="!isUser && msg.tools && msg.tools.length" :tools="msg.tools" />

      <div v-if="msg.fallback" class="fallback">{{ msg.fallback }}</div>

      <!-- 流式思考徽标 -->
      <div v-if="msg.streaming && msg.phase && !msg.text" class="phase">
        <span class="phase-dots"><i></i><i></i><i></i></span>{{ phaseText }}
      </div>

      <!-- user：纯文本（自动转义） -->
      <p v-if="isUser" class="body plain">{{ msg.text }}</p>
      <!-- assistant：受限 Markdown -->
      <div
        v-else
        class="body md"
        v-html="html"
      ></div>

      <span v-if="msg.streaming && msg.text" class="caret" aria-hidden="true"></span>

      <div v-if="msg.error" class="err">⚠ {{ msg.error }}</div>

      <div v-if="!isUser && (metaText || props.msg.tools.length || msg.text)" class="meta">
        <span v-if="metaText" class="meta-src">{{ metaText }}</span>
        <span v-if="props.msg.tools.length" class="meta-src">工具 ×{{ props.msg.tools.length }}</span>
        <button class="copy" type="button" @click="copyMsg">
          {{ copied ? '已复制' : '复制' }}
        </button>
      </div>
    </div>
  </article>
</template>

<style scoped>
.msg {
  display: flex;
  /* 离屏消息跳过渲染（性能考核点） */
  content-visibility: auto;
  contain-intrinsic-size: auto 88px;
  max-width: 100%;
}
.is-user { justify-content: flex-end; }
.is-bot { justify-content: flex-start; }

.bubble {
  position: relative;
  max-width: min(88%, 720px);
  border-radius: var(--radius);
  padding: 10px 14px 8px;
  font-size: 14px;
  line-height: 1.75;
  border: 1px solid var(--line-soft);
  background: var(--card-2);
}
.is-user .bubble {
  background: rgba(45, 212, 191, 0.1);
  border-color: rgba(45, 212, 191, 0.32);
  border-top-right-radius: 4px;
}
.is-bot .bubble { border-top-left-radius: 4px; }

.body { overflow-wrap: break-word; }
.body.plain {
  margin: 0;
  white-space: pre-wrap;
}
/* Markdown 富文本节奏（v-html 内容无 scoped 属性，须用 :deep 穿透） */
.body.md :deep(:first-child) { margin-top: 0; }
.body.md :deep(:last-child) { margin-bottom: 0; }
.body.md :deep(p) { margin: 6px 0; }
.body.md :deep(h3), .body.md :deep(h4), .body.md :deep(h5) {
  margin: 10px 0 4px;
  font-size: 14px;
  font-weight: 700;
}
.body.md :deep(ul), .body.md :deep(ol) { margin: 6px 0; padding-left: 20px; }
.body.md :deep(li) { margin: 3px 0; }
.body.md :deep(a) { word-break: break-all; }
.body.md :deep(pre) {
  margin: 8px 0;
  padding: 10px 12px;
  background: var(--bg-soft);
  border: 1px solid var(--line-soft);
  border-radius: var(--radius-sm);
  overflow-x: auto;
}
.body.md :deep(code) {
  font-family: var(--mono);
  font-size: 12.5px;
}
.body.md :deep(code.md-inline) {
  background: var(--card-hover);
  border: 1px solid var(--line-soft);
  border-radius: 5px;
  padding: 1px 5px;
}
.body.md :deep(strong) { color: var(--text); }
.fallback {
  font-size: 12px;
  color: var(--dim);
  margin-bottom: 4px;
}
.phase {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: 12.5px;
  color: var(--muted);
  margin: 2px 0;
}
.phase-dots {
  display: inline-flex;
  gap: 3px;
}
.phase-dots i {
  width: 5px; height: 5px;
  border-radius: 50%;
  background: var(--accent);
  display: inline-block;
  animation: dot-bounce 1.1s infinite;
}
.phase-dots i:nth-child(2) { animation-delay: .15s; }
.phase-dots i:nth-child(3) { animation-delay: .3s; }
@keyframes dot-bounce {
  0%, 100% { opacity: .35; transform: translateY(0); }
  50% { opacity: 1; transform: translateY(-2px); }
}
@media (prefers-reduced-motion: reduce) {
  .phase-dots i { animation: none; opacity: .7; }
}

.err {
  margin-top: 6px;
  font-size: 12.5px;
  color: var(--alert);
  white-space: pre-wrap;
}

.meta {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 6px;
  font-size: 11px;
  color: var(--dim);
}
.copy {
  margin-left: auto;
  background: transparent;
  border: none;
  color: var(--dim);
  font-size: 11px;
  cursor: pointer;
  padding: 2px 6px;
  border-radius: 6px;
  font-family: inherit;
}
.copy:hover { color: var(--accent); background: var(--card-hover); }
</style>
