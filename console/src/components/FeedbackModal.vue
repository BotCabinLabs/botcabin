<template>
  <Teleport to="body">
    <div v-if="open" class="fm-backdrop" @click.self="close">
      <section ref="panel" class="fm-dialog" role="dialog" aria-modal="true"
               aria-labelledby="fm-title">
        <header class="fm-head">
          <div>
            <span class="fm-eyebrow">FEEDBACK</span>
            <h2 id="fm-title">反馈与建议</h2>
          </div>
          <button ref="closeBtn" type="button" class="fm-x" aria-label="关闭"
                  @click="close"><AppIcon name="close" :size="15" /></button>
        </header>

        <div class="fm-body">
          <p class="fm-lead">
            不会自动上传任何内容。填写后点「复制反馈内容」，再到 GitHub 提交给我们。
            请不要填写密码、访问密钥、任务内容或私人文件路径。
          </p>

          <label class="fm-field">
            <span>类型</span>
            <select v-model="kind">
              <option v-for="k in kinds" :key="k" :value="k">{{ k }}</option>
            </select>
          </label>

          <label class="fm-field">
            <span>发生了什么 / 想要什么</span>
            <textarea v-model="text" rows="4"
                      placeholder="例如：打开「执行体」页时提示失败；或希望增加某个功能…"></textarea>
          </label>

          <details class="fm-diag">
            <summary>
              诊断信息（已脱敏）
              <button type="button" class="fm-reload" @click.prevent="loadDiag">重新读取</button>
            </summary>
            <pre v-if="diag" class="fm-pre">{{ diag.text }}</pre>
            <p v-else-if="diagLoading" class="fm-muted">读取中…</p>
            <p v-else class="fm-muted">
              读取失败。
              <button type="button" class="fm-reload" @click="loadDiag">重试</button>
            </p>
          </details>
        </div>

        <footer class="fm-actions">
          <button type="button" class="fm-btn primary" @click="copyAll">
            {{ copied ? '已复制，可去 GitHub 粘贴' : '复制反馈内容' }}</button>
          <button type="button" class="fm-btn" @click="openGithub">打开 GitHub 提交</button>
          <button type="button" class="fm-btn ghost" @click="close">关闭</button>
        </footer>
      </section>
    </div>
  </Teleport>
</template>

<script setup>
import { nextTick, ref, watch, onUnmounted } from 'vue'
import AppIcon from './AppIcon.vue'
import { api } from '../api.js'
import { toast } from '../feedback.js'
import { track } from '../analytics.js'

const props = defineProps({ open: { type: Boolean, default: false } })
const emit = defineEmits(['close'])

const kinds = ['问题反馈', '功能建议', '使用体验', '其他']
const kind = ref('问题反馈')
const text = ref('')
const diag = ref(null)
const diagLoading = ref(false)
const copied = ref(false)
const panel = ref(null)
const closeBtn = ref(null)
let lastActive = null
let copyTimer = null

async function loadDiag() {
  if (diagLoading.value) return
  diagLoading.value = true
  try {
    const r = await api.feedbackDiagnostics()
    diag.value = r && r.ok !== false ? r : null
  } catch {
    diag.value = null
  } finally {
    diagLoading.value = false
  }
}

function close() { emit('close') }

function fullText() {
  const d = diag.value && diag.value.text ? diag.value.text : '（诊断信息暂不可用）'
  const desc = text.value.trim() || '（没有填写详细描述）'
  return `【${kind.value}】\n${desc}\n\n--- 诊断信息（已脱敏）---\n${d}`
}

const KIND_CAT = {
  '问题反馈': 'bug',
  '功能建议': 'feature',
  '使用体验': 'ux',
  '其他': 'other',
}
let submittedThisOpen = false
function trackFeedbackOnce() {
  if (submittedThisOpen) return
  submittedThisOpen = true
  track('feedback_submit', {
    category: KIND_CAT[kind.value] || 'other',
    has_diagnostic: !!(diag.value && diag.value.text),
  })
}

async function copyAll() {
  const s = fullText()
  let ok = false
  try {
    await Promise.race([
      navigator.clipboard.writeText(s),
      new Promise((_, reject) => setTimeout(() => reject(new Error('clipboard timeout')), 800)),
    ])
    ok = true
  } catch {
    try {
      const ta = document.createElement('textarea')
      ta.value = s
      ta.style.position = 'fixed'
      ta.style.left = '-9999px'
      document.body.appendChild(ta)
      ta.select()
      ok = document.execCommand('copy')
      document.body.removeChild(ta)
    } catch { ok = false }
  }
  copied.value = ok
  if (ok) {
    trackFeedbackOnce()
    toast('反馈内容已复制，可到 GitHub 提交时粘贴', 'success')
    clearTimeout(copyTimer)
    copyTimer = setTimeout(() => { copied.value = false }, 4000)
  } else {
    toast('复制没有成功，请手动选择诊断信息复制', 'error')
  }
}

