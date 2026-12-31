<template>
  <div class="page auto-page">
    <PageHeader icon="clock" eyebrow="Operations · 自动化" title="自动化"
                :subtitle="view === 'templates' ? '常用任务、计划与流水线模板。' : '定时续跑、每日签到、任务计划、流水线与周期任务。'">
      <template #meta>
        <button v-if="view !== 'templates'" type="button" class="auto-btn" :disabled="loading || refreshing"
                @click="load(false)">{{ refreshing ? '刷新中…' : '刷新' }}</button>
        <button v-if="view !== 'templates'" type="button" class="auto-btn primary" @click="openPlanModal()">+ 新建任务计划</button>
      </template>
    </PageHeader>

    <!-- 模板库并入自动化：同一页内切换，不再单独占侧栏 -->
    <div class="view-tabs" role="tablist" aria-label="自动化视图">
      <button type="button" role="tab" class="view-tab" :class="{ on: view !== 'templates' }"
              :aria-selected="view !== 'templates'" @click="setView('')">自动化</button>
      <button type="button" role="tab" class="view-tab" :class="{ on: view === 'templates' }"
              :aria-selected="view === 'templates'" @click="setView('templates')">模板库</button>
    </div>

    <Templates v-if="view === 'templates'" embedded />
    <template v-else>
    <InlineNotice v-if="error" type="error" title="部分自动化数据没有加载完整"
                  :message="error" action-text="重试" @action="load(false)" />

    <div class="auto-digest">
      <span><b>{{ scheduled.length }}</b> 定时续跑</span>
      <span><b>{{ checkinDoneCount }}/{{ checkinRows.length || 4 }}</b> 今日已签</span>
      <span><b>{{ livePlanCount }}</b> 进行中计划</span>
      <span><b>{{ activeRunCount }}</b> 流水线运行中</span>
      <span><b>{{ customRecurring.length }}</b> 其它周期任务</span>
    </div>

    <div v-if="loading && !loaded" class="panel"><div class="panel-body"><SkeletonBlock :rows="6" /></div></div>

    <template v-else>
      <!-- 定时续跑（任务级 schedule） -->
      <section class="panel auto-panel">
        <div class="panel-head">
          <div class="ph-l">
            <span class="panel-title">定时续跑</span>
            <span class="count">{{ scheduled.length }}</span>
          </div>
          <router-link to="/tasks" class="panel-link">去任务中心设置 →</router-link>
        </div>
        <div class="panel-body flush">
          <div v-if="!scheduled.length" class="auto-empty">
            还没有定时续跑任务。在任务中心打开任意任务，在「持续执行」里用自然语言设置，例如「每天 09:30 继续检查构建」。
          </div>
          <div v-for="t in scheduled" :key="t.task_id" class="auto-row">
            <div class="auto-main">
              <div class="auto-line">
                <b class="auto-title" :title="t.prompt">{{ t.prompt || t.task_id }}</b>
                <span class="auto-pill" :class="scheduleTone(t)">{{ scheduleStateText(t) }}</span>
              </div>
              <div class="auto-sub">
                <span>{{ agentLabel(t.agent) }}</span>
                <i></i>
                <span>{{ scheduleLabel(t.schedule) }}</span>
                <template v-if="t.schedule && t.schedule.next_run_ts">
                  <i></i><span>下次 {{ fmtDateTime(t.schedule.next_run_ts) }}</span>
                </template>
                <template v-if="t.schedule && t.schedule.max_runs">
                  <i></i><span>已跑 {{ t.schedule.runs || 0 }}/{{ t.schedule.max_runs }}</span>
                </template>
                <template v-if="t.schedule && t.schedule.last_run_ts">
                  <i></i><span>上次 {{ relTime(t.schedule.last_run_ts) }}</span>
                </template>
              </div>
              <div v-if="t.schedule && t.schedule.last_error" class="auto-err">
                上次错误：{{ t.schedule.last_error }}
              </div>
            </div>
            <div class="auto-ops">
              <button v-if="scheduleCanToggle(t)" type="button" class="auto-btn"
                      :disabled="ops['sch:' + t.task_id]" @click="toggleSchedule(t)">
                {{ ops['sch:' + t.task_id] ? '处理中…' : (scheduleEnabled(t) ? '暂停' : '继续') }}
              </button>
              <router-link :to="'/tasks/' + t.task_id" class="auto-btn">打开任务 →</router-link>
            </div>
          </div>
        </div>
      </section>

      <!-- 每日签到 -->
      <section class="panel auto-panel">
        <div class="panel-head">
          <div class="ph-l">
            <span class="panel-title">每日自动签到</span>
            <span class="count">{{ checkinDoneCount }}/{{ checkinRows.length }}</span>
          </div>
          <router-link to="/agents" class="panel-link">去执行体页签到 / 处理 →</router-link>
        </div>
        <div class="panel-body flush">
          <div v-for="c in checkinRows" :key="c.agent" class="auto-row">
            <div class="auto-main">
              <div class="auto-line">
                <b class="auto-title">{{ c.label || agentLabel(c.agent) }}</b>
                <span class="auto-pill" :class="checkinDone(c.agentInfo) ? 'ok' : 'warn'">
                  {{ checkinStatus(c.agentInfo) }}
                </span>
              </div>
              <div class="auto-sub">
                <span>{{ c.note || '每日自动执行' }}</span>
                <template v-if="c.agentInfo && c.agentInfo.checkin && c.agentInfo.checkin.ts">
                  <i></i><span>{{ relTime(c.agentInfo.checkin.ts) }} 更新</span>
                </template>
              </div>
              <div v-if="!checkinDone(c.agentInfo) && checkinReason(c.agentInfo)" class="auto-err">
                {{ checkinReason(c.agentInfo) }}
              </div>
            </div>
            <div class="auto-ops">
              <label class="auto-check" :title="'每天约 10:31 由 BotCabin 自动签到；未打开且已登录时会最小化唤起'">
                <input type="checkbox" :checked="c.enabled !== false"
                       :disabled="ops['ci:' + c.agent]"
                       @change="toggleCheckin(c, $event)" />
                自动签到
              </label>
              <router-link to="/agents" class="auto-btn">管理 →</router-link>
            </div>
          </div>
          <div class="auto-policy">
            <div class="auto-policy-title">豆包 / 豆包工作自动签到增强（默认关闭，需你显式授权）</div>
            <label class="auto-policy-row">
              <input type="checkbox" :checked="!!checkinPolicy.auto_restart"
                     :disabled="ops.policy"
                     @change="togglePolicy('auto_restart', $event)" />
              <span><b>允许自动重启未开启调试口的应用后签到</b>
                <small>应用正在运行但没有调试连接时，先最小化重启为调试模式再签到；可能丢失应用内未发送的输入。</small>
              </span>
            </label>
            <label class="auto-policy-row">
              <input type="checkbox" :checked="!!checkinPolicy.foreground_fallback"
                     :disabled="ops.policy"
                     @change="togglePolicy('foreground_fallback', $event)" />
              <span><b>允许签到瞬间切到前台点击（失败兜底）</b>
                <small>后台接口/后台点击被上游拒绝时，短暂把应用窗口置前走真实点击链路，完成后恢复原窗口；不改变任务派发方式。</small>
              </span>
            </label>
          </div>
        </div>
      </section>

      <!-- 任务计划 -->
      <section class="panel auto-panel">
        <div class="panel-head">
          <div class="ph-l">
            <span class="panel-title">任务计划</span>
            <span class="count">{{ planRows.length }}</span>
          </div>
          <button type="button" class="panel-link auto-link" @click="openPlanModal()">新建 / 查看全部 →</button>
        </div>
        <div class="panel-body flush">
          <div v-if="!planRows.length" class="auto-empty">
            还没有任务计划。把 2–4 步的复杂任务先规划再确认执行，每步可追溯、可审批、可重跑。
          </div>
          <div v-for="p in planRows.slice(0, 8)" :key="p.plan_id" class="auto-row">
            <div class="auto-main">
              <div class="auto-line">
                <b class="auto-title" :title="p.goal || p.title">{{ p.title || p.goal || p.plan_id }}</b>
                <span class="auto-pill" :class="planTone(p.status)">{{ planStatusText(p.status) }}</span>
              </div>
              <div class="auto-sub">
                <span v-if="p.template_name" data-no-i18n>{{ p.template_name }}</span>
                <span v-else>自定义计划</span>
                <i></i>
                <span>{{ planDoneSteps(p) }}/{{ (p.steps || []).length }} 步完成</span>
                <template v-if="p.updated_at">
                  <i></i><span>{{ relTime(p.updated_at) }} 更新</span>
                </template>
              </div>
              <div v-if="p.error" class="auto-err">{{ p.error }}</div>
            </div>
            <div class="auto-ops">
              <button v-if="p.status === 'waiting_approval'" type="button" class="auto-btn primary"
                      :disabled="ops['plan:' + p.plan_id]" @click="approvePlan(p)">批准继续</button>
              <button v-if="p.status === 'waiting_human'" type="button" class="auto-btn primary"
                      :disabled="ops['plan:' + p.plan_id]" @click="acceptPlan(p)">接受结果</button>
              <button v-if="['running', 'waiting_approval', 'waiting_human'].includes(p.status)"
                      type="button" class="auto-btn" :disabled="ops['plan:' + p.plan_id]"
                      @click="stopPlan(p)">停止</button>
              <button type="button" class="auto-btn" @click="openPlanModal(p)">查看 →</button>
            </div>
          </div>
        </div>
      </section>

      <!-- 流水线 -->
      <section class="panel auto-panel">
        <div class="panel-head">
          <div class="ph-l">
            <span class="panel-title">多执行体流水线</span>
            <span class="count">{{ pipelines.length }}</span>
          </div>
          <router-link to="/tasks?pipeline=1" class="panel-link">去任务中心运行 →</router-link>
        </div>
        <div class="panel-body flush">
          <div v-for="pl in pipelines" :key="pl.id" class="auto-row">
            <div class="auto-main">
              <div class="auto-line">
                <b class="auto-title">{{ pl.name }}</b>
                <span v-if="pl.builtin" class="auto-pill">内置</span>
                <span v-else class="auto-pill accent">自定义</span>
              </div>
              <div class="auto-sub">
                <span data-no-i18n>{{ pl.description || '两阶段多执行体协作' }}</span>
                <i></i>
                <span data-no-i18n>{{ (pl.steps || []).map(s => s.label).join(' → ') || '—' }}</span>
              </div>
            </div>
            <div class="auto-ops">
              <router-link to="/tasks?pipeline=1" class="auto-btn">运行</router-link>
            </div>
          </div>
          <div v-if="runs.length" class="auto-divider">最近运行</div>
          <div v-for="r in runs.slice(0, 5)" :key="r.run_id" class="auto-row">
            <div class="auto-main">
              <div class="auto-line">
                <b class="auto-title">{{ r.pipeline_name || r.pipeline_id }}</b>
                <span class="auto-pill" :class="runTone(r.status)">{{ pipeStatusText(r.status) }}</span>
              </div>
              <div class="auto-sub">
                <span>{{ agentLabel(r.primary_agent) }}<template v-if="r.secondary_agent"> + {{ agentLabel(r.secondary_agent) }}</template></span>
                <template v-if="r.summary && r.summary.headline">
                  <i></i><span data-no-i18n>{{ r.summary.headline }}</span>
                </template>
                <template v-if="r.updated_at">
                  <i></i><span>{{ relTime(r.updated_at) }}</span>
                </template>
              </div>
            </div>
            <div class="auto-ops">
              <router-link to="/tasks?pipeline=1" class="auto-btn">查看 →</router-link>
            </div>
          </div>
          <div v-if="!runs.length" class="auto-empty compact">还没有流水线运行记录。</div>
        </div>
      </section>

      <!-- 其它周期任务（recurring.json 中非签到项） -->
      <section class="panel auto-panel">
        <div class="panel-head">
          <div class="ph-l">
            <span class="panel-title">其它周期任务</span>
            <span class="count">{{ customRecurring.length }}</span>
          </div>
          <button type="button" class="panel-link auto-link" @click="openRecForm()">+ 新建周期任务</button>
        </div>
        <div class="panel-body flush">
          <div v-if="recFormOpen" class="auto-rec-form">
            <div class="auto-rec-row">
              <label class="auto-rec-label">任务说明</label>
              <textarea v-model="recForm.text" class="auto-rec-input auto-rec-text" rows="2"
                        maxlength="500" placeholder="例如：每天汇总当天任务与失败记录"></textarea>
            </div>
            <div class="auto-rec-grid">
              <div class="auto-rec-row">
                <label class="auto-rec-label">执行体</label>
                <select v-model="recForm.agent" class="auto-rec-input">
                  <option v-for="a in recAgentOptions" :key="a" :value="a">{{ agentLabel(a) }}</option>
                </select>
              </div>
              <div class="auto-rec-row">
                <label class="auto-rec-label">频率</label>
                <select v-model="recForm.kind" class="auto-rec-input">
                  <option value="interval">每隔 N 分钟</option>
                  <option value="daily">每天固定时间</option>
                </select>
              </div>
              <div v-if="recForm.kind === 'interval'" class="auto-rec-row">
                <label class="auto-rec-label">间隔（分钟）</label>
                <input v-model.number="recForm.interval_min" class="auto-rec-input" type="number"
                       min="1" max="43200" step="1" />
              </div>
              <div v-else class="auto-rec-row">
                <label class="auto-rec-label">每天时间</label>
                <input v-model="recForm.time" class="auto-rec-input" type="time" />
              </div>
              <label class="auto-rec-check">
                <input type="checkbox" v-model="recForm.enabled" /> 保存后立即启用
              </label>
            </div>
            <div class="auto-rec-ops">
              <button type="button" class="auto-btn primary" :disabled="recBusy || !recForm.text.trim()"
                      @click="saveRecForm">{{ recBusy ? '保存中…' : (recForm.id ? '保存修改' : '创建周期任务') }}</button>
              <button type="button" class="auto-btn" @click="closeRecForm">取消</button>
            </div>
          </div>
          <div v-if="!customRecurring.length && !recFormOpen" class="auto-empty">
            没有额外的周期任务。点右上角「新建周期任务」添加（也可由脚本 CLI 管理）。
          </div>
          <div v-for="j in customRecurring" :key="j.id" class="auto-row">
            <div class="auto-main">
              <div class="auto-line">
                <b class="auto-title" :title="j.text">{{ maskPaths(j.text) || j.id }}</b>
                <span class="auto-pill" :class="j.enabled ? 'ok' : ''">{{ j.enabled ? '已启用' : '已停用' }}</span>
              </div>
              <div class="auto-sub">
                <span>{{ agentLabel(j.agent) }}</span>
                <i></i>
                <span>{{ recurringWhen(j) }}</span>
                <template v-if="j.last_run_ts"><i></i><span>上次 {{ relTime(j.last_run_ts) }}</span></template>
                <template v-if="j.runs"><i></i><span>已跑 {{ j.runs }} 次</span></template>
              </div>
              <div v-if="j.last_error || j.last_retry_reason" class="auto-err">
                {{ j.last_error || j.last_retry_reason }}
              </div>
            </div>
            <div class="auto-ops">
              <button type="button" class="auto-btn" :disabled="ops['rec:' + j.id]"
                      @click="toggleRecurring(j)">
                {{ ops['rec:' + j.id] ? '处理中…' : (j.enabled ? '停用' : '启用') }}
              </button>
              <button type="button" class="auto-btn" @click="openRecForm(j)">编辑</button>
              <button type="button" class="auto-btn" :disabled="ops['rec:' + j.id]"
                      @click="deleteRecurring(j)">删除</button>
            </div>
          </div>
        </div>
      </section>
    </template>
    </template>

    <TaskPlannerModal :open="planOpen" :initial-plan-id="planFocusId"
                      @close="closePlanModal" @changed="load(true)" />
  </div>
