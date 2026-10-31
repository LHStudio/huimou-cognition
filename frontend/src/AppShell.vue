<script setup>
// MPA 页面通用壳：顶栏 + 内容槽（浅色简洁风）。
import TopBar from './components/TopBar.vue'

defineProps({
  active: { type: String, default: '' },
  title: { type: String, default: '' },
  hideNav: { type: Boolean, default: false }
})
</script>

<template>
  <TopBar :active="active" :title="title" :hide-nav="hideNav" />
  <main class="page">
    <slot />
  </main>
</template>

<style scoped>
.page {
  padding: 22px;
  max-width: 1200px;
  margin: 0 auto;
}
</style>
