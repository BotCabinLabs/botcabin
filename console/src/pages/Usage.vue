<template>
  <div class="page">
<PageHeader
      icon="chart"
      eyebrow="Usage · 用量"
      title="会话与用量"
      subtitle="任务分布、成功率与模型消耗 —— 全部数据只留在本机。"
    >
      <template #meta>
        <span class="chip">窗口 · {{ usage.window_days || 7 }}D</span>
        <span class="chip chip-off">只读</span>
      </template>
    </PageHeader>

    <InlineNotice v-if="error" class="mb-4" type="error" title="用量数据没有加载"
                  :message="error" action-text="重试" @action="reload" />

    <!-- KPI:同一条外框 -->
    <section class="stat-strip">
      <KpiCard
        v-for="c in cards"
        :key="c.key"
        :label="c.label"
        :value="c.value"
        :unit="c.unit"
        :hint="c.hint"
        :badge="c.badge"
        :icon="c.icon"
        :tone="c.tone"
      />
    </section>

    <div class="usage-grid">
      <!-- C5 筛选条(执行体/天数/关键字) + CSV 导出(D8) -->
      <section class="panel filter-panel">
        <div class="flex gap-2 items-center flex-wrap text-sm">
          <span class="text-white/40 text-xs">筛选</span>
          <select v-model="fAgent" class="px-2 py-1 rounded-lg bg-white/5
                   border border-white/10 text-white/75 outline-none
                   focus:border-cyan-500/40 text-xs">
            <option value="">全部执行体</option>
            <option v-for="a in (usage.agents || [])" :key="a.agent"
                    :value="a.agent">{{ agentLabel(a.agent) }}</option>
          </select>
          <select v-model.number="fDays" @change="reload"
                  class="px-2 py-1 rounded-lg bg-white/5 border border-white/10
                         text-white/75 outline-none focus:border-cyan-500/40 text-xs">
            <option :value="7">近 7 天</option>
            <option :value="14">近 14 天</option>
            <option :value="30">近 30 天</option>
          </select>
          <input v-model="fKey" type="text" placeholder="关键字(模型/描述)…"
                 class="px-2.5 py-1 rounded-lg bg-white/5 border border-white/10
                        text-xs text-white/80 placeholder-white/25 outline-none
                        focus:border-cyan-500/40 w-44" />
          <button @click="exportCsv" class="ml-auto px-3 py-1 rounded-lg text-xs
                   bg-cyan-500/10 text-cyan-400 border border-cyan-500/25
                   hover:bg-cyan-500/20 transition-all">导出 CSV</button>
        </div>
      </section>

      <!-- 明细表:微大写表头 / 38px 行 / hover 左缘强调 -->
      <section class="panel usage-table">
        <div class="panel-head">
          <div class="ph-l">
            <span class="panel-title">按执行体聚合</span>
            <span class="count">{{ filteredAgents.length }}</span>
          </div>
          <span class="panel-link" style="cursor: default">SORT · TASKS ↓</span>
        </div>

        <div class="panel-body flush">
          <div class="tbl usage-tbl">
            <div class="tbl-head">
              <span>EXECUTOR</span>
              <span class="r">TASKS</span>
              <span class="r">OK / FAIL</span>
              <span class="r">RATE</span>
              <span class="r">AVG</span>
              <span class="r">FREE</span>
              <span class="r">CREDIT</span>
              <span>MODELS</span>
            </div>

            <template v-if="filteredAgents.length">
              <div v-for="row in filteredAgents" :key="row.agent" class="tbl-row">
                <span class="cell-name">{{ agentLabel(row.agent) }}</span>
                <span class="cell-num">{{ row.tasks }}</span>
                <span class="r pair">
                  <span class="cell-ok">{{ row.ok }}</span>
                  <span class="slash">/</span>
                  <span class="cell-bad">{{ row.fail }}</span>
                </span>
                <span class="r rate">
                  <span class="cell-num">{{ Math.round((row.ok_rate || 0) * 100) }}%</span>
                  <span class="meter" :class="rateTone(row.ok_rate)">
                    <i :style="{ width: pct(row.ok_rate) + '%' }"></i>
                  </span>
                </span>
                <span class="cell-num">{{ row.avg_seconds }}<em class="unit">s</em></span>
                <span class="cell-num dim">{{ row.free }}</span>
                <span class="cell-num credit" :title="row.credit_measured ? `已计量 ${row.credit_n} 单` : '该执行体回复不含用量, 无法计量(不是零消耗)'">{{ row.credit_measured ? fmtCredits(row.credit_sum) : '未计量' }}</span>
                <span class="models">
                  <template v-if="topModels(row).length">
                    <span
                      v-for="m in topModels(row)"
                      :key="m[0]"
                      class="mchip"
                      :title="`${m[0]} × ${m[1]}`"
                    >
                      <b>{{ m[0] }}</b><em>×{{ m[1] }}</em>
                    </span>
                    <span v-if="restModels(row) > 0" class="mchip more">+{{ restModels(row) }}</span>
                  </template>
                  <span v-else class="cell-dash">—</span>
                </span>
              </div>
            </template>

            <div v-else class="empty">
              <b>近 {{ usage.window_days || 7 }} 天还没有任务记录</b>
              执行体跑过任务后,这里会按执行体汇总。
            </div>
          </div>

          <div class="table-note">
            <span>近 {{ usage.window_days || 7 }} 天</span>
            <i class="sep"></i>
            <span>共 {{ usage.total || 0 }} 单</span>
            <template v-if="usage.excluded_test">
              <i class="sep"></i>
              <span :title="'run_cases/A6 校准会以测试名落账且全部失败, 不计入真实执行体成功率'">已剔除测试流量 {{ usage.excluded_test }} 单</span>
            </template>
            <i class="sep"></i>
            <span>会话原文仅存本机</span>
          </div>
        </div>
      </section>

      <!-- 额度窗口(magpie 接线: 统一 schema, per 账号) -->
      <section v-if="qw.accounts.length" class="panel quota-panel">
        <div class="panel-head">
          <div class="ph-l">
            <span class="panel-title">额度窗口</span>
            <span class="count">{{ qw.accounts.length }}</span>
          </div>
          <span class="panel-link" style="cursor: default">统一额度 schema · 原生优先</span>
        </div>
        <div class="panel-body">
          <div class="qw-grid">
            <div v-for="acc in qw.accounts" :key="acc.id" class="qw-card">
              <div class="qw-head">
                <span class="qw-provider">{{ acc.name || acc.provider }}</span>
                <span class="qw-user" :title="acc.user">{{ acc.user }}</span>
                <span class="qw-plan">{{ acc.plan }}</span>
              </div>
              <div v-for="w in acc.windows" :key="w.name" class="qw-win">
                <div class="qw-win-line">
                  <span class="qw-name">{{ w.name }}</span>
                  <span class="qw-display">{{ w.display }}</span>
                  <span class="qw-pct" :class="quotaTone(w)">{{ quotaPctLabel(w) }}</span>
                </div>
                <span class="qw-bar" :title="quotaHint(w)"><i :style="{ width: quotaBarWidth(w) + '%' }"
                    :class="quotaTone(w)"></i></span>
                <!-- v2.11: 明示"已用/剩余"与数据新鲜度 —— 此前 "7300/7300" 满格
                     进度条实为额度耗尽, 极易读成余额满格 -->
                <div class="qw-sub">{{ quotaHint(w) }}<em v-if="relTime(acc.read_at) !== '—'" class="qw-readat">数据时间 {{ relTime(acc.read_at) }}</em></div>
              </div>
            </div>
          </div>
          <!-- 签到状态 -->
          <div v-if="qw.checkins.length" class="qw-checkins">
            <span v-for="c in qw.checkins" :key="c.provider" class="qw-chip"
                  :class="c.outcome === 'done' || c.outcome === 'claimed' ? 'ok'
                          : c.outcome === 'inactive' ? 'dim' : 'warn'">
              {{ c.provider }} 签到 {{ checkinLabel(c) }}
              <i v-if="c.streak">连{{ c.streak }}</i>
            </span>
          </div>
        </div>
      </section>

      <!-- 模型分布 -->
      <section class="panel models-panel">
        <div class="panel-head">
          <div class="ph-l">
            <span class="panel-title">模型调用分布</span>
            <span class="count">{{ modelRank.length }}</span>
          </div>
          <span class="panel-link" style="cursor: default">TOP 6</span>
        </div>

        <div class="panel-body models-body">
          <template v-if="modelRank.length">
            <div v-for="(m, i) in modelRank" :key="m.name" class="model-row">
              <div class="model-line">
                <span class="model-rank">{{ String(i + 1).padStart(2, '0') }}</span>
                <span class="model-name" :title="m.name">{{ m.name }}</span>
                <span class="model-count">{{ m.count }}</span>
              </div>
              <span class="model-bar">
                <i :class="{ top: i === 0 }" :style="{ width: m.pct + '%' }"></i>
              </span>
            </div>
            <div class="model-note">
              按全部执行体的模型调用次数汇总 · 仅统计本窗口
            </div>
          </template>
          <div v-else class="empty">
            <b>没有模型调用记录</b>
            本窗口内暂无数据。
          </div>
        </div>
      </section>
    </div>
  </div>
