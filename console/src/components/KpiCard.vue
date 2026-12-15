<template>
  <div class="stat">
    <div class="stat-top">
      <span class="stat-lbl">
        <span v-if="icon" class="ic"><AppIcon :name="icon" :size="12" /></span>
        {{ label }}
      </span>
      <span v-if="badge" class="stat-badge">{{ badge }}</span>
    </div>
    <div class="stat-val" :class="tone">
      {{ value }}<span v-if="unit" class="unit">{{ unit }}</span>
    </div>
    <div v-if="hint" class="stat-hint">{{ hint }}</div>
  </div>
</template>

<script setup>
import AppIcon from './AppIcon.vue'

// 统计格:一条外框内的四分之一,数字不按语义乱上色,只有健康度允许 ok/警告色
defineProps({
  label: { type: String, required: true },
  value: { type: [String, Number], default: '—' },
  unit: { type: String, default: '' },
  hint: { type: String, default: '' },
  badge: { type: String, default: '' },
  icon: { type: String, default: '' },
  tone: { type: String, default: '' } // '' | 'is-ok' | 'is-warn'
})
</script>

<style scoped>
.stat-badge {
  font-family: var(--mono);
  font-size: 8.5px;
  letter-spacing: 0.08em;
  color: var(--fg-faint);
  border: 1px solid var(--border-faint);
  border-radius: 3px;
  padding: 1px 4px;
  white-space: nowrap;
}
.stat-val.is-warn {
  color: var(--warn);
}
</style>
