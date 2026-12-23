<template>
  <!-- @ 执行体面板(2026-12-21): 输入 @ 后弹出的候选框。只做展示/点选;
       键盘导航(↑↓/Enter/Tab/Esc)由宿主输入框的 keydown 处理。 -->
  <div class="at-panel" role="listbox" aria-label="选择执行体">
    <div class="at-head">
      选择执行体 <span class="at-hint">↑↓ 选择 · Enter/Tab 选定 · Esc 关闭</span>
    </div>
    <button v-for="(a, i) in items" :key="a.value" type="button"
            class="at-item" :class="{ on: i === selected }" role="option"
            :aria-selected="i === selected"
            @mousedown.prevent="$emit('pick', a)"
            @mouseenter="$emit('hover', i)">
      <span class="at-at" aria-hidden="true">@</span>
      <span class="at-name">{{ a.label }}</span>
      <span v-if="a.recent" class="at-recent">最近</span>
      <span v-if="a.state" class="at-state" :class="'is-' + a.state">
        <i class="at-state-dot" aria-hidden="true"></i>{{ a.state === 'online' ? '在线' : '离线' }}
      </span>
      <span class="at-desc">{{ a.desc || '' }}</span>
      <span class="at-id">{{ a.value }}</span>
    </button>
  </div>
</template>

<script setup>
defineProps({
  items: { type: Array, default: () => [] },
  selected: { type: Number, default: 0 }
})
defineEmits(['pick', 'hover'])
</script>

<style scoped>
.at-panel {
  margin: 2px 0 6px;
  border: 1px solid var(--border);
  border-radius: var(--r, 10px);
  background: var(--bg-elev);
  box-shadow: var(--shadow-panel);
  max-height: 264px;
  overflow: auto;
  padding: 4px;
}
.at-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  padding: 5px 8px 7px;
  font-size: 11.5px;
  letter-spacing: .04em;
  color: var(--fg-faint);
  border-bottom: 1px solid var(--border-faint);
}
.at-hint { font-size: 11px; color: var(--fg-faint); }
.at-item {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  padding: 7px 9px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--fg);
  text-align: left;
  font: inherit;
  font-size: 13px;
  cursor: pointer;
}
.at-item.on, .at-item:hover { background: var(--accent-fill); }
.at-at { flex: none; color: var(--accent); font-weight: 650; }
.at-name { flex: none; font-weight: 600; }
.at-recent {
  flex: none;
  padding: 1px 5px;
  border-radius: 4px;
  border: 1px solid var(--accent-line, var(--border));
  background: var(--accent-fill);
  color: var(--accent);
  font-size: 9.5px;
  line-height: 1.5;
}
.at-state {
  flex: none;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 1px 6px;
  border-radius: 99px;
  border: 1px solid var(--border-faint);
  background: var(--bg);
  color: var(--fg-muted);
  font-size: 10px;
  line-height: 1.5;
  white-space: nowrap;
}
.at-state-dot {
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: currentColor;
  flex: none;
}
.at-state.is-online {
  color: var(--ok);
  border-color: color-mix(in srgb, var(--ok) 40%, transparent);
  background: var(--ok-soft, transparent);
}
.at-state.is-offline { color: var(--fg-muted); }
.at-desc {
  flex: 1 1 auto;
  min-width: 0;
  color: var(--fg-muted);
  font-size: 11.5px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.at-id {
  flex: none;
  font-family: var(--mono, ui-monospace, Consolas, monospace);
  font-size: 10.5px;
  color: var(--fg-faint);
}
</style>