</template>

<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import PageHeader from '../components/PageHeader.vue'
import InlineNotice from '../components/InlineNotice.vue'
import SkeletonBlock from '../components/SkeletonBlock.vue'
import TaskPlannerModal from '../components/TaskPlannerModal.vue'
import Templates from './Templates.vue'
import { api } from '../api.js'
import { toast, showError, confirmAction } from '../feedback.js'
import { track } from '../analytics.js'
import { explainError, serverError } from '../utils/errors.js'
import { agentLabel } from '../utils/agents.js'
import { relTime } from '../utils/fmt.js'
import { maskPaths } from '../utils/text.js'

const route = useRoute()
const router = useRouter()
// 页内视图：'' = 自动化，'templates' = 模板库（/templates 重定向到这里）
const view = computed(() => (String(route.query.view || '') === 'templates' ? 'templates' : ''))
function setView(v) {
  router.replace({ path: '/automations', query: v ? { view: v } : {} })
}
const loading = ref(true)
const refreshing = ref(false)
const loaded = ref(false)
const error = ref('')
const tasks = ref([])
const plans = ref([])
const planTemplates = ref([])
const pipelines = ref([])
const runs = ref([])
const checkinItems = ref([])
const checkinPolicy = ref({ auto_restart: false, foreground_fallback: false })
const agents = ref([])
const recurringJobs = ref([])
const ops = ref({})
const planOpen = ref(false)
const planFocusId = ref('')
const recFormOpen = ref(false)
const recBusy = ref(false)
const recForm = ref({ id: '', text: '', agent: 'workbuddy', kind: 'interval', interval_min: 60, time: '09:00', enabled: true })
let timer = null

