<template>
  <section class="panel upd">
    <div class="panel-head">
      <div class="ph-l">
        <span class="panel-title">软件更新</span>
        <span class="count" v-if="curVersion">{{ curVersion }}</span>
      </div>
      <span class="panel-link" style="cursor: default">官网更新通道</span>
    </div>
    <div class="panel-body">
      <div class="upd-row">
        <span class="upd-label">当前版本</span>
        <span class="upd-val mono">{{ curVersion || '—' }}</span>
        <button class="upd-btn" :disabled="checking" @click="doCheck(true)">
          {{ checking ? '检查中…' : '检查更新' }}</button>
      </div>

      <div v-if="checkMsg" class="upd-msg" :class="checkOk ? 'ok' : 'bad'">
        {{ checkMsg }}</div>
      <div v-if="check && check.has_update && check.notes" class="upd-notes">
        {{ check.notes }}</div>

      <!-- 下载 -->
      <div v-if="canDownload" class="upd-actions">
        <button class="upd-btn primary" :disabled="downloading" @click="doDownload">
          {{ downloading ? '下载中…' : '下载更新' }}</button>
        <span v-if="st && st.state === 'downloading'" class="upd-progress mono">
          {{ progressText }}<template v-if="progressPct !== null">
            ({{ progressPct }}%)</template>
        </span>
        <span v-if="progressPct !== null" class="upd-bar">
          <i :style="{ width: progressPct + '%' }"></i>
        </span>
      </div>

      <!-- 安装(带一次内联确认) -->
      <div v-if="readyToInstall" class="upd-actions">
        <template v-if="!confirmApply">
          <button class="upd-btn primary" @click="confirmApply = true">安装并重启</button>
        </template>
        <template v-else>
          <span class="upd-warn">将替换程序并重启</span>
          <button class="upd-btn danger" :disabled="installing" @click="doInstall">
            {{ installing ? '替换中…' : '确认重启' }}</button>
          <button class="upd-btn" @click="confirmApply = false">取消</button>
        </template>
      </div>

      <div v-if="installMsg" class="upd-msg ok">{{ installMsg }}</div>
      <div v-if="err" class="upd-msg bad">{{ err }}</div>
    </div>
  </section>
</template>

<script setup>
// 更新面板(2026-12-14): 检查 → 下载(1s 轮询字节进度) → 确认后替换重启。
// 后端链路: /api/update/check|download|status|install (updater.py)。
import { ref, computed, onMounted, onUnmounted } from 'vue'
import { api } from '../api.js'
import { track } from '../analytics.js'

const curVersion = ref('')
const checking = ref(false)
const check = ref(null)
const checkMsg = ref('')
const checkOk = ref(false)
const st = ref(null)          // api.updateStatus() 的响应
const err = ref('')
const confirmApply = ref(false)
const installing = ref(false)
const installMsg = ref('')
let timer = null

const downloading = computed(() => st.value?.state === 'downloading')
const canDownload = computed(() =>
  !!(check.value && check.value.has_update && check.value.url)
  && ['idle', 'failed'].includes(st.value?.state || 'idle'))
const readyToInstall = computed(() => st.value?.state === 'ready')
const progressPct = computed(() => {
  const s = st.value
  if (!s || s.state !== 'downloading' || !s.total) return null
  return Math.min(100, Math.round((s.received / s.total) * 100))
})
const progressText = computed(() => {
  const s = st.value || {}
  return `${fmt(s.received)} / ${s.total ? fmt(s.total) : '未知大小'}`
})

function fmt(n) {
  if (n == null) return '—'
  if (n < 1024) return n + ' B'
  if (n < 1024 * 1024) return (n / 1024).toFixed(1) + ' KB'
  return (n / 1024 / 1024).toFixed(1) + ' MB'
}

function applyStatus(s) {
  st.value = s || {}
  if (s && s.current) curVersion.value = s.current
}

async function pollStatus() {
  try {
    const s = await api.updateStatus()
    applyStatus(s)
    if (s && s.state === 'downloading') {
      if (!timer) timer = setInterval(pollStatus, 1000)
      return
    }
  } catch { /* 服务端没起/网络抖动: 下轮再试 */ }
  stopPoll()
}

function stopPoll() {
  if (timer) { clearInterval(timer); timer = null }
}

