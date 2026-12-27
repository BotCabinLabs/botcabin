<template>
  <div v-if="open" class="fu-mask" role="alertdialog" aria-modal="true"
       aria-labelledby="fu-title" aria-describedby="fu-desc">
    <section class="fu-box">
      <div class="fu-ic" aria-hidden="true"><AppIcon name="bolt" :size="18" /></div>
      <h2 id="fu-title">需要更新到 v{{ latest }}</h2>
      <p id="fu-desc" class="fu-desc">
        当前版本 v{{ current }} 已停止支持。完成更新并重启后才能继续使用 BotCabin；
        更新包仍走官网 HTTPS 白名单与 SHA256 校验，不会下载未校验的文件。
      </p>
      <div v-if="notes" class="fu-notes">{{ notes }}</div>

      <div v-if="downloading || installing" class="fu-progress" aria-live="polite">
        <span>{{ progressText }}</span>
        <div v-if="downloading && pct !== null" class="fu-bar" role="progressbar"
             :aria-valuenow="pct" aria-valuemin="0" aria-valuemax="100">
          <i :style="{ width: pct + '%' }"></i>
        </div>
      </div>
      <div v-if="error" class="fu-err" role="alert">{{ error }}</div>

      <div class="fu-ops">
        <button type="button" class="fu-btn" :disabled="busy" @click="start">
          {{ btnLabel }}
        </button>
      </div>
      <p class="fu-tip">下载与校验完成后会自动替换并重启；若更新失败可再次点击重试。</p>
    </section>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import AppIcon from './AppIcon.vue'
import { api } from '../api.js'
import { explainError } from '../utils/errors.js'
import { track } from '../analytics.js'

const props = defineProps({
  open: { type: Boolean, default: false },
  info: { type: Object, default: () => ({}) },
})

const state = ref(null)
const busy = ref(false)
const autoRun = ref(false)
const error = ref('')
let timer = null

const latest = computed(() => props.info.latest || state.value?.latest || '新版')
const current = computed(() => props.info.current || state.value?.current || '当前版本')
const notes = computed(() => props.info.notes || '')
const downloading = computed(() => state.value?.state === 'downloading')
const installing = computed(() => state.value?.state === 'applying' || busy.value && state.value?.state === 'ready')
const pct = computed(() => {
  const s = state.value
  if (!s || s.state !== 'downloading' || !s.total) return null
  return Math.min(100, Math.round((s.received / s.total) * 100))
})
const progressText = computed(() => {
  if (installing.value) return '校验完成，正在替换并重启…'
  if (state.value?.state === 'downloading') {
    if (pct.value !== null) return `正在下载更新 ${pct.value}%`
    return '正在下载更新…'
  }
  return ''
})
const btnLabel = computed(() => {
  if (installing.value) return '正在安装并重启…'
  if (downloading.value) return '下载中…'
  if (state.value?.state === 'ready') return '安装并重启'
  if (busy.value) return '准备中…'
  return '下载并更新'
})

function stopPoll() {
  if (timer) { clearInterval(timer); timer = null }
}

function applyStatus(s) {
  if (!s) return
  state.value = s
  if (s.state === 'downloading') startPoll()
}

function startPoll() {
  stopPoll()
  timer = setInterval(poll, 1000)
}

async function poll() {
  try {
    const s = await api.updateStatus()
    applyStatus(s)
    if (s && s.state === 'ready' && autoRun.value) {
      await doInstall()
    } else if (s && ['ready', 'failed'].includes(s.state)) {
      stopPoll()
      if (s.state === 'failed') error.value = s.message || '更新下载失败，请重试'
    }
  } catch { /* 轮询瞬时失败下轮再试 */ }
}

async function doInstall() {
  if (installing.value) return
  autoRun.value = false
  busy.value = true
  error.value = ''
  try {
    const r = await api.updateInstall()
    if (r && r.ok === false) throw new Error(r.message || '安装没有开始')
    track('update_check', { phase: 'install', result: 'ok' })
    state.value = { ...(state.value || {}), state: 'applying' }
    stopPoll()
  } catch (e) {
    track('update_check', { phase: 'install', result: 'failed' })
    error.value = explainError(e, '安装更新失败').message
    busy.value = false
    await poll()
  }
}

