<script setup>
// 工具签章：名称 + ok/失败 + 耗时，hover 展开参数与摘要
defineProps({
  tools: { type: Array, required: true }
})

// 参数串做紧凑化并截断，防止超长
function fmtArgs(args) {
  try {
    const s = JSON.stringify(args ?? {}, null, 1)
    const flat = s.replace(/\s+/g, ' ').replace(/: |\{$|\}$/g, (m) => m)
    return flat.length > 400 ? flat.slice(0, 400) + '…' : flat
  } catch {
    return ''
  }
}
</script>

<template>
  <div class="tool-row">
    <div
      v-for="(t, i) in tools"
      :key="i"
      class="tool-chip"
      :class="t.ok === false ? 'fail' : 'ok'"
      tabindex="0"
    >
      <i class="tool-dot"></i>
      <span class="tool-name">{{ t.name || '工具' }}</span>
      <span v-if="t.ms != null" class="tool-ms">{{ t.ms }}ms</span>

      <div class="tool-card" role="tooltip">
        <div class="tool-card-head">
          <b>{{ t.name || '工具' }}</b>
          <span :class="t.ok === false ? 'fail' : 'ok'">{{ t.ok === false ? '失败' : '成功' }}</span>
          <span v-if="t.ms != null">耗时 {{ t.ms }}ms</span>
        </div>
        <div v-if="t.brief" class="tool-brief">{{ t.brief }}</div>
        <div v-if="fmtArgs(t.args)" class="tool-args">{{ fmtArgs(t.args) }}</div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.tool-row {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 6px;
}
.tool-chip {
  position: relative;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 11px;
  padding: 3px 9px;
  border-radius:var(--r-pill);
  background: var(--card-hover);
  border: 1px solid var(--line-soft);
  color: var(--muted);
  cursor: default;
  max-width: 260px;
}
.tool-chip.ok .tool-dot { background: var(--ok); }
.tool-chip.fail .tool-dot { background: var(--alert); }
.tool-dot {
  width: 6px; height: 6px;
  border-radius: 50%;
  flex: 0 0 auto;
}
.tool-name {
  color: var(--text);
  font-family: var(--mono);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.tool-ms { color: var(--dim); flex: 0 0 auto; }

/* 悬浮卡：默认折叠，hover/聚焦展开 */
.tool-card {
  display: none;
  position: absolute;
  top: calc(100% + 8px);
  left: 0;
  z-index: 20;
  width: max-content;
  max-width: 340px;
  padding: 9px 11px;
  border-radius: var(--radius-sm);
  background: var(--card);
  border: 1px solid var(--line);
  box-shadow: var(--shadow);
  font-size: 12px;
  color: var(--text);
  line-height: 1.6;
  text-align: left;
}
.tool-chip:hover .tool-card,
.tool-chip:focus-visible .tool-card { display: block; }
.tool-card-head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 4px;
}
.tool-card-head span.ok { color: var(--ok); }
.tool-card-head span.fail { color: var(--alert); }
.tool-card-head span:last-child { color: var(--dim); }
.tool-brief { color: var(--muted); white-space: normal; }
.tool-args {
  margin-top: 4px;
  font-family: var(--mono);
  font-size: 11px;
  color: var(--dim);
  word-break: break-all;
  white-space: normal;
}
</style>
