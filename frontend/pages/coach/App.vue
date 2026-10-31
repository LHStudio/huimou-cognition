<script setup>
// 根布局：顶栏 + 左聊天 / 右栏仪表；窄屏单列堆叠
import { computed, defineAsyncComponent, onMounted, ref, watch } from 'vue'
import ChatThread from '../../src/components/ChatThread.vue'
import Composer from '../../src/components/Composer.vue'
import LiveStrip from '../../src/components/LiveStrip.vue'
import SuggestionChips from '../../src/components/SuggestionChips.vue'
// 计划板拆独立 chunk：代码分割，聊收藏时不随主包加载
const PlanBoard = defineAsyncComponent(() => import('../../src/components/PlanBoard.vue'))
import { useCoachStore } from '../../src/store/coach'

const store = useCoachStore()
onMounted(() => store.init())

// 品牌资源用运行时绑定：绝对路径指向主站 static/img，不参与 vite 资产解析
const LOGO_URL = '/static/img/logo.svg'

// 引擎徽章文案
const engineBadge = computed(() => {
  const s = store.status
  if (!s) return { text: '连接中…', cls: 'dim' }
  return s.engine === 'llm'
    ? { text: `云端 · ${s.model || '大模型'}`, cls: 'llm' }
    : { text: '离线规则引擎', cls: 'offline' }
})

// toast 显示 3.2s 自动消失（内容变化时重置）
const toastVisible = ref(false)
let toastTimer = 0
watch(() => store.toastAt, () => {
  if (!store.toast) return
  toastVisible.value = true
  clearTimeout(toastTimer)
  toastTimer = setTimeout(() => { toastVisible.value = false }, 3200)
})
</script>

<template>
  <header class="topbar">
    <div class="brand">
      <a class="logo" href="/" aria-label="回到仪表盘">
        <img :src="LOGO_URL" alt="慧眸认知" width="44" height="44">
      </a>
      <div class="brand-text">
        <h1>AI 学习教练工作台</h1>
        <p>慧眸认知 · 多模态学习状态感知系统</p>
      </div>
      <span class="badge engine-badge" :class="engineBadge.cls">
        <i class="dot"></i>{{ engineBadge.text }}
      </span>
    </div>
    <div class="top-right">
      <a class="btn ghost small" href="/">返回仪表盘</a>
      <button class="btn ghost small" :disabled="store.sending" @click="store.resetThread()">
        清空对话
      </button>
    </div>
  </header>

  <main class="layout">
    <section class="col-chat">
      <ChatThread />
      <Composer />
    </section>

    <aside class="col-side">
      <LiveStrip />
      <PlanBoard />
      <SuggestionChips />
      <div class="card note">
        <b>使用说明</b>
        <ul>
          <li>直接点名要什么：「给我开一个 25 分钟番茄钟」「查一下错题本」。</li>
          <li>智能体模式下教练会自带工具取数（实时分数、预警、模型卡片等）。</li>
          <li>未配置云端模型时自动切换离线规则引擎，回答质量略有差异。</li>
          <li>快捷键：<code>/</code> 或 <code>i</code> 聚焦输入框，<code>Esc</code> 中断回复。</li>
        </ul>
      </div>
    </aside>
  </main>

  <Transition name="toast">
    <div v-if="toastVisible" class="toast" role="status">{{ store.toast }}</div>
  </Transition>
</template>

<style scoped>
.topbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px 16px;
  padding: 10px 22px;
  border-bottom: 1px solid var(--line-soft);
  background: rgba(9, 9, 11, 0.88);
  backdrop-filter: blur(14px);
  position: sticky;
  top: 0;
  z-index: 40;
}
.brand {
  display: flex;
  align-items: center;
  gap: 12px;
  min-width: 0;
}
.logo {
  width: 42px;
  height: 42px;
  display: grid;
  place-items: center;
  border-radius: 12px;
  overflow: hidden;
  background: var(--accent-grad);
  flex: 0 0 auto;
}
.logo img { display: block; width: 100%; height: 100%; }
.brand-text h1 {
  margin: 0;
  font-size: 17px;
  font-weight: 700;
  letter-spacing: 0.4px;
  color: var(--text);
  white-space: nowrap;
}
.brand-text p {
  margin: 2px 0 0;
  font-size: 11px;
  color: var(--dim);
  white-space: nowrap;
}
.engine-badge { flex: 0 0 auto; }
.top-right {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.layout {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 344px;
  gap: 16px;
  padding: 18px 22px 30px;
  align-items: start;
  max-width: 1480px;
  margin: 0 auto;
}
.col-chat {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-width: 0;
  min-height: calc(100vh - 150px);
}
.col-side {
  display: flex;
  flex-direction: column;
  gap: 14px;
  min-width: 0;
}

.note {
  padding: 14px 16px;
  font-size: 12.5px;
  color: var(--muted);
  line-height: 1.7;
}
.note b { color: var(--text); display: block; margin-bottom: 6px; }
.note ul { margin: 0; padding-left: 18px; }
.note code {
  font-family: var(--mono);
  font-size: 11px;
  background: var(--card-hover);
  border: 1px solid var(--line-soft);
  border-radius: 5px;
  padding: 1px 5px;
}

/* 窄屏：右栏内容并入单列 */
@media (max-width: 959px) {
  .layout { grid-template-columns: minmax(0, 1fr); }
  .col-chat { min-height: 60vh; }
}
@media (max-width: 760px) {
  .topbar { padding: 8px 12px; }
  .brand-text p { display: none; }
  .layout { padding: 12px 12px 24px; }
}
</style>
