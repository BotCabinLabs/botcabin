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

    <!-- beta.5 增补 #4: 趋势与执行体健康 -->
    <section class="panel health-panel" aria-label="趋势与执行体健康">
      <div class="panel-head">
        <div class="ph-l">
          <span class="panel-title">趋势与执行体健康</span>
          <span class="count">近 {{ insDays }} 天</span>
        </div>
        <div class="hab-range" role="group" aria-label="洞察时间范围">
          <button v-for="d in [7, 14, 30]" :key="d" type="button"
                  class="hab-btn" :class="{ on: insDays === d }"
                  @click="setInsDays(d)">{{ d }} 天</button>
        </div>
      </div>
      <div class="panel-body health-body">
        <InlineNotice v-if="insError" type="error" title="趋势数据加载失败"
                      :message="insError" action-text="重试" @action="loadTrends" />
        <div v-else-if="insLoading && !trends" class="ins-muted">正在汇总趋势…</div>
        <template v-else-if="trends">
          <div class="health-grid">
            <div class="trend-block">
              <div class="trend-head">
                <span>任务趋势</span>
                <small>完成 {{ trends.summary.done }} · 失败 {{ trends.summary.failed }}</small>
              </div>
              <div v-if="(trends.series || []).length" class="trend-bars">
                <div v-for="d in trends.series" :key="d.full_date" class="trend-col"
                     :title="`${d.full_date}: ${d.total} 单 · 完成 ${d.done} · 失败 ${d.failed}`">
                  <div class="trend-stack">
                    <i class="seg done" :style="{ height: trendPct(d.done) + '%' }"></i>
                    <i class="seg bad" :style="{ height: trendPct(d.failed) + '%' }"></i>
                  </div>
                  <span class="trend-lbl">{{ (d.date || '').slice(3) }}</span>
                </div>
              </div>
              <div v-else class="ins-muted">窗口内暂无任务</div>
            </div>
            <div class="trend-block">
              <div class="trend-head">
                <span>消耗趋势</span>
                <small>仅统计可计量 credits</small>
              </div>
              <div v-if="(trends.series || []).length" class="trend-bars">
                <div v-for="d in trends.series" :key="'c-' + d.full_date" class="trend-col"
                     :title="`${d.full_date}: ${d.credits} credits (${d.credit_n} 单)`">
                  <div class="trend-stack">
                    <i class="seg credit" :style="{ height: creditPct(d.credits) + '%' }"></i>
                  </div>
                  <span class="trend-lbl">{{ (d.date || '').slice(3) }}</span>
                </div>
              </div>
              <div v-else class="ins-muted">窗口内暂无计量</div>
            </div>
            <div class="trend-block fail-block">
              <div class="trend-head">
                <span>失败原因 Top</span>
                <small>窗口内</small>
              </div>
              <div v-if="(trends.failure_top || []).length" class="fail-list">
                <div v-for="f in trends.failure_top" :key="f.code" class="fail-row">
                  <span class="fail-lbl" :title="f.label">{{ f.label }}</span>
                  <span class="fail-code mono">{{ f.code }}</span>
                  <b>{{ f.count }}</b>
                </div>
              </div>
              <div v-else class="ins-muted">窗口内没有失败记录</div>
              <div class="ck-line">
                签到 {{ trends.checkins.ok }}/{{ trends.checkins.total }} 成功 · 今日 {{ trends.checkins.today_ok }}/{{ trends.checkins.today_total }}
              </div>
            </div>
          </div>
          <div v-if="(trends.agents || []).length" class="agent-health">
            <div class="trend-head">
              <span>执行体健康</span>
              <small>任务表现 · 错误账本 · 最近签到</small>
            </div>
            <div class="ah-grid">
              <div v-for="a in trends.agents" :key="a.agent" class="ah-card">
                <div class="ah-top">
                  <b>{{ agentLabel(a.agent) }}</b>
                  <span class="ah-dot" :class="healthTone(a)"></span>
                </div>
                <div class="ah-meta">
                  <span>{{ a.tasks }} 单</span>
                  <span v-if="a.success_rate != null">成功率 {{ a.success_rate }}%</span>
                  <span v-else>暂无已完成任务</span>
                </div>
                <div class="ah-meta">
                  <span>{{ a.health_code || '无错误账本记录' }}</span>
                  <span v-if="a.watchdog_state">{{ a.watchdog_state }}</span>
                </div>
                <div class="ah-ck" :class="{ ok: a.checkin && a.checkin.ok, bad: a.checkin && !a.checkin.ok }">
                  <template v-if="a.checkin">
                    签到 {{ a.checkin.day }} · {{ a.checkin.ok ? (a.checkin.already ? '已签' : '成功') : '失败' }}
                  </template>
                  <template v-else>暂无签到记录</template>
                </div>
              </div>
            </div>
          </div>
        </template>
      </div>
    </section>

    <div class="usage-grid">
      <!-- C5 筛选条(执行体/天数/关键字) + CSV 导出(D8) -->
      <section class="panel filter-panel">
        <div class="usage-filter">
          <span class="uf-label">筛选</span>
          <select v-model="fAgent" class="uf-input">
            <option value="">全部执行体</option>
            <option v-for="a in (usage.agents || [])" :key="a.agent"
                    :value="a.agent">{{ agentLabel(a.agent) }}</option>
          </select>
          <select v-model.number="fDays" @change="reload" class="uf-input">
            <option :value="7">近 7 天</option>
            <option :value="14">近 14 天</option>
            <option :value="30">近 30 天</option>
          </select>
          <input v-model="fKey" type="text" placeholder="关键字（模型 / 描述）…"
                 class="uf-input uf-key" />
          <button @click="exportCsv" class="uf-export">导出 CSV</button>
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
              <div v-if="acc.refreshing && !(acc.windows && acc.windows.length)"
                   class="qw-win">
                <div class="qw-sub">读取中…（后台刷新，稍后自动更新）</div>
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

      <!-- beta.4 E4/大道至简：本地聚合统计与导出统一归入「会话与用量」，首页只保留入口链接 -->
      <section class="panel insights-panel" aria-label="本地统计与导出">
        <div class="panel-head">
          <div class="ph-l">
            <span class="panel-title">本地统计与导出</span>
            <span class="count">近 7 天</span>
          </div>
          <span class="panel-link" style="cursor: default">仅聚合计数 · 本机</span>
        </div>
        <div class="panel-body">
          <div v-if="insightsError" class="ins-err" role="alert">
            {{ insightsError }}
            <button type="button" class="ins-retry" @click="loadInsights">重试</button>
          </div>
          <div v-else-if="insightsLoading" class="ins-muted">加载中…</div>
          <div v-else-if="insights" class="ins-body">
            <div class="ins-grid">
              <div><span>任务</span><b>{{ insights.tasks.total }}</b></div>
              <div><span>成功率</span><b>{{ insights.tasks.success_rate == null ? '—' : insights.tasks.success_rate + '%' }}</b></div>
              <div><span>平均耗时</span><b>{{ insights.tasks.avg_wait_s == null ? '—' : insights.tasks.avg_wait_s + 's' }}</b></div>
              <div><span>签到成功</span><b>{{ insights.checkins.ok }}/{{ insights.checkins.total }}</b></div>
            </div>
            <div v-if="insights.tasks.failures.length" class="ins-row">
              <span class="ins-k">失败原因</span>
              <span v-for="f in insights.tasks.failures.slice(0, 6)" :key="f.code"
                    class="ins-tag" :title="f.code">{{ f.label || f.code }} ×{{ f.count }}</span>
            </div>
            <div v-if="insights.model_sources.length" class="ins-row">
              <span class="ins-k">模型来源</span>
              <span v-for="m in insights.model_sources" :key="m.key"
                    class="ins-tag">{{ m.key }} ×{{ m.count }}</span>
            </div>
            <div v-if="insights.checkins.by_agent.length" class="ins-row">
              <span class="ins-k">签到明细</span>
              <span v-for="c in insights.checkins.by_agent" :key="c.agent"
                    class="ins-tag">{{ c.agent }} 成{{ c.ok }}/{{ c.total }}</span>
            </div>
            <div v-if="insights.event_details && insights.event_details.dispatch_funnel && (insights.event_details.dispatch_funnel.home_views || insights.event_details.dispatch_funnel.dispatch_submit)"
                 class="ins-row">
              <span class="ins-k">首页派发漏斗</span>
              <span class="ins-tag">首页访问 ×{{ insights.event_details.dispatch_funnel.home_views || 0 }}</span>
              <span class="ins-tag">聚焦输入 ×{{ insights.event_details.dispatch_funnel.dispatch_focus || 0 }}</span>
              <span class="ins-tag">打开模型 ×{{ insights.event_details.dispatch_funnel.model_picker_open || 0 }}</span>
              <span class="ins-tag">选定模型 ×{{ insights.event_details.dispatch_funnel.model_select || 0 }}</span>
              <span class="ins-tag">提交 ×{{ insights.event_details.dispatch_funnel.dispatch_submit || 0 }}</span>
              <span class="ins-tag">创建成功 ×{{ insights.event_details.dispatch_funnel.dispatch_created || 0 }}</span>
              <span v-if="insights.event_details.dispatch_funnel.dispatch_rejected" class="ins-tag">拒绝 ×{{ insights.event_details.dispatch_funnel.dispatch_rejected }}</span>
              <span v-if="insights.event_details.dispatch_funnel.dispatch_failed" class="ins-tag">失败 ×{{ insights.event_details.dispatch_funnel.dispatch_failed }}</span>
            </div>
            <div v-if="(insights.event_details && insights.event_details.dispatch_results || []).length"
                 class="ins-row">
              <span class="ins-k">派发结果</span>
              <span v-for="e in insights.event_details.dispatch_results" :key="e.key"
                    class="ins-tag">{{ e.key }} ×{{ e.count }}</span>
            </div>
            <div v-if="(insights.event_details && insights.event_details.route_modes || []).length"
                 class="ins-row">
              <span class="ins-k">路由模式</span>
              <span v-for="e in insights.event_details.route_modes" :key="e.key"
                    class="ins-tag">{{ e.key }} ×{{ e.count }}</span>
            </div>
            <div v-if="(insights.event_details && insights.event_details.model_groups || []).length"
                 class="ins-row">
              <span class="ins-k">模型来源组</span>
              <span v-for="e in insights.event_details.model_groups.slice(0, 8)" :key="e.key"
                    class="ins-tag">{{ e.key }} ×{{ e.count }}</span>
            </div>
            <div v-if="(insights.event_details && insights.event_details.model_families || []).length"
                 class="ins-row">
              <span class="ins-k">模型家族</span>
              <span v-for="e in insights.event_details.model_families.slice(0, 8)" :key="e.key"
                    class="ins-tag">{{ e.key }} ×{{ e.count }}</span>
            </div>
            <div v-if="(insights.event_details && insights.event_details.task_actions || []).length"
                 class="ins-row">
              <span class="ins-k">常用动作</span>
              <span v-for="e in insights.event_details.task_actions.slice(0, 8)" :key="e.key"
                    class="ins-tag">{{ e.key }} ×{{ e.count }}</span>
            </div>
            <div v-if="(insights.event_details && insights.event_details.thinking_levels || []).length"
                 class="ins-row">
              <span class="ins-k">思考档位</span>
              <span v-for="e in insights.event_details.thinking_levels.slice(0, 8)" :key="e.key"
                    class="ins-tag">{{ e.key }} ×{{ e.count }}</span>
            </div>
            <div v-if="(insights.event_details && insights.event_details.update_funnel || []).length"
                 class="ins-row">
              <span class="ins-k">更新检查</span>
              <span v-for="e in insights.event_details.update_funnel.slice(0, 6)" :key="e.key"
                    class="ins-tag">{{ e.key }} ×{{ e.count }}</span>
            </div>
            <div v-if="insights.events.length" class="ins-row">
              <span class="ins-k">事件计数</span>
              <span v-for="e in insights.events.slice(0, 8)" :key="e.key"
                    class="ins-tag">{{ e.key }} ×{{ e.count }}</span>
            </div>
            <div v-if="(insights.event_details && insights.event_details.ui_errors || []).length"
                 class="ins-row">
              <span class="ins-k">界面错误</span>
              <span v-for="e in insights.event_details.ui_errors.slice(0, 6)" :key="e.key"
                    class="ins-tag">{{ e.key }} ×{{ e.count }}</span>
            </div>
            <a class="ins-export" href="/api/local_insights/export.csv?days=7" download>
              导出 CSV（仅聚合计数）
            </a>
          </div>
        </div>
      </section>
    </div>
  </div>