</template>

<script setup>
import { ref, onMounted, computed } from 'vue'
import { api } from '../api.js'
import PageHeader from '../components/PageHeader.vue'
import KpiCard from '../components/KpiCard.vue'
import InlineNotice from '../components/InlineNotice.vue'
import { num as fmtNum, credits as fmtCredits, pct as fmtPct, usedPct, relTime } from '../utils/fmt.js'
import { agentLabel } from '../utils/agents.js'
import { explainError } from '../utils/errors.js'
import { toast } from '../feedback.js'

const usage = ref({})
const qw = ref({ accounts: [], checkins: [] })
const error = ref('')

// 额度窗口语义(v2.11): 后端给 amount(已用)/limit(上限)/used_pct(已用%)/
// remaining(剩余, 可为 null=无上限字段)。进度条一律表示"已用占比";
// 余额型(无上限)不画条, 只标"余额"。耗尽用红色, 与"满格"明确区分。
const quotaTone = w => {
  if (w.exhausted || (w.used_pct != null && w.used_pct >= 100)) return 'exhausted'
  if (w.used_pct != null && w.used_pct >= 90) return 'warn'
  return ''
}
const quotaPctLabel = w => (w.used_pct == null ? '余额' : `已用 ${Math.round(w.used_pct)}%`)
const quotaBarWidth = w => (w.used_pct == null ? 0 : Math.min(100, w.used_pct))
const quotaHint = w => {
  const unit = w.unit || 'credits'
  if (w.used_pct == null) {
    return w.remaining != null
      ? `剩余 ${fmtCredits(w.remaining)} ${unit} · 无上限字段`
      : '暂无上限数据'
  }
  const amt = w.amount != null ? fmtCredits(w.amount) : '—'
  const lim = w.limit != null ? ` / ${fmtNum(w.limit)}` : ''
  const rem = w.remaining != null ? ` · 剩 ${fmtCredits(Math.max(0, w.remaining))}` : ''
  return `已用 ${amt}${lim}${rem}`
}

