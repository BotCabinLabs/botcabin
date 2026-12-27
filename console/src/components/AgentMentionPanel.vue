<template>
  <!-- @ 执行体面板(2026-12-21): 输入 @ 后弹出的候选框。只做展示/点选;
       键盘导航(↑↓/Enter/Tab/Esc)由宿主输入框的 keydown 处理。 -->
  <div class="at-panel" :class="{ down }" :style="{ maxHeight: maxHeight + 'px' }"
       role="listbox" aria-label="选择执行体">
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
  selected: { type: Number, default: 0 },
  down: { type: Boolean, default: false },
  maxHeight: { type: Number, default: 300 }
})
defineEmits(['pick', 'hover'])
</script>

<style scoped>
/* 与 MenuPicker / 斜杠命令同一套浮层：输入框上方，不挤压页面布局 */
.at-panel {
  position: absolute;
  left: 0;
  right: 0;
  bottom: calc(100% + 8px);
  z-index: 60;
  margin: 0;
  border: 1px solid var(--border-strong);
  border-radius: 12px;
  background: var(--bg-card);
  box-shadow: var(--shadow-pop);
  max-height: min(300px, calc(100vh - 24px));
  overflow: auto;
  padding: 5px;
}
.at-panel.down { top: calc(100% + 8px); bottom: auto; }
.at-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  padding: 5px 8px 6px;
  font-size: 10.5px;
  font-weight: 600;
  letter-spacing: .02em;
  color: var(--fg-faint);
  border-bottom: 1px solid var(--border-faint);
  margin-bottom: 2px;
}
.at-hint { font-size: 10px; font-weight: 400; color: var(--fg-faint); }
.at-item {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  padding: 7px 8px;
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: var(--fg);
  text-align: left;
  font: inherit;
  font-size: 12.5px;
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