</template>

<script setup>
import { ref, onMounted, onUnmounted, computed } from 'vue'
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

let quotaTimer = null
let quotaRetry = 0
async function loadQuota() {
  if (quotaTimer) { clearTimeout(quotaTimer); quotaTimer = null }
  const ctl = new AbortController()
  const timer = setTimeout(() => ctl.abort(), 12000)
  try {
    const r = await fetch('/api/quota-windows', { signal: ctl.signal })
    if (r.ok) {
      qw.value = await r.json()
      const accounts = (qw.value && qw.value.accounts) || []
      const refreshing = accounts.some(a => a && a.refreshing)
      if (refreshing && quotaRetry < 10) {
        quotaRetry += 1
        quotaTimer = setTimeout(loadQuota, 3000)
      } else if (!refreshing) {
        quotaRetry = 0
      }
    }
  } catch { /* 未装/超时/读取失败时保留上次额度卡 */ } finally {
    clearTimeout(timer)
  }
}

async function reload() {
  error.value = ''
  try {
    usage.value = await api.usage(fDays.value)
  } catch (e) {
    error.value = explainError(e, '用量数据没有加载').message
  }
  quotaRetry = 0
  await loadQuota()
}

const insights = ref(null)
const insightsLoading = ref(false)
const insightsError = ref('')
let insightsRequested = false
async function loadInsights() {
  if (insightsLoading.value) return
  insightsRequested = true
  insightsLoading.value = true
  insightsError.value = ''
  try {
    const r = await api.localInsights(7)
    if (!r || r.ok === false) throw new Error((r && r.message) || '加载失败')
    insights.value = r
  } catch (e) {
    insightsError.value = (e && e.message) || '本地统计加载失败'
  } finally {
    insightsLoading.value = false
  }
}

