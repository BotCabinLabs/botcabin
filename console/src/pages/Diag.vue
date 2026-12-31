<template>
  <div class="page">
    <PageHeader v-if="!embedded" icon="bolt" eyebrow="System · 诊断" title="诊断" subtitle="环境、依赖与近 24 小时异常的一键体检。">
      <template #meta>
        <span class="chip" :class="allOk === null ? 'chip-off'
                : allOk ? 'chip-ok' : 'chip-bad'">
          {{ allOk === null ? '待体检' : allOk ? '全部正常' : '有异常项' }}</span>
      </template>
    </PageHeader>

    <div class="diag-tools">
      <span v-if="embedded" class="chip" :class="allOk === null ? 'chip-off'
              : allOk ? 'chip-ok' : 'chip-bad'">
        {{ allOk === null ? '待体检' : allOk ? '全部正常' : '有异常项' }}</span>
      <button @click="runDiag" :disabled="loading" class="diag-refresh">
        {{ loading ? '体检中…' : '一键体检' }}</button>
      <span v-if="updated" class="diag-note">更新于 {{ updated }}</span>
    </div>

    <div v-if="loading && !steps.length" class="glass p-5">
      <SkeletonBlock :rows="5" />
    </div>
    <div v-else-if="error" class="glass p-5">
      <InlineNotice type="error" title="体检没有完成" :message="error"
                    action-text="重试" @action="runDiag" />
    </div>
    <section v-else class="panel diag-panel">
      <div class="panel-head">
        <div class="ph-l">
          <span class="panel-title">自检项</span>
          <span class="count">{{ steps.length }}</span>
        </div>
          <span class="panel-link" style="cursor: default">只读体检结果</span>
      </div>
      <div class="panel-body">
        <div v-for="s in steps" :key="s.step" class="diag-row">
          <span class="dot" :class="s.ok ? 'g' : 'r'"></span>
          <span class="diag-name">{{ s.step }}</span>
          <span class="diag-detail" :title="maskPaths(s.detail)">{{ maskPaths(s.detail) || '—' }}</span>
          <span class="diag-ok" :class="s.ok ? 'ok' : 'bad'">
            {{ s.ok ? '✓' : '✗' }}</span>
        </div>
        <div v-if="!steps.length" class="diag-muted">
          尚未体检 — 点上方「一键体检」。
        </div>
      </div>
    </section>

    <!-- 系统体检(安装/配置项; 本地项可一键修复) -->
    <section class="panel diag-panel" style="margin-top: 14px;"
             v-if="checks.length || !loading">
      <div class="panel-head">
        <div class="ph-l">
          <span class="panel-title">系统体检</span>
          <span class="count">{{ checks.length }}</span>
        </div>
        <span class="panel-link" style="cursor: default">本机体检 · 可修复项一键处理</span>
      </div>
      <div class="panel-body">
        <div v-for="c in checks" :key="c.key" class="diag-row">
          <span class="dot" :class="c.ok ? 'g' : 'r'"></span>
          <span class="diag-name">{{ c.name }}</span>
          <span class="diag-detail" :title="maskPaths(c.detail)">{{ maskPaths(c.detail) || '—' }}</span>
          <button v-if="!c.ok && c.fixable" class="fix-btn"
                  :disabled="fixing[c.key]" @click="doFix(c)">
            {{ fixing[c.key] ? '修复中…' : '修复' }}</button>
          <span v-else class="diag-ok" :class="c.ok ? 'ok' : 'bad'">
            {{ c.ok ? '✓' : '需手动' }}</span>
        </div>
        <div v-if="!checks.length" class="diag-muted">
          点上方「一键体检」同时检查安装与配置项。
        </div>
        <div v-if="fixMsg" class="fix-msg" :class="fixOk ? 'ok' : 'bad'">{{ maskPaths(fixMsg) }}</div>
      </div>
    </section>

    <!-- 诊断摘要(beta.2 Round2): 脱敏信息可直接复制给反馈; 不自动上传 -->
    <section class="panel diag-panel" style="margin-top: 14px;">
      <div class="panel-head">
        <div class="ph-l">
          <span class="panel-title">诊断摘要</span>
          <span class="count">已脱敏 · 不含任务内容、文件路径或访问密钥</span>
        </div>
      </div>
      <div class="panel-body">
        <pre v-if="diagText" class="diag-pre">{{ diagText }}</pre>
        <p v-else class="diag-empty">{{ diagLoading ? '读取中…' : '尚未读取诊断摘要' }}</p>
        <div class="diag-actions">
          <button type="button" class="diag-btn" :disabled="diagLoading"
                  @click="loadDiag">{{ diagLoading ? '读取中…' : '刷新摘要' }}</button>
          <button type="button" class="diag-btn primary" :disabled="!diagText"
                  @click="copyDiag">{{ copied ? '已复制' : '复制诊断信息' }}</button>
          <button type="button" class="diag-btn" title="反馈问题 / 提建议"
                  @click="openFeedback">反馈建议</button>
          <button type="button" class="diag-btn" :disabled="busyRerun"
                  title="重新运行新手引导" @click="rerunOnboarding">
            {{ busyRerun ? '准备中…' : '重跑引导' }}</button>
        </div>
      </div>
    </section>
    <!-- 本地失败账本(beta.3 B3-02): 脱敏计数, 只在本机, 不上传 -->
    <section class="panel diag-panel" style="margin-top: 14px;">
      <div class="panel-head">
        <div class="ph-l">
          <span class="panel-title">本地失败账本</span>
          <span class="count">脱敏计数 · 本机保存 · 默认不上传</span>
        </div>
      </div>
      <div class="panel-body">
        <div v-for="x in (ledger && ledger.top_codes) || []" :key="x.code" class="diag-row">
          <span class="diag-name">{{ x.code }}</span>
          <span class="diag-detail">失败次数</span>
          <span class="diag-ok">{{ x.count }}</span>
        </div>
        <p v-if="!ledger || !ledger.total" class="diag-empty">暂无失败记录</p>
        <div class="diag-actions">
          <button type="button" class="diag-btn" :disabled="ledgerBusy"
                  @click="loadLedger">{{ ledgerBusy ? '读取中…' : '刷新账本' }}</button>
          <button type="button" class="diag-btn" :disabled="!ledger || !ledger.total || ledgerBusy"
                  @click="clearLedger">清空本地记录</button>
          <span class="count">
            {{ ledger && ledger.upload_enabled
              ? `匿名上报：已开启（待发送 ${ledger.pending_upload || 0} 条）`
              : '匿名上报：未开启（仅本地）' }}
          </span>
        </div>
      </div>
    </section>
  </div>
