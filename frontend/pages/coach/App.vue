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
  <!-- 顶栏由 index.html 的 TOPBAR 占位注入（全站导航/主题切换/版本号，
       与其余 13 页一致）；这里只保留 coach 专属的第二行工具条 -->
  <div class="coach-toolbar">
    <span class="badge engine-badge" :class="engineBadge.cls">
      <i class="dot"></i>{{ engineBadge.text }}
    </span>
    <span class="coach-toolbar-title">AI 学习教练工作台</span>
    <span class="coach-toolbar-spacer"></span>
    <a class="btn ghost sm" href="/">返回仪表盘</a>
    <button class="btn ghost sm" :disabled="store.sending" @click="store.resetThread()">
      清空对话
    </button>
  </div>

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
.coach-toolbar {
  display: flex; align-items: center; gap: var(--sp-2); flex-wrap: wrap;
  max-width: 1480px; margin: 0 auto; padding: 10px 22px 0;
}
.coach-toolbar-title { color: var(--text); font-size: 13px; font-weight: 650; }
.coach-toolbar-spacer { flex: 1 1 auto; }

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
  .coach-toolbar { padding: 8px 12px 0; gap: 6px; }
  .coach-toolbar-title { display: none; }
}
</style>