async function doCheck(manual = true) {
  checking.value = true
  err.value = ''
  checkMsg.value = ''
  try {
    const r = await api.updateCheck()
    check.value = r
    checkOk.value = !!r.ok
    checkMsg.value = r.ok
      ? (r.has_update ? (r.message || `发现新版本 ${r.latest}`) : (r.message || '已是最新'))
      : (r.message || '检查失败')
    if (r.current) curVersion.value = r.current
    if (manual || r.has_update || !r.ok) {
      track('update_check', { phase: 'check', result: r.ok ? 'ok' : 'failed' })
    }
    // 已有下载到一半的更新: 恢复进度轮询
    if (r.has_update) pollStatus()
  } catch (e) {
    checkOk.value = false
    checkMsg.value = ''
    err.value = e?.message || '检查失败'
    if (manual) track('update_check', { phase: 'check', result: 'failed' })
  }
  checking.value = false
}

async function doDownload() {
  err.value = ''
  installMsg.value = ''
  try {
    const r = await api.updateDownload()
    if (r && r.ok === false) {
      err.value = r.message || '下载没有开始'
      track('update_check', { phase: 'download', result: 'failed' })
      return
    }
    track('update_check', { phase: 'download', result: 'ok' })
    applyStatus(r && r.state ? r : null)
    stopPoll()
    timer = setInterval(pollStatus, 1000)
  } catch (e) {
    err.value = e?.message || '下载失败'
    track('update_check', { phase: 'download', result: 'failed' })
  }
}

async function doInstall() {
  installing.value = true
  err.value = ''
  try {
    const r = await api.updateInstall()
    installMsg.value = r?.message || '替换完成, 程序即将自动重启'
    track('update_check', { phase: 'install', result: (r && r.ok === false) ? 'failed' : 'ok' })
    stopPoll()
  } catch (e) {
    err.value = e?.message || '安装失败'
    track('update_check', { phase: 'install', result: 'failed' })
    pollStatus() // 安装失败后回读真实状态
  }
  installing.value = false
}

onMounted(() => {
  // 刷新页面后恢复: 下载进行中/已就绪的状态都在服务端
  pollStatus()
  // 进设置页就顺手检查一次: 顶栏「检查更新」发现新版本后也是跳到这里
  doCheck(false)
})
onUnmounted(stopPoll)
</script>

<style scoped>
.upd {
  max-width: 780px;
}
.upd-row {
  display: flex;
  align-items: center;
  gap: 10px;
  font-size: 12px;
}
.upd-label {
  flex: none;
  width: 72px;
  color: var(--fg-dim);
}
.upd-val {
  flex: 1;
  min-width: 0;
}
.mono {
  font-family: var(--mono);
}
.upd-btn {
  flex: none;
  padding: 4px 12px;
  border-radius: 7px;
  font-size: 11.5px;
  background: var(--bg-elev);
  color: var(--fg);
  border: 1px solid var(--border-strong);
  cursor: pointer;
}
.upd-btn:hover {
  background: var(--bg-hover);
}
.upd-btn:disabled {
  opacity: 0.4;
  cursor: default;
}
.upd-btn.primary {
  border-color: rgb(var(--ink) / 0.35);
}
.upd-btn.danger {
  color: var(--bad);
  border-color: var(--bad);
}
.upd-actions {
  margin-top: 10px;
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.upd-progress {
  font-size: 11px;
  color: var(--fg-dim);
}
.upd-bar {
  flex: 1;
  min-width: 120px;
  height: 4px;
  border-radius: 99px;
  background: rgb(var(--ink) / 0.08);
  overflow: hidden;
}
.upd-bar i {
  display: block;
  height: 100%;
  background: var(--ok);
  transition: width 0.4s ease;
}
.upd-msg {
  margin-top: 8px;
  font-size: 11.5px;
  line-height: 1.6;
}
.upd-msg.ok { color: var(--ok); }
.upd-msg.bad { color: var(--bad); }
.upd-notes {
  margin-top: 6px;
  font-size: 11px;
  line-height: 1.6;
  color: var(--fg-dim);
  white-space: pre-wrap;
}
.upd-warn {
  font-size: 11.5px;
  color: var(--warn);
}
</style>