const checkinLabel = c => {
  if (c.outcome === 'claimed') return c.credit != null ? `+${c.credit}` : '✓'
  if (c.outcome === 'done') return '✓'
  if (c.outcome === 'failed') return '失败'
  if (c.outcome === 'inactive') return '未开通'
  return c.outcome
}

const stats = computed(() => {
  const list = usage.value.agents || []
  const total = usage.value.total || 0
  const okSum = list.reduce((s, a) => s + (a.ok || 0), 0)
  const freeSum = list.reduce((s, a) => s + (a.free || 0), 0)
  const creditSum = list.reduce((s, a) => s + (a.credit_sum || 0), 0)
  return {
    total,
    okSum,
    freeSum,
    creditSum,
    successRate: total ? Math.round((okSum / total) * 100) : null,
    freeRatio: total ? Math.round((freeSum / total) * 100) : null,
    avgCredit: total ? creditSum / total : 0
  }
})

// 统一格式化层(fmt.js): 本页不再自写口径
const fmt = fmtNum

const cards = computed(() => {
  const s = stats.value
  const win = usage.value.window_days || fDays.value
  return [
    {
      key: 'total',
      label: '总单量',
      value: fmt(s.total),
      unit: '',
      hint: `近 ${win} 天 · 全部执行体`,
      badge: `${win}D`,
      icon: 'pulse',
      tone: ''
    },
    {
      key: 'rate',
      label: '成功率',
      value: s.successRate === null ? '—' : s.successRate,
      unit: s.successRate === null ? '' : '%',
      hint: s.total ? `${s.okSum} OK · ${s.total - s.okSum} FAIL` : '本窗口暂无任务',
      badge: '',
      icon: 'check',
      tone: s.successRate === null ? '' : 'is-ok'
    },
    {
      key: 'free',
      label: '免费单',
      value: fmt(s.freeSum),
      unit: '',
      hint: s.total ? `占总单量 ${s.freeRatio}%` : '—',
      badge: '',
      icon: 'spark',
      tone: ''
    },
    {
      key: 'credit',
      label: '总消耗',
      value: fmtCredits(s.creditSum),
      unit: '',
      hint: s.total ? `均 ${fmtCredits(s.avgCredit)} / 单` : '—',
      badge: '',
      icon: 'coins',
      tone: ''
    }
  ]
})

