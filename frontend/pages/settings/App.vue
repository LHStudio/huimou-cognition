<script setup>
import { onMounted } from 'vue'

// server 端不再注入开关初始态；此处按 /api/settings 纠正 UI（与保存逻辑一致）
onMounted(async () => {
  const r = await fetch('/api/settings').then((x) => x.json()).catch(() => null)
  if (!r) return
  // 后端返回 {ok, settings:{...}}，需下钻一层；兼容直出平铺结构
  const s = r.settings || r
  const sync = (id, key) => {
    const el = document.getElementById(id)
    if (!el) return
    el.checked = !!s[key]
    // 内联脚本 renderFloating 是全局函数；同步勾选态时一并刷新状态文案
    if (id === 'floatingWidget' && typeof window.renderFloating === 'function') {
      window.renderFloating(!!s[key])
    }
  }
  sync('demoPanel', 'demo_panel')
  sync('floatingWidget', 'floating')
  const llmUrl = document.getElementById('llmUrl')
  const llmModel = document.getElementById('llmModel')
  if (llmUrl) llmUrl.value = s.llm_base_url || ''
  if (llmModel) llmModel.value = s.llm_model || ''
})
</script>

<template>
  <div class="hm-vue-host" aria-hidden="true"></div>
</template>
