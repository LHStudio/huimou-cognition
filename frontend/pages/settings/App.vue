<script setup>
import { onMounted } from 'vue'

// server 端不再注入开关初始态；此处按 /api/settings 纠正 UI（与保存逻辑一致）
onMounted(async () => {
  const r = await fetch('/api/settings').then((x) => x.json()).catch(() => null)
  if (!r) return
  const sync = (id, key) => {
    const el = document.getElementById(id)
    if (el) el.checked = !!r[key]
  }
  sync('demoPanel', 'demo_panel')
  sync('floatingWidget', 'floating')
  const llmUrl = document.getElementById('llmUrl')
  const llmModel = document.getElementById('llmModel')
  if (llmUrl) llmUrl.value = r.llm_base_url || ''
  if (llmModel) llmModel.value = r.llm_model || ''
})
</script>

<template>
  <div class="hm-vue-host" aria-hidden="true"></div>
</template>