// 把各执行体的 models 计数汇总成全局模型排行(纯派生,不新增接口)
const modelRank = computed(() => {
  const map = {}
  for (const a of usage.value.agents || []) {
    for (const [name, n] of Object.entries(a.models || {})) {
      map[name] = (map[name] || 0) + (Number(n) || 0)
    }
  }
  const rows = Object.entries(map)
    .sort((a, b) => b[1] - a[1])
    .slice(0, 6)
  const max = rows.length ? rows[0][1] : 0
  return rows.map(([name, count]) => ({
    name,
    count,
    pct: max ? Math.round((count / max) * 100) : 0
  }))
})

function pct(v) {
  const n = Math.round((Number(v) || 0) * 100)
  return Math.min(100, Math.max(0, n))
}

function rateTone(v) {
  const n = (Number(v) || 0) * 100
  if (n >= 95) return 'is-ok'
  if (n >= 80) return ''
  return 'is-warn'
}

function modelEntries(row) {
  return Object.entries(row && row.models ? row.models : {}).sort((a, b) => b[1] - a[1])
}

// 行内只展示占比最高的模型 + 剩余数量芯片:列宽固定,任何名字都不会被截半
function topModels(row) {
  return modelEntries(row).slice(0, 1)
}
function restModels(row) {
  return Math.max(0, modelEntries(row).length - 1)
}

// C5 筛选(执行体/天数/关键字) + CSV 导出(D8, 2026-12-02)
const fAgent = ref('')
const fDays = ref(7)
const fKey = ref('')

const filteredAgents = computed(() => {
  let list = usage.value.agents || []
  if (fAgent.value) list = list.filter(a => a.agent === fAgent.value)
  if (fKey.value.trim()) {
    const k = fKey.value.trim().toLowerCase()
    list = list.filter(a =>
      (a.agent || '').toLowerCase().includes(k) ||
      Object.keys(a.models || {}).some(m => m.toLowerCase().includes(k)))
  }
  return list
})

function exportCsv() {
  const q = new URLSearchParams({ days: String(fDays.value) })
  if (fAgent.value) q.set('agent', fAgent.value)
  if (fKey.value.trim()) q.set('key', fKey.value.trim())
  const w = window.open('/api/sessions/export?' + q.toString(), '_blank')
  if (!w) toast('浏览器拦截了下载窗口，请允许弹窗后重试', 'warn', 5000)
}

