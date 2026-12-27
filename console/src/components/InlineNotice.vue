<template>
  <div class="notice" :class="'is-' + type" role="alert">
    <span class="notice-icon" aria-hidden="true"><AppIcon :name="icon" :size="16" /></span>
    <div class="notice-text">
      <b v-if="title">{{ title }}</b>
      <p v-if="message">{{ message }}</p>
    </div>
    <button v-if="actionText" type="button" class="notice-act" @click="$emit('action')">
      {{ actionText }}
    </button>
    <button v-if="dismissible" type="button" class="notice-x" aria-label="关闭" @click="$emit('close')">
      <AppIcon name="close" :size="13" />
    </button>
  </div>
</template>

<script setup>
import { computed, watch } from 'vue'
import AppIcon from './AppIcon.vue'
import { track, pageKind, inferErrorMeta } from '../analytics.js'

const props = defineProps({
  type: { type: String, default: 'error' },
  title: { type: String, default: '' },
  message: { type: String, default: '' },
  code: { type: String, default: '' },
  actionText: { type: String, default: '' },
  dismissible: { type: Boolean, default: false },
})

defineEmits(['action', 'close'])

const icon = computed(() => {
  if (props.type === 'warn') return 'alert'
  if (props.type === 'info') return 'info'
  return 'alert'
})

let lastSig = ''
watch(
  [() => props.type, () => props.title, () => props.message, () => props.code, () => props.actionText],
  ([type, title, message, code, actionText]) => {
    if (type !== 'error' || (!message && !title)) {
      lastSig = ''
      return
    }
    const sig = `${code || ''}|${title || ''}|${message || ''}|${actionText || ''}`
    if (sig === lastSig) return
    lastSig = sig
    try {
      const meta = inferErrorMeta(message || title, code)
      track('ui_error', {
        error_code: meta.error_code,
        category: meta.category,
        ui_state: 'inline',
        screen: typeof location !== 'undefined'
          ? pageKind(location.hash ? location.hash.replace(/^#/, '') : location.pathname)
          : 'other',
        retryable: !!actionText,
        action: actionText ? 'retry' : undefined,
      })
    } catch { /* 统计失败不影响错误提示 */ }
  },
  { immediate: true }
)
</script>

<style scoped>
.notice {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 11px 12px;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: rgb(var(--ink) / 0.025);
}
.notice.is-error {
  border-color: var(--bad-line);
  background: var(--bad-soft);
}
.notice.is-warn {
  border-color: var(--warn-line);
  background: var(--warn-soft);
}
.notice.is-info {
  border-color: var(--accent-line);
  background: var(--accent-fill);
}
.notice-icon {
  flex: none;
  margin-top: 1px;
  color: var(--fg-dim);
}
.notice.is-error .notice-icon { color: var(--bad); }
.notice.is-warn .notice-icon { color: var(--warn); }
.notice.is-info .notice-icon { color: var(--accent); }
.notice-text {
  flex: 1;
  min-width: 0;
  font-size: 12px;
  line-height: 1.55;
  color: var(--fg-muted);
}
.notice-text b {
  display: block;
  margin-bottom: 2px;
  font-size: 12.5px;
  font-weight: 600;
  color: var(--fg);
}
.notice-text p {
  margin: 0;
  overflow-wrap: anywhere;
  white-space: pre-wrap;
}
.notice-act {
  flex: none;
  height: 26px;
  padding: 0 9px;
  border: 1px solid var(--border-strong);
  border-radius: 6px;
  background: transparent;
  color: var(--fg-muted);
  font-size: 11px;
}
.notice-act:hover { color: var(--fg); background: var(--bg-hover); }
.notice-x {
  flex: none;
  width: 24px;
  height: 24px;
  display: grid;
  place-items: center;
  border: 0;
  border-radius: 5px;
  background: transparent;
  color: var(--fg-faint);
}
.notice-x:hover { color: var(--fg); background: var(--bg-hover); }

@media (max-width: 640px) {
  .notice { flex-wrap: wrap; }
  .notice-act { margin-left: 26px; }
}
</style>
