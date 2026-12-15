<template>
  <ActionDialog />
  <Teleport to="body">
    <div class="toast-host" aria-live="polite" aria-atomic="false">
      <TransitionGroup name="toast">
        <div
          v-for="t in feedback.toasts"
          :key="t.id"
          class="toast"
          :class="'is-' + t.type"
          role="status"
        >
          <span class="toast-icon" aria-hidden="true">
            <AppIcon :name="t.type === 'success' ? 'check' : ((t.type === 'warn' || t.type === 'error') ? 'alert' : 'info')" :size="15" />
          </span>
          <span class="toast-msg">{{ t.message }}</span>
          <button v-if="t.action" type="button" class="toast-act"
                  @click.stop="runAction(t)">{{ t.action.label || '查看' }}</button>
        </div>
      </TransitionGroup>
    </div>
  </Teleport>
</template>

<script setup>
import ActionDialog from './ActionDialog.vue'
import AppIcon from './AppIcon.vue'
import { feedback, dismissToast } from '../feedback.js'

function runAction(t) {
  try {
    if (t.action && typeof t.action.onClick === 'function') t.action.onClick()
  } finally {
    dismissToast(t.id)
  }
}
</script>

<style scoped>
.toast-host {
  position: fixed;
  top: 54px;
  right: 18px;
  z-index: 1050;
  width: min(380px, calc(100vw - 36px));
  display: flex;
  flex-direction: column;
  gap: 8px;
  pointer-events: none;
}

.toast {
  display: flex;
  align-items: flex-start;
  gap: 9px;
  padding: 10px 12px;
  border: 1px solid var(--border-strong);
  border-radius: 10px;
  background: color-mix(in srgb, var(--bg-card) 94%, transparent);
  box-shadow: var(--shadow-pop);
  -webkit-backdrop-filter: blur(12px);
  backdrop-filter: blur(12px);
  color: var(--fg-muted);
  font-size: 12px;
  line-height: 1.55;
  pointer-events: auto;
}

.toast.is-success { border-color: oklch(67% 0.055 155 / 0.36); }
.toast.is-warn { border-color: oklch(76% 0.15 75 / 0.36); }
.toast.is-error { border-color: oklch(63% 0.2 25 / 0.36); }

.toast-icon {
  flex: none;
  margin-top: 1px;
  color: var(--accent);
}
.toast.is-success .toast-icon { color: var(--ok); }
.toast.is-warn .toast-icon { color: var(--warn); }
.toast.is-error .toast-icon { color: var(--bad); }

.toast-msg {
  min-width: 0;
  overflow-wrap: anywhere;
}

.toast-act {
  flex: none;
  margin-left: 4px;
  padding: 3px 9px;
  border: 1px solid currentColor;
  border-radius: 6px;
  background: transparent;
  color: inherit;
  font: inherit;
  font-size: 11px;
  cursor: pointer;
  opacity: .85;
}
.toast-act:hover { opacity: 1; }

.toast-enter-active,
.toast-leave-active {
  transition: opacity 0.16s var(--ease), transform 0.16s var(--ease);
}
.toast-enter-from,
.toast-leave-to {
  opacity: 0;
  transform: translateY(-6px);
}

@media (max-width: 640px) {
  .toast-host {
    top: auto;
    bottom: 14px;
    right: 14px;
    left: 14px;
    width: auto;
  }
}
</style>
