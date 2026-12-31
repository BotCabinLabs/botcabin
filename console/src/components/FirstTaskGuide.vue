<template>
  <section
    v-if="g"
    class="ftg"
    :class="{ 'ftg--compact': compact }"
    role="note"
    aria-label="下一步怎么做"
    data-testid="first-task-guide"
    :data-firstaid-kind="g.kind"
    :data-firstaid-code="g.code || ''"
  >
    <div class="ftg-head">
      <span class="ftg-icon" aria-hidden="true"><AppIcon :name="icon" :size="14" /></span>
      <b class="ftg-title">{{ g.title }}</b>
    </div>
    <p class="ftg-reason">{{ g.reason }}</p>
    <ol v-if="g.steps && g.steps.length" class="ftg-steps">
      <li v-for="(s, i) in g.steps" :key="i">{{ s }}</li>
    </ol>
    <div v-if="showActions && g.actionText" class="ftg-actions">
      <router-link v-if="g.kind === 'first-task'" to="/home" class="ftg-btn ftg-btn--primary">
        {{ g.actionText }}
      </router-link>
      <button v-else type="button" class="ftg-btn ftg-btn--primary"
              @click="$emit('action', g.kind)">
        {{ g.actionText }}
      </button>
      <button v-if="secondary.kind" type="button" class="ftg-btn"
              @click="$emit('action', secondary.kind, { secondary: true })">
        {{ secondary.label }}
      </button>
    </div>
  </section>
</template>

<script setup>
import { computed } from 'vue'
import AppIcon from './AppIcon.vue'
import { firstAid } from '../utils/firstAid.js'

const props = defineProps({
  task: { type: Object, default: null },
  error: { type: Object, default: null },
  guidance: { type: Object, default: null },
  compact: { type: Boolean, default: false },
  showActions: { type: Boolean, default: true },
})

defineEmits(['action'])

const g = computed(() => {
  if (props.guidance) return props.guidance
  return firstAid(props.task || props.error)
})

const icon = computed(() => (g.value && g.value.kind === 'first-task') ? 'spark' : 'info')

// 次按钮：主操作不是「复制诊断」时给一个诊断兜底；主操作就是诊断时给「重试」。
const secondary = computed(() => {
  if (!g.value) return { kind: '', label: '' }
  if (g.value.kind === 'copy-diag') return { kind: 'retry', label: '重试' }
  if (g.value.kind === 'first-task') return { kind: '', label: '' }
  return { kind: 'copy-diag', label: '复制诊断' }
})
</script>

<style scoped>
.ftg {
  margin-top: 8px;
  padding: 9px 11px;
  border: 1px solid var(--border-faint);
  border-left: 3px solid var(--accent);
  border-radius: var(--r);
  background: var(--bg-elev);
  font-size: 11.5px;
  line-height: 1.55;
  color: var(--fg-muted);
}
.ftg--compact {
  margin-top: 7px;
  padding: 7px 10px;
  border-left: 2px solid var(--accent);
}
.ftg-head {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}
.ftg-icon {
  flex: none;
  color: var(--accent);
}
.ftg-title {
  font-size: 12px;
  font-weight: 600;
  color: var(--fg);
}
.ftg-reason {
  margin: 4px 0 0;
  color: var(--fg-muted);
  overflow-wrap: anywhere;
}
.ftg-steps {
  margin: 6px 0 0;
  padding-left: 18px;
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.ftg-steps li {
  overflow-wrap: anywhere;
}
.ftg-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 8px;
}
.ftg-btn {
  display: inline-flex;
  align-items: center;
  min-height: 24px;
  padding: 0 10px;
  border: 1px solid var(--border);
  border-radius: 7px;
  background: transparent;
  color: var(--fg-muted);
  font: inherit;
  font-size: 11px;
  text-decoration: none;
  cursor: pointer;
}
.ftg-btn:hover { color: var(--fg); background: var(--bg-hover); }
.ftg-btn--primary {
  border-color: var(--accent-line);
  background: var(--accent-soft);
  color: var(--accent);
  font-weight: 600;
}
.ftg-btn--primary:hover { color: var(--accent); background: var(--accent-fill); }
</style>
