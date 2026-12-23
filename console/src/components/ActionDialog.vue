<template>
  <Teleport to="body">
    <div v-if="dialog" class="fb-backdrop" @click.self="close">
      <section
        ref="panel"
        class="fb-dialog"
        role="alertdialog"
        aria-modal="true"
        aria-labelledby="fb-dialog-title"
        aria-describedby="fb-dialog-message"
      >
        <header class="fb-head">
          <span class="fb-badge" :class="{ warn: isConfirm }" aria-hidden="true"><AppIcon name="alert" :size="18" /></span>
          <div class="fb-title-wrap">
            <span class="fb-eyebrow">{{ isConfirm ? 'CONFIRM' : 'ACTION FAILED' }}</span>
            <h2 id="fb-dialog-title" class="fb-title">{{ dialog.title }}</h2>
          </div>
          <button type="button" class="fb-x" aria-label="关闭" @click="close">
            <AppIcon name="close" :size="15" />
          </button>
        </header>

        <div class="fb-body">
          <p id="fb-dialog-message" class="fb-message">{{ dialog.message }}</p>
          <details v-if="dialog.details" class="fb-details">
            <summary>{{ isConfirm ? '查看详情' : '技术详情' }}</summary>
            <pre>{{ dialog.details }}</pre>
          </details>
        </div>

        <footer class="fb-actions">
          <template v-if="isConfirm">
            <button type="button" class="fb-btn safe" @click="close">{{ dialog.cancelLabel || '取消' }}</button>
            <button type="button" class="fb-btn danger" @click="confirm">{{ dialog.confirmLabel || '确认执行' }}</button>
          </template>
          <template v-else>
            <button v-if="dialog.retry" type="button" class="fb-btn primary" :disabled="busy" @click="retry">
              {{ busy ? '重试中…' : dialog.retryLabel }}
            </button>
            <button type="button" class="fb-btn" @click="copy">
              {{ copied ? '已复制' : '复制详情' }}
            </button>
            <button type="button" class="fb-btn ghost" @click="close">关闭</button>
          </template>
        </footer>
      </section>
    </div>
  </Teleport>
</template>

<script setup>
import { computed, nextTick, onUnmounted, ref, watch } from 'vue'
import AppIcon from './AppIcon.vue'
import { closeDialog, feedback } from '../feedback.js'
import { explainError } from '../utils/errors.js'

const dialog = computed(() => feedback.dialog)
const isConfirm = computed(() => !!(dialog.value && dialog.value.kind === 'confirm'))
const panel = ref(null)
const busy = ref(false)
const copied = ref(false)
let lastActive = null

function close() {
  if (busy.value) return
  // confirm 弹窗: 关闭/Esc/点遮罩一律按「取消」回给调用方
  closeDialog(false)
}

function confirm() {
  if (isConfirm.value) closeDialog(true)
}

async function copy() {
  const text = dialog.value && (dialog.value.details || dialog.value.message)
  if (!text) return
  try {
    await Promise.race([
      navigator.clipboard.writeText(text),
      new Promise((_, reject) => setTimeout(() => reject(new Error('clipboard timeout')), 800)),
    ])
  } catch {
    const ta = document.createElement('textarea')
    ta.value = text
    ta.style.position = 'fixed'
    ta.style.left = '-9999px'
    document.body.appendChild(ta)
    ta.select()
    try { document.execCommand('copy') } catch {}
    document.body.removeChild(ta)
  }
  copied.value = true
  setTimeout(() => { copied.value = false }, 1600)
}

async function retry() {
  const fn = dialog.value && dialog.value.retry
  if (!fn || busy.value) return
  busy.value = true
  try {
    await fn()
    closeDialog()
  } catch (e) {
    if (dialog.value) Object.assign(dialog.value, explainError(e, dialog.value.title))
  } finally {
    busy.value = false
  }
}

function onKey(e) {
  if (e.key === 'Escape') {
    e.preventDefault()
    close()
    return
  }
  if (e.key !== 'Tab' || !panel.value) return
  const nodes = Array.from(panel.value.querySelectorAll(
    'button:not([disabled]), [href], summary, input, select, textarea, [tabindex]:not([tabindex="-1"])'
  ))
  if (!nodes.length) return
  const first = nodes[0]
  const last = nodes[nodes.length - 1]
  if (e.shiftKey && document.activeElement === first) {
    e.preventDefault()
    last.focus()
  } else if (!e.shiftKey && document.activeElement === last) {
    e.preventDefault()
    first.focus()
  }
}