async function reload() {
  error.value = ''
  try {
    usage.value = await api.usage(fDays.value)
  } catch (e) {
    error.value = explainError(e, '用量数据没有加载').message
  }
  try {
    const r = await fetch('/api/quota-windows')
    if (r.ok) qw.value = await r.json()
  } catch { /* magpie 未装时空态 */ }
}

onMounted(reload)
</script>

<style scoped>
.usage-grid {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 12px;
  align-items: start;
}
.filter-panel,
.quota-panel {
  grid-column: 1 / -1;
}

/* 列宽:名称弹性,数值列固定,模型列吃掉剩余 */
.usage-tbl {
  --cols: minmax(120px, 1.1fr) 54px 76px 104px 58px 52px 68px minmax(150px, 1.5fr);
}
.usage-tbl .tbl-head {
  position: static;
}
.pair {
  display: inline-flex;
  align-items: baseline;
  gap: 3px;
  justify-self: end;
}
.slash {
  color: var(--fg-faint);
  font-family: var(--mono);
  font-size: 10px;
}
.rate {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  justify-self: end;
}
.unit {
  font-style: normal;
  font-size: 9.5px;
  color: var(--fg-faint);
  margin-left: 1px;
}
.cell-num.dim {
  color: var(--fg-dim);
}
.cell-num.credit {
  color: var(--fg);
}

.models {
  display: flex;
  align-items: center;
  gap: 4px;
  min-width: 0;
  overflow: hidden;
}
.mchip.more {
  color: var(--fg-faint);
  border-style: dashed;
  background: transparent;
}

