<template>
  <Teleport to="body">
    <div v-if="open" class="pc-backdrop" data-testid="privacy-consent">
      <section
        ref="panel"
        class="pc-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="pc-title"
        aria-describedby="pc-desc"
      >
        <header class="pc-head">
          <span class="pc-badge" aria-hidden="true"><AppIcon name="shield" :size="18" /></span>
          <div class="pc-title-wrap">
            <span class="pc-eyebrow">PRIVACY</span>
            <h2 id="pc-title" class="pc-title">帮助改进 BotCabin？</h2>
          </div>
        </header>

        <div class="pc-body">
          <p id="pc-desc" class="pc-message">
            是否允许发送<strong>匿名产品改进统计</strong>？开启后只发送白名单脱敏信息：
            页面访问、模型选择、任务动作、更新检查等枚举/分桶事件与失败错误码，
            用于判断哪些入口和流程需要改进。
          </p>
          <ul class="pc-list">
            <li>不包含提示词、回复正文、文件路径、令牌、账号或自定义模型原值</li>
            <li>不记录原始 IP；每 5 分钟批量发送；关闭后立即停止并清空待发队列</li>
            <li>现在不开启也不会影响任何功能；之后可在设置 → 隐私与匿名统计中随时更改</li>
          </ul>
          <p v-if="error" class="pc-error" role="alert">{{ error }}</p>
        </div>

        <footer class="pc-actions">
          <button type="button" class="pc-btn" :disabled="busy" @click="choose('decline')"
                  data-testid="privacy-consent-decline">
            {{ busy && pending === 'decline' ? '保存中…' : '暂不开启' }}
          </button>
          <button type="button" class="pc-btn primary" :disabled="busy" @click="choose('accept')"
                  data-testid="privacy-consent-accept">
            {{ busy && pending === 'accept' ? '保存中…' : '同意并开启匿名统计' }}
          </button>
        </footer>
      </section>
    </div>
  </Teleport>
</template>

<script setup>
import { nextTick, onUnmounted, ref, watch } from 'vue'
import AppIcon from './AppIcon.vue'
import { api } from '../api.js'
import { explainError } from '../utils/errors.js'

const props = defineProps({ open: { type: Boolean, default: false } })
const emit = defineEmits(['done'])
const panel = ref(null)
const busy = ref(false)
const pending = ref('')
const error = ref('')

function onKey(e) {
  if (e.key !== 'Tab' || !panel.value) return
  const nodes = Array.from(panel.value.querySelectorAll('button:not([disabled])'))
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

function onFocusIn(e) {
  if (!props.open || !panel.value) return
  if (panel.value.contains(e.target)) return
  const safe = panel.value.querySelector('[data-testid="privacy-consent-decline"]')
  if (safe) safe.focus()
}

async function choose(choice) {
  if (busy.value) return
  busy.value = true
  pending.value = choice
  error.value = ''
  try {
    const r = await api.privacyConsentSet(choice)
    if (r && r.ok === false) throw new Error(r.message || '保存失败')
    emit('done', choice)
  } catch (e) {
    error.value = explainError(e, '保存隐私选择失败').message || '保存失败，请重试'
  } finally {
    busy.value = false
    pending.value = ''
  }
}

watch(() => props.open, async (v) => {
  if (v) {
    document.body.style.overflow = 'hidden'
    document.addEventListener('keydown', onKey)
    document.addEventListener('focusin', onFocusIn)
    await nextTick()
    // 隐私安全默认焦点：落在「暂不开启」，避免误按 Enter 直接同意；
    // 用 focusin 兜底防止首页输入框异步 autofocus 把焦点抢走。
    setTimeout(() => {
      if (!props.open) return
      const safe = panel.value && panel.value.querySelector('[data-testid="privacy-consent-decline"]')
      if (safe) safe.focus()
    }, 0)
  } else {
    document.body.style.overflow = ''
    document.removeEventListener('keydown', onKey)
    document.removeEventListener('focusin', onFocusIn)
  }
})

onUnmounted(() => {
  document.body.style.overflow = ''
  document.removeEventListener('keydown', onKey)
  document.removeEventListener('focusin', onFocusIn)
})
</script>

<style scoped>
.pc-backdrop {
  position: fixed;
  inset: 0;
  z-index: 1150;
  display: grid;
  place-items: center;
  padding: 24px;
  background: rgb(var(--shade) / 0.64);
  -webkit-backdrop-filter: blur(5px);
  backdrop-filter: blur(5px);
}
.pc-dialog {
  width: min(540px, 100%);
  max-height: min(86vh, 640px);
  display: flex;
  flex-direction: column;
  border: 1px solid var(--border-strong);
  border-radius: var(--r-lg);
  background: var(--bg-card);
  box-shadow: var(--shadow-pop);
  overflow: hidden;
}
.pc-head {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  padding: 20px 22px 14px;
  border-bottom: 1px solid var(--border);
}
.pc-badge {
  width: 34px;
  height: 34px;
  flex: 0 0 auto;
  display: grid;
  place-items: center;
  border-radius: 10px;
  color: var(--accent);
  background: var(--accent-soft);
  border: 1px solid var(--accent-line);
}
.pc-title-wrap { min-width: 0; }
.pc-eyebrow {
  display: block;
  font-size: 10px;
  letter-spacing: 0.12em;
  color: var(--fg-faint);
  margin-bottom: 4px;
}
.pc-title {
  margin: 0;
  font-size: 18px;
  line-height: 1.3;
  color: var(--fg);
}
.pc-body { padding: 16px 22px 4px; overflow-y: auto; }
.pc-message {
  margin: 0 0 10px;
  font-size: 13.5px;
  line-height: 1.75;
  color: var(--fg-muted);
}
.pc-message strong { color: var(--fg); font-weight: 600; }
.pc-list {
  margin: 0;
  padding-left: 18px;
  font-size: 12.5px;
  line-height: 1.7;
  color: var(--fg-muted);
}
.pc-list li { margin: 4px 0; }
.pc-error {
  margin: 10px 0 0;
  font-size: 12px;
  color: var(--bad);
}
.pc-actions {
  display: flex;
  justify-content: flex-end;
  gap: 10px;
  flex-wrap: wrap;
  padding: 16px 22px 20px;
}
.pc-btn {
  min-height: 36px;
  padding: 0 16px;
  border-radius: 10px;
  border: 1px solid var(--border-strong);
  background: var(--bg-elev);
  color: var(--fg);
  font-size: 13px;
  cursor: pointer;
}
.pc-btn:hover:not(:disabled) { background: var(--bg-hover); }
.pc-btn.primary {
  border-color: var(--accent-line);
  background: var(--accent-soft);
  color: var(--accent);
  font-weight: 600;
}
.pc-btn:disabled { opacity: 0.55; cursor: default; }
.pc-btn:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
@media (max-width: 480px) {
  .pc-backdrop { padding: 14px; }
  .pc-actions { flex-direction: column-reverse; }
  .pc-btn { width: 100%; }
}
</style>