watch(dialog, async (d) => {
  if (d) {
    lastActive = document.activeElement
    document.body.style.overflow = 'hidden'
    document.addEventListener('keydown', onKey)
    await nextTick()
    // confirm 弹窗默认聚焦「取消」: Enter/误触不应该直接确认有副作用的操作
    const first = panel.value && panel.value.querySelector(
      isConfirm.value ? '.fb-btn.safe' : '.fb-btn.primary, .fb-btn')
    if (first) first.focus()
  } else {
    document.body.style.overflow = ''
    document.removeEventListener('keydown', onKey)
    if (lastActive && lastActive.focus) lastActive.focus()
    lastActive = null
  }
})

onUnmounted(() => {
  document.body.style.overflow = ''
  document.removeEventListener('keydown', onKey)
})
</script>

<style scoped>
.fb-backdrop {
  position: fixed;
  inset: 0;
  z-index: 1100;
  display: grid;
  place-items: center;
  padding: 24px;
  background: rgb(var(--shade) / 0.62);
  -webkit-backdrop-filter: blur(5px);
  backdrop-filter: blur(5px);
}

.fb-dialog {
  width: min(560px, 100%);
  max-height: min(78vh, 720px);
  display: flex;
  flex-direction: column;
  border: 1px solid var(--border-strong);
  border-radius: var(--r-lg);
  background: var(--bg-card);
  box-shadow: var(--shadow-pop);
  overflow: hidden;
}

.fb-head {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  padding: 18px 20px 14px;
  border-bottom: 1px solid var(--border);
}

.fb-badge {
  width: 34px;
  height: 34px;
  flex: none;
  display: grid;
  place-items: center;
  border-radius: 10px;
  color: var(--bad);
  background: var(--bad-soft);
  border: 1px solid oklch(63% 0.2 25 / 0.2);
}

.fb-title-wrap { min-width: 0; flex: 1; }

.fb-eyebrow {
  display: block;
  margin-bottom: 3px;
  font-family: var(--mono);
  font-size: 9px;
  letter-spacing: 0.16em;
  color: var(--fg-faint);
}

.fb-title {
  margin: 0;
  font-size: 16px;
  line-height: 1.35;
  font-weight: 600;
  letter-spacing: -0.01em;
  color: var(--fg);
}

.fb-x {
  width: 28px;
  height: 28px;
  flex: none;
  display: grid;
  place-items: center;
  border: 1px solid var(--border);
  border-radius: 7px;
  color: var(--fg-dim);
  background: transparent;
}
.fb-x:hover { color: var(--fg); background: var(--bg-hover); }

.fb-body {
  padding: 16px 20px 4px;
  overflow-y: auto;
}

.fb-message {
  margin: 0 0 12px;
  font-size: 13px;
  line-height: 1.65;
  color: var(--fg-muted);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.fb-details {
  margin: 0 0 12px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: rgb(var(--ink) / 0.025);
}
.fb-details summary {
  padding: 8px 10px;
  cursor: pointer;
  font-size: 11px;
  color: var(--fg-dim);
}
.fb-details pre {
  max-height: 220px;
  margin: 0;
  padding: 0 10px 10px;
  overflow: auto;
  font-family: var(--mono);
  font-size: 10.5px;
  line-height: 1.55;
  color: var(--fg-muted);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.fb-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  padding: 14px 20px 18px;
  border-top: 1px solid var(--border);
  flex-wrap: wrap;
}

.fb-btn {
  height: 32px;
  padding: 0 13px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--bg-elev);
  color: var(--fg-muted);
  font-size: 12px;
  font-weight: 550;
  transition: background var(--t), border-color var(--t), color var(--t);
}
.fb-btn:hover { background: var(--bg-hover); border-color: var(--border-strong); color: var(--fg); }
.fb-btn.primary {
  border-color: var(--accent-line);
  background: var(--accent);
  color: var(--on-accent);
}
.fb-btn.primary:hover { background: var(--accent-hover); color: var(--on-accent); }
.fb-btn.ghost { background: transparent; }
.fb-btn:disabled { opacity: 0.6; cursor: default; }
.fb-btn.safe {
  border-color: var(--border-strong);
  background: var(--bg-elev);
  color: var(--fg);
}
.fb-btn.danger {
  border-color: oklch(63% 0.19 25 / 0.5);
  background: var(--bad-soft);
  color: var(--bad);
}
.fb-btn.danger:hover { background: oklch(63% 0.19 25 / 0.2); }

.fb-badge.warn {
  color: var(--warn);
  background: oklch(76% 0.15 75 / 0.14);
  border-color: oklch(76% 0.15 75 / 0.3);
}

@media (max-width: 560px) {
  .fb-backdrop { padding: 14px; }
  .fb-head { padding: 15px 16px 12px; }
  .fb-body { padding: 14px 16px 2px; }
  .fb-actions { padding: 12px 16px 16px; }
  .fb-actions .fb-btn { flex: 1; }
}
</style>