</template>

<script setup>
// v2(2026-12-04): 占位壳升级为真实体检 — /api/netdiag 四项自检实时渲染
import { ref, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import PageHeader from '../components/PageHeader.vue'
import InlineNotice from '../components/InlineNotice.vue'
import SkeletonBlock from '../components/SkeletonBlock.vue'
import { api } from '../api.js'
import { showError, toast } from '../feedback.js'
import { explainError } from '../utils/errors.js'
import { maskPaths } from '../utils/text.js'

// embedded：作为「设置 → 诊断」页内视图时，隐藏自带页头（状态胶囊移到工具行）
defineProps({ embedded: { type: Boolean, default: false } })

const router = useRouter()
const diagText = ref('')
const diagLoading = ref(false)
const copied = ref(false)
const busyRerun = ref(false)
const ledger = ref(null)
const ledgerBusy = ref(false)

const steps = ref([])
const checks = ref([])
const fixing = ref({})
const fixMsg = ref('')
const fixOk = ref(false)
const allOk = ref(null)
const loading = ref(false)
const error = ref('')
const updated = ref('')

async function runDiag() {
  loading.value = true
  error.value = ''
  let stepOk = null
  try {
    const r = await api.netdiag()
    steps.value = r.steps || []
    stepOk = r.steps?.length ? !!r.all_ok : null
    updated.value = new Date().toLocaleTimeString('zh-CN',
      { hour: '2-digit', minute: '2-digit', second: '2-digit' })
  } catch (e) {
    error.value = explainError(e, '体检失败').message
  }
  try {
    const s = await api.selfcheck()
    checks.value = s.items || []
  } catch (e) {
    checks.value = []
    if (!error.value) error.value = explainError(e, '系统体检不可用').message
  }
  const checkBad = checks.value.some(x => x.ok === false)
  allOk.value = stepOk === null
    ? (checks.value.length ? !checkBad : null)
    : (stepOk && !checkBad)
  loading.value = false
}

async function doFix(c) {
  fixing.value[c.key] = true
  fixMsg.value = ''
  try {
    const r = await api.repair(c.key)
    fixOk.value = !!r.ok
    fixMsg.value = `${c.name}: ${r.detail || (r.ok ? '已修复' : '修复失败')}`
    if (r.ok) setTimeout(runDiag, 600)
  } catch (e) {
    fixOk.value = false
    fixMsg.value = `${c.name}: ${explainError(e, '修复失败').message}`
  }
  fixing.value[c.key] = false
}

async function loadDiag() {
  if (diagLoading.value) return
  diagLoading.value = true
  try {
    const r = await api.feedbackDiagnostics()
    diagText.value = (r && r.ok !== false && r.text) ? r.text : ''
    if (!diagText.value) throw new Error('诊断摘要为空')
  } catch (e) {
    diagText.value = ''
    toast(explainError(e, '诊断摘要读取失败').message, 'error')
  } finally {
    diagLoading.value = false
  }
}

async function copyDiag() {
  const s = diagText.value
  if (!s) return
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
  if (!ok) { toast('复制失败，请手动选择摘要文本复制', 'error'); return }
  copied.value = true
  toast('诊断摘要已复制', 'success')
  setTimeout(() => { copied.value = false }, 1600)
}

function openFeedback() {
  window.dispatchEvent(new CustomEvent('bc-open-feedback'))
}

async function rerunOnboarding() {
  if (busyRerun.value) return
  busyRerun.value = true
  try {
    const r = await api.onboardingUpdate({ action: 'reset' })
    if (r && r.ok === false) throw new Error(r.message || '无法重置引导')
    router.push('/welcome')
  } catch (e) {
    showError({ ...explainError(e, '重新运行引导失败'), retry: rerunOnboarding })
  } finally {
    busyRerun.value = false
  }
}

async function loadLedger() {
  if (ledgerBusy.value) return
  ledgerBusy.value = true
  try {
    const r = await api.failureLedger()
    ledger.value = (r && r.summary) ? r.summary : null
  } catch (e) {
    ledger.value = null
    toast(explainError(e, '失败账本读取失败').message, 'error')
  } finally {
    ledgerBusy.value = false
  }
}

async function clearLedger() {
  if (ledgerBusy.value) return
  ledgerBusy.value = true
  try {
    await api.failureLedgerClear()
    toast('本地失败记录已清空', 'success')
    await loadLedger()
  } catch (e) {
    toast(explainError(e, '清空失败').message, 'error')
  } finally {
    ledgerBusy.value = false
  }
}

onMounted(() => {
  runDiag()
  loadDiag()
  loadLedger()
})
</script>

<style scoped>
.diag-tools { display: flex; align-items: center; gap: 10px; margin-bottom: 12px; }
.diag-refresh {
  height: 28px; padding: 0 9px; border: 0; border-radius: 7px;
  background: transparent; color: var(--fg-dim); font: inherit; font-size: 12px; cursor: pointer;
}
.diag-refresh:hover:not(:disabled) { background: var(--bg-hover); color: var(--fg); }
.diag-refresh:disabled { opacity: .5; cursor: default; }
.diag-note { font-size: 11px; color: var(--fg-faint); }
.diag-muted { padding: 10px 0; font-size: 11.5px; color: var(--fg-faint); }
.diag-ok.ok { color: var(--ok); }
.diag-ok.bad { color: var(--bad); }
.diag-panel {
  max-width: 780px;
}
.diag-pre {
  margin: 0 0 10px;
  padding: 10px 11px;
  border: 1px solid var(--border-faint);
  border-radius: 9px;
  background: var(--bg-elev);
  font-family: var(--mono);
  font-size: 11px;
  line-height: 1.7;
  color: var(--fg-muted);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.diag-empty { margin: 0 0 10px; font-size: 11.5px; color: var(--fg-faint); }
.diag-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.diag-btn {
  padding: 5px 10px;
  border: 1px solid var(--border);
  border-radius: 7px;
  background: var(--bg-elev);
  color: var(--fg-muted);
  font-size: 11px;
  cursor: pointer;
}
.diag-btn:hover:not(:disabled) { color: var(--fg); border-color: var(--border-strong); }
.diag-btn:disabled { opacity: .45; cursor: default; }
.diag-btn.primary { color: var(--accent); border-color: var(--accent-line); background: var(--accent-soft); }
.diag-row {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 9px 0;
  border-bottom: 1px solid var(--border-faint);
  font-size: 12px;
}
.diag-row:last-child {
  border-bottom: 0;
}
.diag-name {
  color: var(--fg);
  width: 150px;
  flex: none;
}
.diag-detail {
  flex: 1;
  min-width: 0;
  color: var(--fg-dim);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.diag-ok {
  flex: none;
  font-family: var(--mono);
}
.chip-ok {
  color: var(--ok);
  border-color: var(--border);
  background: var(--ok-soft);
}
.chip-bad {
  color: var(--bad);
  border-color: var(--border);
  background: var(--bad-soft);
}
.fix-btn {
  flex: none;
  padding: 3px 10px;
  border-radius: 6px;
  font-size: 11px;
  background: var(--bg-elev);
  color: var(--fg);
  border: 1px solid var(--border-strong);
  cursor: pointer;
}
.fix-btn:hover {
  background: var(--bg-hover);
}
.fix-btn:disabled {
  opacity: 0.4;
  cursor: default;
}
.fix-msg {
  margin-top: 8px;
  font-size: 11.5px;
  line-height: 1.6;
}
.fix-msg.ok { color: var(--ok); }
.fix-msg.bad { color: var(--bad); }
</style>