const scheduled = computed(() => (tasks.value || [])
  .filter(t => t && t.schedule && typeof t.schedule === 'object'
    && (t.schedule.enabled || t.schedule.kind || t.schedule.natural_text || t.schedule.state))
  .sort((a, b) => {
    const an = Number((a.schedule || {}).next_run_ts || 0)
    const bn = Number((b.schedule || {}).next_run_ts || 0)
    if (an && bn) return an - bn
    if (an) return -1
    if (bn) return 1
    return (b.ts || 0) - (a.ts || 0)
  }))

const agentMap = computed(() => {
  const m = {}
  for (const a of (agents.value || [])) if (a && a.name) m[a.name] = a
  return m
})
const checkinRows = computed(() => (checkinItems.value || []).map(c => ({
  ...c, agentInfo: agentMap.value[c.agent] || null,
})))
const checkinDoneCount = computed(() => checkinRows.value.filter(c => checkinDone(c.agentInfo)).length)
const planRows = computed(() => (plans.value || []).slice().sort((a, b) =>
  Number(b.updated_at || b.created_at || 0) - Number(a.updated_at || a.created_at || 0)))
const livePlanCount = computed(() => planRows.value.filter(p =>
  ['running', 'waiting_approval', 'waiting_human'].includes(p.status)).length)