// beta.5 增补 #4: 趋势 + 失败 Top + 执行体健康
const trends = ref(null)
const insLoading = ref(false)
const insError = ref('')
const insDays = ref(7)
const trendMax = computed(() => {
  const s = (trends.value && trends.value.series) || []
  return Math.max(1, ...s.map(d => Number(d.done || 0) + Number(d.failed || 0)))
})
const creditMax = computed(() => {
  const s = (trends.value && trends.value.series) || []
  return Math.max(1, ...s.map(d => Number(d.credits || 0)))
})
function trendPct(n) {
  const v = (Number(n) || 0) * 100 / trendMax.value
  return v > 0 ? Math.max(3, Math.min(100, v)) : 0
}
function creditPct(n) {
  const v = (Number(n) || 0) * 100 / creditMax.value
  return v > 0 ? Math.max(3, Math.min(100, v)) : 0
}
function healthTone(a) {
  const st = String(a.watchdog_state || '')
  if (st === 'login' || st === 'error' || a.health_ok === false) return 'bad'
  if (st === 'not_running' || st === 'no_cdp') return 'idle'
  if (a.health_ok === true) return 'ok'
  return 'idle'
}
async function loadTrends() {
  if (insLoading.value) return
  const d = insDays.value
  insLoading.value = true
  insError.value = ''
  try {
    const r = await api.insights(d)
    if (!r || r.ok === false) throw new Error((r && r.message) || '加载失败')
    if (d !== insDays.value) return
    trends.value = r
  } catch (e) {
    if (d === insDays.value) {
      insError.value = explainError(e, '趋势数据加载失败').message
    }
  } finally {
    insLoading.value = false
  }
}
function setInsDays(d) {
  if (insDays.value === d) return
  insDays.value = d
  loadTrends()
}