async function start() {
  if (busy.value || downloading.value) return
  error.value = ''
  busy.value = true
  try {
    let s = null
    try { s = await api.updateStatus() } catch { /* 继续尝试下载 */ }
    if (s && s.state === 'ready') {
      state.value = s
      busy.value = false
      await doInstall()
      return
    }
    if (s && s.state === 'downloading') {
      applyStatus(s)
      autoRun.value = true
      busy.value = false
      return
    }
    const r = await api.updateDownload({})
    if (r && r.ok === false) throw new Error(r.message || '没有开始下载更新')
    track('update_check', { phase: 'download', result: 'ok' })
    state.value = r && r.state ? r : { state: 'downloading', received: 0 }
    autoRun.value = true
    if (state.value.state === 'ready') {
      busy.value = false
      await doInstall()
      return
    }
    startPoll()
  } catch (e) {
    track('update_check', { phase: 'download', result: 'failed' })
    error.value = explainError(e, '强制更新失败').message
  } finally {
    busy.value = false
  }
}

watch(() => props.open, async (v) => {
  if (!v) { stopPoll(); return }
  error.value = ''
  if (state.value?.state !== 'downloading' && state.value?.state !== 'applying') {
    try {
      const s = await api.updateStatus()
      state.value = s
      if (s && s.state === 'downloading') {
        autoRun.value = true
        startPoll()
      }
    } catch { /* 首次状态读取失败不影响点击更新 */ }
  }
})

onMounted(() => { if (props.open) startPoll() })
onBeforeUnmount(stopPoll)
</script>

<style scoped>
.fu-mask {
  position: fixed;
  inset: 0;
  z-index: 1200;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 20px;
  background: rgb(0 0 0 / 0.55);
  backdrop-filter: blur(3px);
}
.fu-box {
  width: min(520px, 100%);
  padding: 22px 22px 18px;
  border-radius: 16px;
  border: 1px solid var(--border-strong);
  background: var(--bg-card);
  box-shadow: var(--shadow-panel);
  color: var(--fg);
}
.fu-ic {
  width: 36px;
  height: 36px;
  border-radius: 10px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  background: var(--accent-fill);
  color: var(--accent);
  border: 1px solid var(--accent-line);
  margin-bottom: 10px;
}
.fu-box h2 { margin: 0; font-size: 16px; font-weight: 650; }
.fu-desc {
  margin: 8px 0 0;
  font-size: 12px;
  line-height: 1.7;
  color: var(--fg-dim);
}
.fu-notes {
  margin-top: 10px;
  padding: 9px 11px;
  border-radius: 9px;
  background: var(--bg-elev);
  border: 1px solid var(--border-faint);
  font-size: 11.5px;
  line-height: 1.65;
  color: var(--fg-dim);
  white-space: pre-wrap;
  max-height: 180px;
  overflow: auto;
}
.fu-progress {
  margin-top: 12px;
  font-size: 11.5px;
  color: var(--fg-dim);
}
.fu-bar {
  margin-top: 6px;
  height: 5px;
  border-radius: 99px;
  background: rgb(var(--ink) / 0.1);
  overflow: hidden;
}
.fu-bar i {
  display: block;
  height: 100%;
  background: var(--accent);
  transition: width .3s ease;
}
.fu-err {
  margin-top: 10px;
  padding: 8px 10px;
  border-radius: 8px;
  border: 1px solid var(--bad);
  color: var(--bad);
  font-size: 11.5px;
  line-height: 1.6;
}
.fu-ops { margin-top: 16px; display: flex; justify-content: flex-end; }
.fu-btn {
  padding: 7px 18px;
  border-radius: 9px;
  border: 1px solid var(--accent-line);
  background: var(--accent-fill);
  color: var(--accent);
  font-size: 12.5px;
  font-weight: 600;
  cursor: pointer;
}
.fu-btn:hover:not(:disabled) { background: var(--accent-soft); }
.fu-btn:disabled { opacity: .55; cursor: default; }
.fu-tip { margin: 10px 0 0; font-size: 10.5px; line-height: 1.55; color: var(--fg-faint); }
</style>
