<template>
  <div class="page">
    <PageHeader icon="bolt" eyebrow="System · 诊断" title="诊断" subtitle="环境、依赖、隧道与近 24 小时异常的一键体检。">
      <template #meta>
        <span class="chip" :class="allOk === null ? 'chip-off'
                : allOk ? 'chip-ok' : 'chip-bad'">
          {{ allOk === null ? '待体检' : allOk ? '全部正常' : '有异常项' }}</span>
      </template>
    </PageHeader>

    <div class="flex gap-2 mb-4 items-center">
      <button @click="runDiag" :disabled="loading"
              class="px-3 py-1.5 rounded-lg text-sm bg-cyan-500/10 text-cyan-400
                     border border-cyan-500/25 hover:bg-cyan-500/20
                     disabled:opacity-40 transition-all">
        {{ loading ? '体检中…' : '▶ 一键体检' }}</button>
      <span v-if="updated" class="text-xs text-white/30">更新于 {{ updated }}</span>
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
        <span class="panel-link" style="cursor: default">/api/netdiag</span>
      </div>
      <div class="panel-body">
        <div v-for="s in steps" :key="s.step" class="diag-row">
          <span class="dot" :class="s.ok ? 'g' : 'r'"></span>
          <span class="diag-name">{{ s.step }}</span>
          <span class="diag-detail" :title="maskPaths(s.detail)">{{ maskPaths(s.detail) || '—' }}</span>
          <span class="diag-ok" :class="s.ok ? 'text-emerald-400' : 'text-red-400'">
            {{ s.ok ? '✓' : '✗' }}</span>
        </div>
        <div v-if="!steps.length" class="text-xs text-white/30 py-3">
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
        <span class="panel-link" style="cursor: default">/api/selfcheck · 可修复项一键处理</span>
      </div>
      <div class="panel-body">
        <div v-for="c in checks" :key="c.key" class="diag-row">
          <span class="dot" :class="c.ok ? 'g' : 'r'"></span>
          <span class="diag-name">{{ c.name }}</span>
          <span class="diag-detail" :title="maskPaths(c.detail)">{{ maskPaths(c.detail) || '—' }}</span>
          <button v-if="!c.ok && c.fixable" class="fix-btn"
                  :disabled="fixing[c.key]" @click="doFix(c)">
            {{ fixing[c.key] ? '修复中…' : '修复' }}</button>
          <span v-else class="diag-ok" :class="c.ok ? 'text-emerald-400' : 'text-red-400'">
            {{ c.ok ? '✓' : '需手动' }}</span>
        </div>
        <div v-if="!checks.length" class="text-xs text-white/30 py-3">
          点上方「一键体检」同时检查安装与配置项。
        </div>
        <div v-if="fixMsg" class="fix-msg" :class="fixOk ? 'ok' : 'bad'">{{ maskPaths(fixMsg) }}</div>
      </div>
    </section>
  </div>
</template>

<script setup>
// v2(2026-12-04): 占位壳升级为真实体检 — /api/netdiag 四项自检实时渲染
import { ref, onMounted } from 'vue'
import PageHeader from '../components/PageHeader.vue'
import InlineNotice from '../components/InlineNotice.vue'
import SkeletonBlock from '../components/SkeletonBlock.vue'
import { api } from '../api.js'
import { explainError } from '../utils/errors.js'
import { maskPaths } from '../utils/text.js'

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

onMounted(runDiag)
</script>

<style scoped>
.diag-panel {
  max-width: 780px;
}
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
  font-family: var(--mono);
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