onMounted(() => {
  reload()
  loadInsights()
  loadTrends()
})
onUnmounted(() => { if (quotaTimer) clearTimeout(quotaTimer) })
</script>

<style scoped>
.usage-grid {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  gap: 12px;
  align-items: start;
}
.filter-panel,
.quota-panel,
.insights-panel {
  grid-column: 1 / -1;
}
.usage-filter {
  display: flex; align-items: center; gap: 8px; flex-wrap: wrap;
  padding: 10px 12px;
}
.uf-label { font-size: 11px; color: var(--fg-faint); }
.uf-input {
  height: 30px; padding: 0 9px; border: 1px solid var(--border-faint);
  border-radius: 7px; background: transparent; color: var(--fg);
  font: inherit; font-size: 12px; outline: none;
}
.uf-input:focus { border-color: var(--border-strong); }
.uf-key { width: 210px; }
.uf-key::placeholder { color: var(--fg-faint); }
.uf-export {
  margin-left: auto; height: 30px; padding: 0 8px; border: 0; border-radius: 7px;
  background: transparent; color: var(--fg-dim); font: inherit; font-size: 12px;
  cursor: pointer;
}
.uf-export:hover { color: var(--fg); background: var(--bg-hover); }
.usage-tbl .tbl-head span {
  font-family: var(--sans); font-size: 10.5px; font-weight: 400;
  letter-spacing: 0.02em; color: var(--fg-faint);
}
.qw-grid { gap: 18px; }
.qw-card {
  border: 0; border-top: 1px solid var(--border-faint); border-radius: 0;
  background: transparent; padding: 12px 0 0;
}
@media (max-width: 720px) {
  .uf-key { width: 100%; }
  .uf-export { margin-left: 0; }
}
@media (min-width: 1380px) {
  .usage-table {
    grid-column: 1;
  }
}
@media (max-width: 980px) {
  .usage-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}
