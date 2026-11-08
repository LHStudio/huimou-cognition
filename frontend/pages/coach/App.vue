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

// 主题切换按钮（.theme-btn[data-theme-toggle]）的行为由构建期注入的中央
// THEME_SCRIPT 统一处理（翻 html[data-theme] / localStorage 'hm-theme' /
// setMeta 同步 theme-color / 不广播 document 'hm-theme' 事件）；页面只挂按钮本体。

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
      <button class="theme-btn" type="button" data-theme-toggle title="切换浅色 / 深色模式" aria-label="切换浅色 / 深色模式"><svg class="i-sun" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true"><circle cx="12" cy="12" r="4"/><path d="M12 2.5v2M12 19.5v2M2.5 12h2M19.5 12h2M5.1 5.1l1.4 1.4M17.5 17.5l1.4 1.4M18.9 5.1l-1.4 1.4M6.5 17.5l-1.4 1.4"/></svg><svg class="i-moon" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M20.7 13.4A8.5 8.5 0 0 1 10.6 3.3 8.5 8.5 0 1 0 20.7 13.4Z"/></svg></button>
      <a class="btn ghost sm" href="/">返回仪表盘</a>
      <button class="btn ghost sm" :disabled="store.sending" @click="store.resetThread()">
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
    <div v-if="toastVisible" class="toast pill" role="status">{{ store.toast }}</div>
  </Transition>
</template>

<style scoped>
/* 顶栏骨架（.topbar/.brand/.logo/.brand-text/.top-right）由全站 pages.css 统一提供，
   页面只保留 coach 独有部件的附加样式 */
.engine-badge { flex: 0 0 auto; }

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
  .layout { padding: 12px 12px 24px; }
}
</style>
