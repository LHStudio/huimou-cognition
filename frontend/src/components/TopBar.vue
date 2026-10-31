<script setup>
// 统一顶栏：品牌 + 一级导航（对应后端页面路由），浅色主题。
defineProps({
  active: { type: String, default: '' },
  title: { type: String, default: '' },
  hideNav: { type: Boolean, default: false }
})

const nav = [
  { href: '/', key: 'dashboard', label: '仪表盘' },
  { href: '/coach', key: 'coach', label: '教练' },
  { href: '/evaluation', key: 'evaluation', label: '评价' },
  { href: '/weekly', key: 'weekly', label: '周报' },
  { href: '/reports', key: 'reports', label: '报告' },
  { href: '/analytics', key: 'analytics', label: '统计' },
  { href: '/model', key: 'model', label: '模型' },
  { href: '/group', key: 'group', label: '小组' },
  { href: '/classroom', key: 'classroom', label: '课堂' },
  { href: '/settings', key: 'settings', label: '设置' },
  { href: '/about', key: 'about', label: '关于' }
]
</script>

<template>
  <header class="topbar">
    <a class="brand" href="/"><span class="logo">◉</span>慧眸认知</a>
    <nav v-if="!hideNav" class="links">
      <a v-for="n in nav" :key="n.key" :href="n.href"
         :class="{ on: active === n.key }">{{ n.label }}</a>
    </nav>
    <div class="spacer" />
    <strong v-if="title" class="title">{{ title }}</strong>
  </header>
</template>

<style scoped>
.topbar {
  display: flex;
  align-items: center;
  gap: 18px;
  padding: 10px 22px;
  background: #fff;
  border-bottom: 1px solid var(--hm-line, #e6e8ef);
  position: sticky;
  top: 0;
  z-index: 20;
}
.brand {
  font-weight: 700;
  color: var(--hm-ink, #1c2333);
  text-decoration: none;
  display: flex;
  align-items: center;
  gap: 8px;
}
.logo { color: var(--hm-primary, #3b82f6); }
.links { display: flex; gap: 4px; flex-wrap: wrap; }
.links a {
  padding: 5px 10px;
  border-radius: 8px;
  color: var(--hm-ink-2, #5b6478);
  text-decoration: none;
  font-size: 13px;
}
.links a:hover { background: var(--hm-bg-2, #f2f4fa); }
.links a.on { background: var(--hm-primary-soft, #eaf1ff); color: var(--hm-primary, #3b82f6); font-weight: 600; }
.spacer { flex: 1; }
.title { color: var(--hm-ink-2, #5b6478); font-size: 13px; }
</style>