function openGithub() {
  trackFeedbackOnce()
  const url = (diag.value && diag.value.issues_url)
    || 'https://github.com/haruki3rd/botcabin/issues/new/choose'
  window.open(url, '_blank', 'noopener,noreferrer')
  toast('已打开 GitHub，可把复制的反馈内容粘贴到描述里', 'info', 4000)
}

function onKey(e) {
  if (e.key === 'Escape') {
    e.preventDefault()
    close()
    return
  }
  if (e.key !== 'Tab' || !panel.value) return
  const nodes = Array.from(panel.value.querySelectorAll(
    'button:not([disabled]), [href], summary, input, select, textarea'
  )).filter(el => el.offsetParent !== null || el.tagName === 'SUMMARY')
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

watch(() => props.open, async (v) => {
  if (v) {
    submittedThisOpen = false
    lastActive = document.activeElement
    document.body.style.overflow = 'hidden'
    document.addEventListener('keydown', onKey)
    await nextTick()
    if (!diag.value) loadDiag()
    if (closeBtn.value) closeBtn.value.focus()
  } else {
    document.body.style.overflow = ''
    document.removeEventListener('keydown', onKey)
    if (lastActive && lastActive.focus) lastActive.focus()
    lastActive = null
  }
})

onUnmounted(() => {
  document.removeEventListener('keydown', onKey)
  document.body.style.overflow = ''
  clearTimeout(copyTimer)
})
</script>

<style scoped>
.fm-backdrop {
  position: fixed;
  inset: 0;
  z-index: 1100;
  background: rgba(4, 6, 10, 0.62);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
}
.fm-dialog {
  width: min(620px, 100%);
  max-height: min(86vh, 760px);
  display: flex;
  flex-direction: column;
  background: var(--bg-card);
  border: 1px solid var(--border-strong);
  border-radius: 16px;
  box-shadow: var(--shadow-pop);
  overflow: hidden;
}
.fm-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 16px 18px 12px;
  border-bottom: 1px solid var(--border-faint);
}
.fm-eyebrow {
  display: block;
  font-size: 10px;
  letter-spacing: 0.14em;
  color: var(--fg-faint);
}
.fm-head h2 { margin: 3px 0 0; font-size: 16px; font-weight: 650; color: var(--fg); }
.fm-x {
  border: 1px solid transparent;
  background: transparent;
  color: var(--fg-dim);
  padding: 5px;
  border-radius: 8px;
  cursor: pointer;
}
.fm-x:hover { color: var(--fg); border-color: var(--border); }
.fm-body { padding: 14px 18px; overflow-y: auto; display: flex; flex-direction: column; gap: 11px; }
.fm-lead { margin: 0; font-size: 11.5px; line-height: 1.7; color: var(--fg-dim); }
.fm-field { display: flex; flex-direction: column; gap: 5px; font-size: 11.5px; color: var(--fg-muted); }
.fm-field select,
.fm-field textarea {
  width: 100%;
  box-sizing: border-box;
  background: var(--bg-elev);
  border: 1px solid var(--border);
  border-radius: 9px;
  color: var(--fg);
  font: inherit;
  font-size: 12px;
  padding: 8px 10px;
  outline: none;
}
.fm-field select:focus,
.fm-field textarea:focus { border-color: var(--accent); }
.fm-field textarea { resize: vertical; min-height: 84px; line-height: 1.6; }
.fm-diag {
  border: 1px solid var(--border-faint);
  border-radius: 9px;
  background: var(--bg-elev);
  padding: 8px 10px;
  font-size: 11.5px;
  color: var(--fg-dim);
}
.fm-diag summary { cursor: pointer; display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.fm-reload {
  border: 1px solid var(--border);
  background: transparent;
  color: var(--fg-dim);
  border-radius: 6px;
  font-size: 10.5px;
  padding: 2px 7px;
  cursor: pointer;
}
.fm-reload:hover { color: var(--accent); border-color: var(--accent-line); }
.fm-pre {
  margin: 8px 0 2px;
  padding: 8px 9px;
  border-radius: 7px;
  background: var(--bg);
  border: 1px solid var(--border-faint);
  font-family: var(--mono);
  font-size: 10.5px;
  line-height: 1.65;
  color: var(--fg-muted);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.fm-muted { margin: 8px 0 2px; font-size: 11px; color: var(--fg-faint); }
.fm-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  flex-wrap: wrap;
  padding: 12px 18px 16px;
  border-top: 1px solid var(--border-faint);
}
.fm-btn {
  padding: 7px 13px;
  border-radius: 8px;
  border: 1px solid var(--border-strong);
  background: var(--bg-elev);
  color: var(--fg);
  font-size: 12px;
  cursor: pointer;
}
.fm-btn:hover { border-color: var(--accent); color: var(--accent); }
.fm-btn.primary { background: var(--accent); border-color: var(--accent); color: var(--on-accent); font-weight: 600; }
.fm-btn.primary:hover { background: var(--accent-hover); color: var(--on-accent); }
.fm-btn.ghost { background: transparent; border-color: var(--border); color: var(--fg-dim); }
</style>
