<script setup>
// 消息流容器：自动滚底 + 上滚 80px 停止跟随 + 「↓ 新回复」按钮
import { nextTick, onMounted, ref, watch } from 'vue'
import ChatMessage from './ChatMessage.vue'
import { useCoachStore } from '../store/coach'

const store = useCoachStore()
const box = ref(null)
const follow = ref(true)   // 是否跟随滚底
const showJump = ref(false)

function onScroll() {
  const el = box.value
  if (!el) return
  const dist = el.scrollHeight - el.scrollTop - el.clientHeight
  if (dist > 80) {
    follow.value = false
    showJump.value = true
  } else {
    follow.value = true
    showJump.value = false
  }
}

async function scrollBottom(force = false) {
  if (force) {
    follow.value = true
    showJump.value = false
  }
  if (!follow.value) return
  await nextTick()
  const el = box.value
  if (el) el.scrollTop = el.scrollHeight
}

// 消息条数／最后一条消息文本长度变化时尝试滚底（流式 flush 每帧一次）
watch(
  () => {
    const list = store.messages
    const last = list[list.length - 1]
    return `${list.length}|${last ? last.text.length : 0}`
  },
  () => scrollBottom()
)
onMounted(() => scrollBottom())
</script>

<template>
  <section class="chat-panel card">
    <div ref="box" class="chat-scroll" role="log" aria-live="polite" @scroll="onScroll">
      <div v-if="!store.messages.length" class="empty">
        <div class="empty-ico">🧭</div>
        <h2>把学习上的事直接问 AI 教练</h2>
        <p>比如「我为什么这段时间分心？」「和上周比怎么样？」「如何改进？」</p>
        <p class="empty-tip">智能体模式下教练会主动调用工具查实时分数、预警与错题本。</p>
      </div>

      <ChatMessage
        v-for="msg in store.messages"
        :key="msg.id"
        :msg="msg"
      />
    </div>

    <Transition name="jump">
      <button v-show="showJump" class="jump" @click="scrollBottom(true)">↓ 新回复</button>
    </Transition>
  </section>
</template>

<style scoped>
.chat-panel {
  position: relative;
  display: flex;
  flex: 1 1 auto;
  min-height: 340px;
  overflow: hidden;
}
.chat-scroll {
  flex: 1 1 auto;
  overflow-y: auto;
  padding: 18px 18px 24px;
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.empty {
  margin: auto;
  text-align: center;
  color: var(--muted);
  padding: 30px 16px;
}
.empty-ico { font-size: 34px; margin-bottom: 8px; }
.empty h2 {
  margin: 0 0 8px;
  font-size: 16px;
  color: var(--text);
  font-weight: 600;
}
.empty p { margin: 4px 0; font-size: 13px; }
.empty-tip { color: var(--dim); font-size: 12px !important; }

.jump {
  position: absolute;
  right: 18px;
  bottom: 16px;
  padding: 7px 14px;
  font-size: 12.5px;
  border-radius:var(--r-pill);
  background: var(--accent-grad);
  border: none;
  color: var(--on-accent);
  font-weight: 700;
  cursor: pointer;
  box-shadow: var(--shadow);
  z-index: 5;
}
.jump:hover { filter: brightness(1.08); }
.jump-enter-active, .jump-leave-active { transition: opacity .15s, transform .15s; }
.jump-enter-from, .jump-leave-to { opacity: 0; transform: translateY(8px); }
</style>