.ins-body { display: flex; flex-direction: column; gap: 8px; }
.ins-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 8px;
}
.ins-grid > div { display: flex; flex-direction: column; gap: 1px; }
.ins-grid span { font-size: 10px; color: var(--fg-faint); }
.ins-grid b { font-size: 15px; color: var(--fg-dim); font-weight: 600; }
.ins-row { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 6px; }
.ins-k { font-size: 11px; color: var(--fg-faint); margin-right: 2px; }
.ins-tag {
  font-family: var(--mono);
  font-size: 10.5px;
  padding: 1px 6px;
  border-radius: 5px;
  background: var(--bg-card);
  color: var(--fg-dim);
}
.ins-export {
  align-self: flex-start;
  color: var(--accent);
  text-decoration: none;
  font-size: 12px;
}
.ins-export:hover { text-decoration: underline; }
.ins-err { color: var(--warn); }
.ins-retry {
  margin-left: 6px;
  border: 0;
  background: transparent;
  color: var(--accent);
  font: inherit;
  cursor: pointer;
  text-decoration: underline;
}
.ins-muted { color: var(--fg-faint); }

/* beta.5 增补 #4: 趋势与执行体健康 */
.health-panel { grid-column: 1 / -1; margin-bottom: 12px; }
.health-body { display: flex; flex-direction: column; gap: 12px; }
.hab-range { display: inline-flex; gap: 4px; }
.hab-btn {
  border: 1px solid var(--border-faint); background: transparent; color: var(--fg-dim);
  font: inherit; font-size: 11px; padding: 2px 8px; border-radius: 6px; cursor: pointer;
}
.hab-btn.on { color: var(--fg); border-color: var(--border-strong, var(--border-faint)); background: var(--bg-hover); }
.health-grid { display: grid; grid-template-columns: 1.3fr 1fr 1fr; gap: 14px; }
.trend-block { min-width: 0; }
.trend-head { display: flex; align-items: baseline; justify-content: space-between; gap: 8px; margin-bottom: 7px; }
.trend-head > span { font-size: 12px; font-weight: 600; color: var(--fg); white-space: nowrap; }
.trend-head > small { font-size: 10.5px; color: var(--fg-faint); }
.trend-bars { display: flex; align-items: flex-end; gap: 3px; height: 62px; }
.trend-col { flex: 1 1 0; min-width: 2px; height: 100%; display: flex; flex-direction: column; gap: 3px; }
.trend-stack { flex: 1; display: flex; flex-direction: column-reverse; justify-content: flex-start; gap: 1px; min-height: 0; }
.trend-stack .seg { display: block; width: 100%; border-radius: 2px 2px 0 0; min-height: 0; }
.trend-stack .seg.done { background: var(--accent); opacity: 0.72; }
.trend-stack .seg.bad { background: var(--bad, #d14343); opacity: 0.78; }
.trend-stack .seg.credit { background: var(--warn, #c98a2b); opacity: 0.7; }
.trend-lbl { font-family: var(--mono); font-size: 8.5px; color: var(--fg-faint); text-align: center; white-space: nowrap; overflow: hidden; }
.fail-list { display: flex; flex-direction: column; gap: 4px; }
.fail-row { display: flex; align-items: baseline; gap: 6px; font-size: 11px; min-width: 0; }
.fail-lbl { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--fg-dim); }
.fail-code { font-size: 9.5px; color: var(--fg-faint); flex: none; }
.fail-row b { flex: none; font-variant-numeric: tabular-nums; color: var(--bad, #d14343); }
.ck-line { margin-top: 8px; font-size: 11px; color: var(--fg-dim); }
.agent-health { border-top: 1px solid var(--border-faint); padding-top: 10px; }
.ah-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(190px, 1fr)); gap: 8px; }
.ah-card { border: 1px solid var(--border-faint); border-radius: 9px; padding: 9px 11px; min-width: 0; display: flex; flex-direction: column; gap: 4px; }
.ah-top { display: flex; align-items: center; justify-content: space-between; gap: 6px; }
.ah-top b { font-size: 12px; color: var(--fg); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ah-dot { width: 7px; height: 7px; border-radius: 50%; flex: none; background: var(--fg-faint); }
.ah-dot.ok { background: var(--ok, #3a9b63); }
.ah-dot.bad { background: var(--bad, #d14343); }
.ah-dot.idle { background: var(--fg-faint); }
.ah-meta { display: flex; flex-wrap: wrap; gap: 4px 8px; font-size: 10.5px; color: var(--fg-dim); }
.ah-ck { font-size: 10.5px; color: var(--fg-faint); }
.ah-ck.ok { color: var(--ok, #3a9b63); }
.ah-ck.bad { color: var(--bad, #d14343); }
@media (max-width: 980px) {
  .health-grid { grid-template-columns: 1fr 1fr; }
  .fail-block { grid-column: 1 / -1; }
}
@media (max-width: 620px) {
  .health-grid { grid-template-columns: 1fr; }
  .trend-bars { height: 52px; }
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
  position: static;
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
  .usage-filter {
    gap: 6px;
    padding: 8px 10px;
  }
  .usage-filter .uf-label { display: none; }
  .usage-filter select.uf-input {
    flex: 1 1 96px;
    min-width: 0;
  }
  .usage-filter .uf-key {
    flex: 1 1 100%;
    width: 100%;
  }
  .uf-export { margin-left: auto; }
  .usage-tbl {
    --cols: minmax(72px, 1fr) 38px 54px 58px;
  }
  .usage-tbl .tbl-head span:nth-child(n + 5),
  .usage-tbl .tbl-row > :nth-child(n + 5) {
    display: none;
  }
  .usage-tbl .rate { gap: 0; }
  .usage-tbl .rate .meter { display: none; }
  .ins-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
    row-gap: 10px;
  }
  .qw-head {
    flex-wrap: wrap;
    row-gap: 2px;
  }
  .qw-plan {
    margin-left: 0;
  }
}
</style>