const customRecurring = computed(() => (recurringJobs.value || []).filter(j => !j.is_checkin))
const recAgentOptions = computed(() => {
  const names = []
  for (const a of (agents.value || [])) {
    if (a && a.name && a.name !== 'doubaox' && !names.includes(a.name)) names.push(a.name)
  }
  for (const n of ['workbuddy', 'codebuddy', 'trae', 'doubao', 'doubaowork', 'deepseek-harness', 'opencode']) {
    if (!names.includes(n)) names.push(n)
  }
  return names
})
const activeRunCount = computed(() => (runs.value || []).filter(r => r.status === 'running').length)

function setOp(key, on) {
  ops.value = { ...ops.value, [key]: on }
}
function fmtDateTime(ts) {
  const d = new Date(Number(ts || 0) * 1000)
  if (!Number.isFinite(d.getTime())) return '-'
  const pad = n => String(n).padStart(2, '0')
  return `${d.getMonth() + 1}/${d.getDate()} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}
function scheduleEnabled(t) { return !!(t && t.schedule && t.schedule.enabled) }
function scheduleCanToggle(t) {
  const s = (t && t.schedule) || {}
  if ((t.lifecycle || 'open') === 'closed') return false
  return !['finished', 'stopped'].includes(String(s.state || ''))
}
function scheduleStateText(t) {
  const s = (t && t.schedule) || {}
  if (s.state === 'finished') return '已完成'
  if (s.state === 'stopped') return '已停止'
  if (s.state === 'budget_paused') return '预算暂停'
  if (s.state === 'error_paused') return '错误暂停'
  return s.enabled ? '运行中' : '已暂停'
}
function scheduleTone(t) {
  const s = (t && t.schedule) || {}
  if (s.state === 'error_paused' || s.state === 'budget_paused') return 'warn'
  if (!s.enabled || s.state === 'finished' || s.state === 'stopped') return ''
  return 'ok'
}
function scheduleLabel(s) {
  if (!s) return '—'
  if (s.kind === 'daily' && s.time) return `每天 ${s.time}`
  if (s.kind === 'weekdays' && s.time) return `工作日 ${s.time}`
  if (s.kind === 'weekly' && s.time) {
    const wd = ['周一', '周二', '周三', '周四', '周五', '周六', '周日'][Number(s.weekday || 0)] || '每周'
    return `每${wd} ${s.time}`
  }
  const m = Number(s.interval_min || 0)
  if (!m) return '间隔未设置'
  if (m % 1440 === 0) return `每 ${m / 1440} 天`
  if (m % 60 === 0) return `每 ${m / 60} 小时`
  return `每 ${m} 分钟`
}
function checkinDone(a) {
  const c = a && a.checkin
  return !!(c && (c.ok || c.already))
}
function checkinStatus(a) {
  const c = a && a.checkin
  if (!a) return '未读取状态'
  if (!c) return '今日未签到'
  if (c.ok || c.already) {
    const raw = c.reward !== undefined ? c.reward : c.credit
    const reward = Number(raw)
    if (Number.isFinite(reward) && reward > 0) return `今日已签 +${reward}`
    if (c.via === 'manual_declared') return '今日已签 · 手动同步'
    return '今日已签'
  }
  return '今日未签到'
}
function checkinReason(a) {
  const c = a && a.checkin
  if (!c || c.ok || c.already) return ''
  const raw = [c.error, c.err, c.code].filter(x => x !== undefined && x !== null).join(' ')
  if (/running_not_ready|not_running_quiet/.test(raw)) return '应用在运行但没有开启调试连接；请到执行体页点「签到」并确认重启，或手动签到后同步。'
  if (/710010702|not_checked_all_queries|get_fail_all_queries/.test(raw)) return '服务端拒绝了后台签到（710010702），可在应用内手动签到后到执行体页同步状态。'
  if (raw) return `自动签到未完成（${String(raw).slice(0, 60)}），到执行体页查看并处理。`
  return '自动签到未完成（重试已用尽或需要手动处理），到执行体页点「我已手动签到」或应用内签到。'
}
function planStatusText(s) {
  return ({ draft: '草稿', running: '执行中', waiting_approval: '待你确认',
    waiting_human: '待你验收', done: '已完成', failed: '失败', stopped: '已停止' }[s] || s || '—')
}
function planTone(s) {
  if (s === 'waiting_approval' || s === 'waiting_human') return 'warn'
  if (s === 'failed') return 'bad'
  if (s === 'done') return 'ok'
  if (s === 'running') return 'accent'
  return ''
}
function planDoneSteps(p) { return ((p && p.steps) || []).filter(s => s.status === 'done').length }
function pipeStatusText(s) {
  return ({ running: '执行中', waiting_human: '待拍板', completed: '已完成',
    timeout_pending: '仍在执行', failed: '失败' }[s] || s || '—')
}
function runTone(s) {
  if (s === 'running') return 'accent'
  if (s === 'waiting_human') return 'warn'
  if (s === 'failed') return 'bad'
  return ''
}
function recurringWhen(j) {
  if (Array.isArray(j.windows) && j.windows.length) return `每天 ${j.windows.join(' / ')}`
  const m = Number(j.interval_min || 0)
  if (!m) return '周期未设置'
  if (m % 1440 === 0) return `每 ${m / 1440} 天`
  if (m % 60 === 0) return `每 ${m / 60} 小时`
  return `每 ${m} 分钟`
}

async function load(silent = false) {
  if (!silent) loading.value = !loaded.value
  else refreshing.value = true
  error.value = ''
  try {
    const results = await Promise.allSettled([
      api.tasks({ summary: 1 }),
      api.plans(),
      api.checkinPrefs(),
      api.agentsOverview(),
      api.recurring(),
      api.pipelines(20),
    ])
    const [tR, pR, cR, aR, rR, pipeR] = results
    const errs = []
    if (tR.status === 'fulfilled' && tR.value && tR.value.ok !== false) {
      tasks.value = Array.isArray(tR.value.tasks) ? tR.value.tasks : []
    } else errs.push('任务/定时')
    if (pR.status === 'fulfilled' && pR.value && pR.value.ok !== false) {
      plans.value = pR.value.plans || []
      planTemplates.value = pR.value.templates || []
    } else errs.push('计划')
    if (cR.status === 'fulfilled' && cR.value && cR.value.ok !== false) {
      checkinItems.value = Array.isArray(cR.value.items) ? cR.value.items : []
      if (cR.value.policy && typeof cR.value.policy === 'object') {
        checkinPolicy.value = {
          auto_restart: !!cR.value.policy.auto_restart,
          foreground_fallback: !!cR.value.policy.foreground_fallback,
        }
      }
    } else errs.push('签到设置')
    if (aR.status === 'fulfilled' && aR.value && aR.value.ok !== false) {
      agents.value = Array.isArray(aR.value.agents) ? aR.value.agents : []
    } else errs.push('执行体状态')
    if (rR.status === 'fulfilled' && rR.value && rR.value.ok !== false) {
      recurringJobs.value = Array.isArray(rR.value.items) ? rR.value.items : []
    } else errs.push('周期任务')
    if (pipeR.status === 'fulfilled' && pipeR.value && pipeR.value.ok !== false) {
      pipelines.value = pipeR.value.pipelines || []
      runs.value = pipeR.value.runs || []
    } else errs.push('流水线')
    if (errs.length) error.value = '以下数据读取失败：' + errs.join('、') + '；其余内容仍可使用。'
    loaded.value = true
  } catch (e) {
    error.value = explainError(e, '自动化数据加载失败').message
  } finally {
    loading.value = false
    refreshing.value = false
  }
}

async function toggleSchedule(t) {
  const key = 'sch:' + t.task_id
  if (ops.value[key]) return
  setOp(key, true)
  try {
    const want = !scheduleEnabled(t)
    const r = await api.setTaskSchedule(t.task_id, { enabled: want })
    if (!r || r.ok === false) throw new Error((r && r.message) || '设置失败')
    toast(r.message || (want ? '已继续定时续跑' : '已暂停定时续跑'), 'success')
    await load(true)
  } catch (e) {
    showError({ ...explainError(e, '更新定时续跑失败'), retry: () => toggleSchedule(t) })
  } finally { setOp(key, false) }
}

async function toggleCheckin(c, ev) {
  const want = !!ev.target.checked
  const key = 'ci:' + c.agent
  if (ops.value[key]) return
  setOp(key, true)
  try {
    const r = await api.checkinPrefsSet({ [c.agent]: want })
    if (!r || r.ok === false) throw new Error((r && r.message) || '保存失败')
    if (Array.isArray(r.items)) checkinItems.value = r.items
    toast(`${c.label || agentLabel(c.agent)} 每日自动签到已${want ? '开启' : '关闭'}`, 'success')
  } catch (e) {
    ev.target.checked = !want
    showError({ ...explainError(e, '保存自动签到设置失败'), retry: () => toggleCheckin(c, { target: { checked: want } }) })
  } finally { setOp(key, false) }
}

async function togglePolicy(key, ev) {
  if (ops.value.policy) return
  const want = !!ev.target.checked
  const prev = { ...checkinPolicy.value }
  ops.value = { ...ops.value, policy: true }
  checkinPolicy.value = { ...checkinPolicy.value, [key]: want }
  try {
    const r = await api.checkinPolicySet({ [key]: want })
    if (!r || r.ok === false) throw new Error((r && r.message) || '保存失败')
    if (r.policy) checkinPolicy.value = { ...checkinPolicy.value, ...r.policy }
    toast(want ? '已开启对应自动签到增强' : '已关闭对应自动签到增强', 'success')
  } catch (e) {
    ev.target.checked = !want
    checkinPolicy.value = prev
    showError({ ...explainError(e, '保存签到策略失败'), retry: () => togglePolicy(key, { target: { checked: want } }) })
  } finally {
    ops.value = { ...ops.value, policy: false }
  }
}

async function toggleRecurring(j) {
  const key = 'rec:' + j.id
  if (ops.value[key]) return
  setOp(key, true)
  try {
    const r = await api.recurringToggle(j.id, !j.enabled)
    if (!r || r.ok === false) throw new Error((r && r.message) || '更新失败')
    if (Array.isArray(r.items)) recurringJobs.value = r.items
    toast(`周期任务已${!j.enabled ? '启用' : '停用'}`, 'success')
    track('task_action', { action: 'automation_toggle', result: 'ok' })
  } catch (e) {
    track('task_action', { action: 'automation_toggle', result: 'failed' })
    showError({ ...explainError(e, '更新周期任务失败'), retry: () => toggleRecurring(j) })
  } finally { setOp(key, false) }
}

function openRecForm(j) {
  if (j) {
    const hasWin = Array.isArray(j.windows) && j.windows.length > 0
    recForm.value = {
      id: j.id, text: j.text || '', agent: j.agent || 'workbuddy',
      kind: hasWin ? 'daily' : 'interval',
      interval_min: hasWin ? 60 : (Number(j.interval_min) || 60),
      time: hasWin ? (j.windows[0] || '09:00') : '09:00',
      enabled: j.enabled !== false,
    }
  } else {
    recForm.value = { id: '', text: '', agent: recAgentOptions.value[0] || 'workbuddy',
      kind: 'interval', interval_min: 60, time: '09:00', enabled: true }
  }
  recFormOpen.value = true
}
function closeRecForm() {
  recFormOpen.value = false
  recBusy.value = false
}
async function saveRecForm() {
  const f = recForm.value
  if (recBusy.value || !String(f.text || '').trim()) return
  recBusy.value = true
  try {
    const payload = {
      text: String(f.text).trim(),
      agent: f.agent,
      enabled: !!f.enabled,
    }
    if (f.id) payload.id = f.id
    if (f.kind === 'daily') payload.windows = [f.time || '09:00']
    else payload.interval_min = Number(f.interval_min) || 60
    const r = await api.recurringSave(payload)
    if (!r || r.ok === false) throw new Error((r && r.message) || '保存周期任务失败')
    if (Array.isArray(r.items)) recurringJobs.value = r.items
    toast(f.id ? '周期任务已保存' : '周期任务已创建', 'success')
    closeRecForm()
  } catch (e) {
    showError({ ...explainError(e, '保存周期任务失败'), retry: saveRecForm })
  } finally { recBusy.value = false }
}
async function deleteRecurring(j) {
  const ok = await confirmAction({
    title: '删除这个周期任务？',
    message: `「${String(j.text || '').slice(0, 60)}」会停止并移除，不会影响已产生的任务记录。`,
    confirmLabel: '删除',
  })
  if (!ok) return
  const key = 'rec:' + j.id
  if (ops.value[key]) return
  setOp(key, true)
  try {
    const r = await api.recurringDelete(j.id)
    if (!r || r.ok === false) throw new Error((r && r.message) || '删除失败')
    if (Array.isArray(r.items)) recurringJobs.value = r.items
    toast('周期任务已删除', 'success')
  } catch (e) {
    showError({ ...explainError(e, '删除周期任务失败'), retry: () => deleteRecurring(j) })
  } finally { setOp(key, false) }
}

function openPlanModal(p) {
  planFocusId.value = p && p.plan_id ? p.plan_id : ''
  planOpen.value = true
}
function closePlanModal() {
  planOpen.value = false
  planFocusId.value = ''
  load(true)
}
async function acceptPlan(p) {
  const key = 'plan:' + p.plan_id
  if (ops.value[key]) return
  setOp(key, true)
  try {
    const r = await api.planAccept(p.plan_id)
    if (!r || r.ok === false) throw new Error((r && r.message) || '接受失败')
    toast('已接受计划结果', 'success')
    await load(true)
  } catch (e) {
    showError({ ...explainError(e, '接受计划结果失败'), retry: () => acceptPlan(p) })
  } finally { setOp(key, false) }
}
async function approvePlan(p) {
  const key = 'plan:' + p.plan_id
  if (ops.value[key]) return
  setOp(key, true)
  try {
    const r = await api.planApprove({ plan_id: p.plan_id, action: 'approve' })
    if (!r || r.ok === false) throw new Error((r && r.message) || '批准失败')
    toast('已批准，计划继续执行', 'success')
    await load(true)
  } catch (e) {
    showError({ ...explainError(e, '批准计划失败'), retry: () => approvePlan(p) })
  } finally { setOp(key, false) }
}
async function stopPlan(p) {
  const ok = await confirmAction({
    title: '停止这个任务计划？',
    message: `「${p.title || p.plan_id}」会立即停止，已完成的步骤结果保留；需要时可在任务计划中重跑。`,
    confirmLabel: '停止计划',
  })
  if (!ok) return
  const key = 'plan:' + p.plan_id
  if (ops.value[key]) return
  setOp(key, true)
  try {
    const r = await api.planStop(p.plan_id)
    if (!r || r.ok === false) throw new Error((r && r.message) || '停止失败')
    toast('计划已停止', 'success')
    await load(true)
  } catch (e) {
    showError({ ...explainError(e, '停止计划失败'), retry: () => stopPlan(p) })
  } finally { setOp(key, false) }
}

onMounted(() => {
  load()
  // 页面可见时 15s 轻量刷新，离开自动停
  timer = setInterval(() => {
    if (!document.hidden && !planOpen.value) load(true)
  }, 15000)
  if (route.query.plan === '1') openPlanModal()
})
onUnmounted(() => { if (timer) clearInterval(timer) })
</script>

<style scoped>
.auto-page { max-width: 920px; }
.view-tabs { display: inline-flex; gap: 2px; padding: 3px; margin-bottom: 12px; border: 1px solid var(--border-faint); border-radius: 10px; background: var(--bg-elev); }
.view-tab { border: 0; background: transparent; color: var(--fg-muted); font-size: 12.5px; padding: 5px 14px; border-radius: 8px; cursor: pointer; }
.view-tab:hover { color: var(--fg); background: var(--bg-hover); }
.view-tab.on { background: var(--bg-active); color: var(--fg); font-weight: 600; }
.auto-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  height: 28px;
  padding: 0 10px;
  border: 1px solid var(--border);
  border-radius: 7px;
  background: transparent;
  color: var(--fg-muted);
  font: inherit;
  font-size: 11.5px;
  text-decoration: none;
  cursor: pointer;
  white-space: nowrap;
}
.auto-btn:hover:not(:disabled) { background: var(--bg-hover); color: var(--fg); border-color: var(--border-strong); }
.auto-btn:disabled { opacity: .5; cursor: default; }
.auto-btn.primary { border-color: var(--accent-line); background: var(--accent-soft); color: var(--accent); font-weight: 600; }
.auto-link { border: 0; background: transparent; font: inherit; cursor: pointer; padding: 0; }
.auto-digest {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px 16px;
  padding: 8px 12px;
  margin-bottom: 12px;
  border-top: 1px solid var(--border-faint);
  border-bottom: 1px solid var(--border-faint);
  font-size: 11.5px;
  color: var(--fg-faint);
}
.auto-digest b { font-family: var(--mono); font-size: 13px; color: var(--fg); font-weight: 600; margin-right: 2px; }
.auto-panel { margin-bottom: 12px; }
.auto-empty { padding: 14px 12px; font-size: 11.5px; line-height: 1.7; color: var(--fg-faint); }
.auto-empty.compact { padding: 9px 12px; }
.auto-row {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 12px;
  border-bottom: 1px solid var(--border-faint);
}
.auto-row:last-child { border-bottom: 0; }
.auto-row:hover { background: var(--bg-hover); }
.auto-main { flex: 1; min-width: 0; }
.auto-line { display: flex; align-items: center; gap: 7px; min-width: 0; flex-wrap: wrap; }
.auto-title {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--fg);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 100%;
}
.auto-pill {
  flex: none;
  padding: 1px 6px;
  border: 1px solid var(--border-faint);
  border-radius: 99px;
  font-size: 9.5px;
  color: var(--fg-faint);
  white-space: nowrap;
}
.auto-pill.ok { color: var(--ok); }
.auto-pill.warn { color: var(--warn); }
.auto-pill.bad { color: var(--bad); }
.auto-pill.accent { color: var(--accent); }
.auto-sub {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px 7px;
  margin-top: 4px;
  font-size: 10.5px;
  line-height: 1.5;
  color: var(--fg-faint);
}
.auto-sub i { width: 2px; height: 2px; border-radius: 50%; background: currentColor; opacity: .7; }
.auto-err { margin-top: 4px; font-size: 10.5px; line-height: 1.55; color: var(--warn); }
.auto-ops { flex: none; display: flex; align-items: center; gap: 6px; flex-wrap: wrap; justify-content: flex-end; }
.auto-check { display: inline-flex; align-items: center; gap: 4px; font-size: 11px; color: var(--fg-dim); white-space: nowrap; cursor: pointer; }
.auto-check input { accent-color: var(--accent); }
.auto-policy {
  padding: 10px 12px 11px;
  border-top: 1px solid var(--border-faint);
  background: var(--bg-elev);
}
.auto-policy-title {
  margin-bottom: 5px;
  font-size: 10.5px;
  color: var(--fg-faint);
}
.auto-policy-row {
  display: flex;
  align-items: flex-start;
  gap: 7px;
  padding: 4px 0;
  cursor: pointer;
}
.auto-policy-row input { margin-top: 2px; accent-color: var(--accent); flex: none; }
.auto-policy-row span { display: flex; flex-direction: column; gap: 1px; min-width: 0; }
.auto-policy-row b { font-size: 11.5px; font-weight: 550; color: var(--fg-muted); }
.auto-policy-row small { font-size: 10px; line-height: 1.55; color: var(--fg-faint); }
.auto-rec-form {
  padding: 10px 12px 12px;
  border-bottom: 1px solid var(--border-faint);
  background: var(--bg-elev);
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.auto-rec-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(160px, 1fr));
  gap: 8px;
  align-items: end;
}
.auto-rec-row { display: flex; flex-direction: column; gap: 3px; min-width: 0; }
.auto-rec-label { font-size: 10.5px; color: var(--fg-faint); }
.auto-rec-input {
  width: 100%;
  box-sizing: border-box;
  padding: 6px 8px;
  border: 1px solid var(--border-faint);
  border-radius: 7px;
  background: var(--bg-card);
  color: var(--fg);
  font: inherit;
  font-size: 12px;
}
.auto-rec-input:focus { outline: none; border-color: var(--border-strong); }
.auto-rec-text { resize: vertical; min-height: 46px; }
.auto-rec-check { display: inline-flex; align-items: center; gap: 5px; font-size: 11px; color: var(--fg-dim); padding-bottom: 5px; }
.auto-rec-check input { accent-color: var(--accent); }
.auto-rec-ops { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.auto-divider {
  padding: 7px 12px 4px;
  border-bottom: 1px solid var(--border-faint);
  font-size: 10px;
  letter-spacing: .03em;
  color: var(--fg-faint);
  background: var(--bg-elev);
}
@media (max-width: 720px) {
  .auto-row { flex-direction: column; gap: 7px; padding: 10px; }
  .auto-ops { width: 100%; justify-content: flex-start; }
  .auto-title { white-space: normal; }
}
</style>