/* ---- 模型排行 ---- */
.models-panel {
  position: sticky;
  top: 8px;
}
.model-row {
  padding: 9px 0 10px;
}
.model-row + .model-row {
  border-top: 1px solid var(--border-faint);
}
.model-row:first-child {
  padding-top: 2px;
}
.model-line {
  display: flex;
  align-items: baseline;
  gap: 8px;
  margin-bottom: 7px;
  min-width: 0;
}
.model-rank {
  font-family: var(--mono);
  font-size: 9px;
  color: var(--fg-faint);
  flex: none;
}
.model-name {
  flex: 1;
  min-width: 0;
  font-family: var(--mono);
  font-size: 10.5px;
  color: var(--fg-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.model-count {
  flex: none;
  font-family: var(--mono);
  font-variant-numeric: tabular-nums;
  font-size: 10.5px;
  color: var(--fg);
}
.model-bar {
  display: block;
  height: 2px;
  border-radius: 1px;
  background: rgb(var(--ink) / 0.06);
  overflow: hidden;
}
.model-bar i {
  display: block;
  height: 100%;
  border-radius: 1px;
  background: rgb(var(--ink) / 0.34);
  transition: width 0.45s var(--ease);
}
.model-bar i.top {
  background: var(--accent);
}
.model-note {
  margin-top: 12px;
  padding-top: 10px;
  border-top: 1px solid var(--border-faint);
  font-family: var(--mono);
  font-size: 9.5px;
  line-height: 1.7;
  letter-spacing: 0.02em;
  color: var(--fg-faint);
}

/* ---- 额度窗口(magpie 接线) ---- */
.qw-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(240px, 1fr));
  gap: 10px;
}
.qw-card {
  padding: 13px 14px;
  border: 1px solid var(--border);
  border-radius: 12px;
  background: var(--bg-elev);
}
.qw-head {
  display: flex;
  align-items: baseline;
  gap: 6px;
  margin-bottom: 10px;
  min-width: 0;
}
.qw-provider {
  font-size: 12px;
  color: var(--fg);
  font-weight: 600;
  flex: none;
}
.qw-user {
  font-family: var(--mono);
  font-size: 10px;
  color: var(--fg-dim);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  min-width: 0;
}
.qw-plan {
  margin-left: auto;
  flex: none;
  font-size: 9.5px;
  color: var(--fg-faint);
}
.qw-win {
  margin-top: 6px;
}
.qw-win-line {
  display: flex;
  align-items: baseline;
  gap: 6px;
  font-family: var(--mono);
  font-size: 10px;
}
.qw-name {
  color: var(--fg-muted);
  flex: none;
  white-space: nowrap;
}
.qw-display {
  color: var(--fg-dim);
  margin-left: auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.qw-unit {
  font-style: normal;
  font-size: 9px;
  color: var(--fg-faint);
  margin-left: 3px;
}
.qw-pct {
  color: var(--fg);
  flex: none;
  min-width: 40px;
  text-align: right;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
.qw-pct.warn {
  color: var(--warn);
}
.qw-pct.exhausted {
  color: var(--bad);
}
.qw-sub {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 4px;
  font-size: 10px;
  color: var(--fg-faint);
}
.qw-readat {
  font-style: normal;
  opacity: 0.8;
}
.qw-bar {
  display: block;
  height: 2px;
  margin-top: 4px;
  border-radius: 1px;
  background: rgb(var(--ink) / 0.06);
  overflow: hidden;
}
.qw-bar i {
  display: block;
  height: 100%;
  background: var(--accent);
  opacity: 0.75;
  transition: width 0.45s var(--ease);
}
.qw-bar i.warn {
  background: var(--warn);
}
.qw-bar i.exhausted {
  background: var(--bad);
}
.qw-checkins {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
  margin-top: 12px;
  padding-top: 10px;
  border-top: 1px solid var(--border-faint);
}
.qw-chip {
  font-family: var(--mono);
  font-size: 9.5px;
  padding: 2px 8px;
  border-radius: 99px;
  border: 1px solid var(--border-faint);
  color: var(--fg-dim);
}
.qw-chip i {
  font-style: normal;
  opacity: 0.6;
  margin-left: 3px;
}
.qw-chip.ok {
  color: var(--ok);
  border-color: var(--border);
  background: var(--ok-soft);
}
.qw-chip.warn {
  color: var(--warn);
  border-color: var(--border);
  background: var(--warn-soft);
}
.qw-chip.dim {
  color: var(--fg-faint);
}

/* 只有宽屏才并排:1380 以下表格独占一行,避免列被压扁 */
@media (min-width: 1380px) {
  .usage-grid {
    grid-template-columns: minmax(0, 1fr) 296px;
  }
  /* 额度窗口整行放到底部，让表格与模型分布并排，避免首页右侧留空 */
  .filter-panel { grid-row: 1; }
  .usage-table { grid-row: 2; grid-column: 1; }
  .models-panel { grid-row: 2; grid-column: 2; }
  .quota-panel { grid-row: 3; }
}
/* 单列时模型排行改成两栏,避免一根 800px 的长条 */
@media (max-width: 1379px) {
  .models-panel {
    position: static;
  }
  .models-body {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    column-gap: 28px;
  }
  .models-body .model-row {
    padding: 7px 0;
  }
  .models-body .model-row + .model-row {
    border-top: 0;
  }
  .models-body .model-row:nth-child(n + 3) {
    border-top: 1px solid var(--border-faint);
  }
  .models-body .model-row:first-child {
    padding-top: 7px;
  }
  .models-body .model-note {
    grid-column: 1 / -1;
  }
}
/* 再窄就收起模型列,芯片绝不半截 */
@media (max-width: 1099px) {
  .usage-tbl {
    --cols: minmax(110px, 1.2fr) 50px 72px 96px 54px 48px 62px;
  }
  .usage-tbl .models,
  .usage-tbl .tbl-head span:nth-child(8) {
    display: none;
  }
}
@media (max-width: 720px) {
  .models-body {
    grid-template-columns: minmax(0, 1fr);
  }
  .models-body .model-row:nth-child(n + 2) {
    border-top: 1px solid var(--border-faint);
  }
  .usage-tbl {
    --cols: minmax(96px, 1fr) 46px 66px 84px 50px 44px 58px;
  }
}
</style>
