<template>
  <Teleport to="body">
    <div v-if="open" class="plan-mask" @click.self="onClose">
      <div class="plan-modal" role="dialog" aria-modal="true" aria-label="任务计划" data-testid="task-plan-modal">
        <div class="plan-head">
          <div>
            <b>任务计划</b>
            <p class="plan-sub">2–4 步 · 先看计划再确认执行 · 每步可追溯，简单任务请直接发送。</p>
          </div>
          <button type="button" class="plan-x" aria-label="关闭任务计划" @click="onClose">×</button>
        </div>

        <div v-if="err" class="plan-err" role="alert">{{ err }}</div>

        <!-- 计划草稿/编辑视图 -->
        <div v-if="draft" class="plan-body" data-testid="task-plan-draft">
          <div class="plan-goal-box">
            <span class="plan-kicker">总目标</span>
            <p class="plan-goal">{{ draft.goal }}</p>
            <span class="plan-tpl-tag">{{ draft.template_name }}</span>
          </div>
          <div class="plan-steps-edit">
            <div v-for="(s, i) in draft.steps" :key="s.id" class="plan-step-edit" data-testid="task-plan-step">
              <div class="plan-step-top">
                <span class="plan-step-no">{{ i + 1 }}</span>
                <input v-model="s.title" class="plan-in plan-in-title" maxlength="80"
                       :aria-label="'第 ' + (i + 1) + ' 步标题'" placeholder="步骤标题" />
                <label class="plan-check" title="该步完成后先停下来等你确认再继续">
                  <input type="checkbox" v-model="s.approval_after" />
                  完成后需确认
                </label>
              </div>
              <div class="plan-dep-row">
                <span v-if="(s.depends_on || []).length" class="plan-dep">
                  依赖：{{ depLabel(s) }}
                </span>
                <span v-else class="plan-dep parallel">可并行执行（无前置依赖）</span>
                <span v-if="s.blind_review" class="plan-dep">隔离盲审</span>
              </div>
              <textarea v-model="s.instruction" rows="2" class="plan-in plan-in-area"
                        :aria-label="'第 ' + (i + 1) + ' 步说明'"
                        placeholder="这一步具体要做什么"></textarea>
              <div class="plan-step-bottom">
                <input v-model="s.acceptance" class="plan-in" maxlength="300"
                       :aria-label="'第 ' + (i + 1) + ' 步验收标准'" placeholder="验收标准（可选）" />
                <select v-model="s.agent" class="plan-in plan-agent-in"
                        :aria-label="'第 ' + (i + 1) + ' 步执行体'">
                  <option value="">执行体：自动</option>
                  <option v-for="a in agentOptions" :key="a.value" :value="a.value">{{ a.label }}</option>
                </select>
              </div>
            </div>
          </div>
          <div class="plan-foot">
            <button type="button" class="plan-btn ghost" :disabled="busy" @click="resetDraft">返回修改</button>
            <button type="button" class="plan-btn primary" :disabled="busy" data-testid="task-plan-confirm"
                    @click="confirmDraft">{{ busy ? '启动中…' : '确认并开始计划' }}</button>
          </div>
        </div>

        <!-- 新建计划表单 -->
        <div v-else-if="!activePlan" class="plan-body">
          <label class="plan-kicker" for="plan-goal-input">用一句话描述要完成的事</label>
          <textarea id="plan-goal-input" v-model="goal" rows="3" class="plan-in plan-in-area"
                    placeholder="例如：调研三款 CRM 并做对比推荐 / 重构登录模块并做独立审查…"
                    data-testid="task-plan-goal"></textarea>
          <div class="plan-tpl-title">选择起点模板（{{ templates.length || 6 }} 个可复用场景）</div>
          <div class="plan-tpl-grid">
            <button v-for="t in templates" :key="t.id" type="button"
                    class="plan-tpl" :class="{ on: templateId === t.id }"
                    :data-testid="'task-plan-tpl-' + t.id"
                    @click="templateId = t.id">
              <b>{{ t.name }} <span class="plan-tpl-n">{{ (t.steps || []).length }} 步</span></b>
              <small>{{ t.description }}</small>
            </button>
          </div>
          <div class="plan-foot">
            <span class="plan-hint">简单任务直接发；只有需要多步协作时才确认计划。</span>
            <button type="button" class="plan-btn primary" :disabled="busy || !goal.trim()"
                    data-testid="task-plan-draft-btn" @click="makeDraft">
              {{ busy ? '生成中…' : '生成计划' }}
            </button>
          </div>
        </div>

        <!-- 运行中/待确认/待验收详情 -->
        <div v-else class="plan-body" data-testid="task-plan-active">
          <div class="plan-active-head">
            <div>
              <span class="plan-status" :class="'st-' + activePlan.status">{{ statusLabel(activePlan.status) }}</span>
              <b class="plan-active-title">{{ activePlan.title }}</b>
            </div>
            <button type="button" class="plan-btn ghost small" @click="activePlan = null">返回列表</button>
          </div>
          <p class="plan-active-goal">{{ activePlan.goal }}</p>
          <div v-if="activePlan.status === 'waiting_approval' && activePlan.pending_approval" class="plan-approval-box">
            <b>需要你确认</b>
            <p>{{ activePlan.pending_approval.question }}</p>
          </div>
          <div v-if="activePlan.summary && activePlan.summary.text" class="plan-summary-box">
            <b>{{ activePlan.summary.headline }}</b>
            <pre>{{ activePlan.summary.text }}</pre>
            <p v-if="activePlan.summary.final_excerpt" class="plan-final-excerpt">{{ activePlan.summary.final_excerpt }}</p>
          </div>
          <div v-if="activePlan.error" class="plan-err">{{ activePlan.error }}</div>
          <div class="plan-steps-run">
            <div v-for="(s, i) in activePlan.steps" :key="s.id" class="plan-step-run" :class="'st-' + s.status">
              <div class="plan-step-run-top">
                <span class="plan-step-no">{{ i + 1 }}</span>
                <b>{{ s.title }}</b>
                <span class="plan-step-state">{{ stepStatusLabel(s.status) }}</span>
                <template v-if="canRetryStep(s)">
                  <select v-model="s.agent" class="plan-mini-agent"
                          :aria-label="'重跑第 ' + (i + 1) + ' 步的执行体'">
                    <option value="">自动</option>
                    <option v-for="a in agentOptions" :key="a.value" :value="a.value">{{ a.label }}</option>
                  </select>
                  <button type="button" class="plan-mini-btn"
                          :disabled="busy" @click="retryStep(s.id, s.agent)">重跑此步</button>
                  <button v-if="canReassignStep(s)" type="button" class="plan-mini-btn plan-reassign-btn"
                          :disabled="busy" title="先选左侧执行体，点这里保存更换（不自动重跑）"
                          data-testid="task-plan-reassign"
                          @click="reassignStep(s.id, s.agent)">换执行体</button>
                </template>
                <span v-else-if="s.agent" class="plan-step-agent">{{ s.agent }}</span>
              </div>
              <p v-if="s.instruction" class="plan-step-desc">{{ s.instruction }}</p>
              <p v-if="s.error" class="plan-step-err">{{ s.error }}</p>
              <p v-if="s.result_excerpt" class="plan-step-out">{{ s.result_excerpt }}</p>
            </div>
          </div>
          <div class="plan-foot">
            <template v-if="activePlan.status === 'waiting_approval'">
              <button type="button" class="plan-btn ghost" :disabled="busy" @click="decide('stop')">停止计划</button>
              <button type="button" class="plan-btn primary" :disabled="busy" data-testid="task-plan-approve"
                      @click="decide('approve')">{{ busy ? '处理中…' : '批准继续' }}</button>
            </template>
            <template v-else-if="activePlan.status === 'waiting_human'">
              <button type="button" class="plan-btn ghost" :disabled="busy" @click="stopPlan">停止计划</button>
              <button type="button" class="plan-btn ghost" :disabled="busy" @click="saveAsTemplate">存为工作流模板</button>
              <button type="button" class="plan-btn primary" :disabled="busy" data-testid="task-plan-accept"
                      @click="acceptPlan">{{ busy ? '处理中…' : '接受结果并完成' }}</button>
            </template>
            <template v-else-if="activePlan.status === 'running'">
              <span class="plan-hint">计划执行中，可关闭窗口；状态会继续保留。</span>
              <button type="button" class="plan-btn ghost" :disabled="busy" @click="stopPlan">停止计划</button>
            </template>
            <template v-else>
              <button type="button" class="plan-btn ghost" @click="activePlan = null">新建计划</button>
              <button v-if="activePlan.status === 'done'" type="button" class="plan-btn ghost"
                      :disabled="busy" @click="saveAsTemplate">存为工作流模板</button>
              <button v-if="activePlan.status === 'failed'" type="button" class="plan-btn primary"
                      :disabled="busy" @click="retryFailed">重跑失败步骤</button>
            </template>
          </div>
        </div>

        <div v-if="!draft && recent.length" class="plan-recent">
          <span class="plan-kicker">最近计划</span>
          <button v-for="p in recent.slice(0, 5)" :key="p.plan_id" type="button"
                  class="plan-recent-row" :class="{ on: activePlan && activePlan.plan_id === p.plan_id }"
                  @click="openPlan(p.plan_id)">
            <span class="plan-status small" :class="'st-' + p.status">{{ statusLabel(p.status) }}</span>
            <b>{{ p.title }}</b>
            <span class="plan-recent-goal">{{ p.goal }}</span>
          </button>
        </div>
      </div>
    </div>
  </Teleport>
</template>

<script setup>
import { computed, onUnmounted, ref, watch } from 'vue'
import { api } from '../api.js'
import { toast } from '../feedback.js'
import { track } from '../analytics.js'
import { explainError } from '../utils/errors.js'
import { agentLabel } from '../utils/agents.js'

const props = defineProps({
  open: { type: Boolean, default: false },
  initialPlanId: { type: String, default: '' },
})
const emit = defineEmits(['close', 'changed'])

const templates = ref([])
const recent = ref([])
const agents = ref([])
const agentOptions = computed(() => (agents.value || [])
  .filter(a => a && a.name && a.name !== 'doubaox')
  .map(a => ({ value: a.name, label: agentLabel(a.name) })))
const templateId = ref('research_compare')
const goal = ref('')
const draft = ref(null)
const activePlan = ref(null)
const busy = ref(false)
const err = ref('')
let pollTimer = null

const STATUS_TEXT = {
  draft: '草稿', running: '执行中', waiting_approval: '待你确认',
  waiting_human: '待你验收', done: '已完成', failed: '失败', stopped: '已停止',
}
const STEP_TEXT = {
  pending: '待执行', running: '执行中', done: '完成', failed: '失败', stopped: '已停止',
}
function statusLabel(s) { return STATUS_TEXT[s] || s || '—' }
function stepStatusLabel(s) { return STEP_TEXT[s] || s || '—' }
function canRetryStep(s) {
  const st = activePlan.value && activePlan.value.status
  return !!s && ['failed', 'stopped', 'waiting_human', 'done'].includes(st)
    && !busy.value
}
function canReassignStep(s) {
  const st = activePlan.value && activePlan.value.status
  return !!s && ['draft', 'waiting_approval', 'waiting_human', 'failed'].includes(st)
    && ['pending', 'failed', 'stopped', 'skipped'].includes(s.status)
}
function depLabel(s) {
  const steps = (draft.value && draft.value.steps) || []
  const ids = s && Array.isArray(s.depends_on) ? s.depends_on : []
  return ids.map((id) => {
    const hit = steps.find((x) => x.id === id)
    return hit ? (hit.title || id) : id
  }).join('、')
}

function stopPoll() {
  if (pollTimer) { clearInterval(pollTimer); pollTimer = null }
}
function startPoll() {
  stopPoll()
  pollTimer = setInterval(async () => {
    const p = activePlan.value
    if (!props.open || !p || !['running'].includes(p.status)) return
    try {
      const r = await api.planGet(p.plan_id)
      if (r && r.ok && r.plan) {
        activePlan.value = r.plan
        if (r.plan.status !== 'running') emit('changed')
      }
    } catch { /* 轮询失败保留上一次状态 */ }
  }, 1500)
}

async function refreshList() {
  try {
    const [r, ag] = await Promise.all([
      api.plans(),
      api.agentsOverview().catch(() => null),
    ])
    if (r && r.ok !== false) {
      templates.value = r.templates || []
      recent.value = r.plans || []
      if (templates.value.length && !templates.value.some(x => x.id === templateId.value)) {
        templateId.value = templates.value[0].id
      }
    }
    if (ag && Array.isArray(ag.agents)) agents.value = ag.agents
  } catch (e) {
    err.value = explainError(e, '任务计划加载失败').message
  }
}

async function openPlan(planId) {
  err.value = ''
  try {
    const r = await api.planGet(planId)
    if (!r || !r.ok || !r.plan) throw new Error((r && r.message) || '计划不存在')
    if (r.plan.status === 'draft') {
      draft.value = JSON.parse(JSON.stringify(r.plan))
      activePlan.value = null
    } else {
      activePlan.value = r.plan
      draft.value = null
      startPoll()
    }
  } catch (e) {
    err.value = explainError(e, '读取计划失败').message
  }
}

function resetDraft() {
  draft.value = null
  err.value = ''
}

async function makeDraft() {
  if (busy.value || !goal.value.trim()) return
  busy.value = true
  err.value = ''
  try {
    const r = await api.planDraft({ text: goal.value.trim(), template_id: templateId.value })
    if (!r || !r.ok) throw new Error((r && r.message) || '生成计划失败')
    draft.value = JSON.parse(JSON.stringify(r.plan))
    activePlan.value = null
  } catch (e) {
    err.value = explainError(e, '生成计划失败').message
  } finally {
    busy.value = false
  }
}

async function confirmDraft() {
  if (busy.value || !draft.value) return
  busy.value = true
  err.value = ''
  try {
    const steps = draft.value.steps.map(s => ({
      id: s.id, title: s.title, role: s.role, instruction: s.instruction,
      acceptance: s.acceptance, agent: s.agent, model: s.model,
      depends_on: s.depends_on, approval_after: !!s.approval_after,
      blind_review: !!s.blind_review,
    }))
    const r = await api.planConfirm({ plan_id: draft.value.plan_id, steps })
    if (!r || !r.ok) throw new Error((r && r.message) || '启动计划失败')
    track('task_action', { action: 'plan_create', result: 'ok' })
    draft.value = null
    activePlan.value = r.plan || null
    emit('changed')
    await refreshList()
    startPoll()
  } catch (e) {
    track('task_action', { action: 'plan_create', result: 'failed' })
    err.value = explainError(e, '启动计划失败').message
  } finally {
    busy.value = false
  }
}

async function decide(action) {
  if (busy.value || !activePlan.value) return
  busy.value = true
  err.value = ''
  try {
    const r = await api.planApprove({ plan_id: activePlan.value.plan_id, action })
    if (!r || !r.ok) throw new Error((r && r.message) || '处理失败')
    activePlan.value = r.plan || activePlan.value
    emit('changed')
    await refreshList()
    startPoll()
  } catch (e) {
    err.value = explainError(e, '处理计划失败').message
  } finally {
    busy.value = false
  }
}

async function stopPlan() {
  if (busy.value || !activePlan.value) return
  busy.value = true
  err.value = ''
  try {
    const r = await api.planStop(activePlan.value.plan_id)
    if (!r || !r.ok) throw new Error((r && r.message) || '停止失败')
    activePlan.value = r.plan || activePlan.value
    stopPoll()
    emit('changed')
    await refreshList()
  } catch (e) {
    err.value = explainError(e, '停止计划失败').message
  } finally {
    busy.value = false
  }
}

async function acceptPlan() {
  if (busy.value || !activePlan.value) return
  busy.value = true
  err.value = ''
  try {
    const r = await api.planAccept(activePlan.value.plan_id)
    if (!r || !r.ok) throw new Error((r && r.message) || '接受失败')
    activePlan.value = r.plan || activePlan.value
    emit('changed')
    await refreshList()
  } catch (e) {
    err.value = explainError(e, '接受计划失败').message
  } finally {
    busy.value = false
  }
}

async function retryStep(stepId, agent = '') {
  if (busy.value || !activePlan.value) return
  busy.value = true
  err.value = ''
  try {
    const r = await api.planRetry(activePlan.value.plan_id, stepId, String(agent || '').trim())
    if (!r || !r.ok) throw new Error((r && r.message) || '重跑失败')
    activePlan.value = r.plan || activePlan.value
    emit('changed')
    await refreshList()
    startPoll()
  } catch (e) {
    err.value = explainError(e, '重跑步骤失败').message
  } finally {
    busy.value = false
  }
}

async function reassignStep(stepId, agent) {
  if (busy.value || !activePlan.value || !String(agent || '').trim()) {
    err.value = '请先在左侧下拉选择要换的执行体（或点「重跑此步」用自动执行体）'
    return
  }
  busy.value = true
  err.value = ''
  try {
    const r = await api.planReassign(activePlan.value.plan_id, stepId, String(agent || '').trim())
    if (!r || !r.ok) throw new Error((r && r.message) || '更换执行体失败')
    toast(r.message || '已更换执行体，确认后开始执行', 'success')
    track('task_action', { action: 'plan_reassign', result: 'ok' })
    emit('changed')
    await refreshList()
    await openPlan(activePlan.value.plan_id)
  } catch (e) {
    track('task_action', { action: 'plan_reassign', result: 'failed' })
    err.value = explainError(e, '更换执行体失败').message
  } finally {
    busy.value = false
  }
}

async function retryFailed() {
  if (!activePlan.value) return
  const steps = activePlan.value.steps || []
  const failed = steps.find(s => s.status === 'failed') || steps.find(s => s.status === 'pending')
  if (failed) await retryStep(failed.id, failed.agent || '')
}

async function saveAsTemplate() {
  if (busy.value || !activePlan.value) return
  busy.value = true
  err.value = ''
  try {
    const p = activePlan.value
    const steps = (p.steps || []).map(s => ({
      title: s.title, role: s.role, instruction: s.instruction,
      acceptance: s.acceptance, agent: s.agent, model: s.model,
      depends_on: s.depends_on, approval_after: !!s.approval_after,
      blind_review: !!s.blind_review,
    }))
    const r = await api.planSaveTemplate({
      name: String(p.title || '工作流模板').slice(0, 60),
      description: String(p.goal || '').slice(0, 160),
      steps,
    })
    if (!r || !r.ok) throw new Error((r && r.message) || '保存模板失败')
    toast('已保存为工作流模板，下次生成计划可直接选择', 'success')
    await refreshList()
  } catch (e) {
    err.value = explainError(e, '保存工作流模板失败').message
  } finally {
    busy.value = false
  }
}

function onClose() {
  stopPoll()
  activePlan.value = null
  draft.value = null
  err.value = ''
  emit('close')
}

watch(() => props.open, async (v) => {
  if (!v) { stopPoll(); return }
  err.value = ''
  draft.value = null
  activePlan.value = null
  await refreshList()
  if (props.initialPlanId) {
    await openPlan(props.initialPlanId)
    return
  }
  // 打开时若最近有尚未结束的计划，直接进入它的状态视图
  const live = recent.value.find(p => ['running', 'waiting_approval', 'waiting_human'].includes(p.status))
  if (live && !activePlan.value) {
    activePlan.value = live
    startPoll()
  }
})
onUnmounted(stopPoll)
</script>

<style scoped>
.plan-mask {
  position: fixed; inset: 0; z-index: 1080; display: grid; place-items: center;
  padding: 20px; background: rgb(var(--shade) / 0.62); backdrop-filter: blur(4px);
}
.plan-modal {
  width: min(780px, 100%); max-height: min(88vh, 840px); overflow-y: auto;
  border: 1px solid var(--border-strong); border-radius: var(--r-lg);
  background: var(--bg-card); box-shadow: var(--shadow-pop); padding: 18px 20px;
}
.plan-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 10px; }
.plan-head b { font-size: 15px; color: var(--fg); }
.plan-sub { margin: 4px 0 0; font-size: 12px; color: var(--fg-dim); }
.plan-x { border: 0; background: transparent; color: var(--fg-dim); font-size: 20px; cursor: pointer; padding: 0 4px; }
.plan-x:hover { color: var(--fg); }
.plan-body { display: flex; flex-direction: column; gap: 10px; margin-top: 12px; }
.plan-kicker { font-size: 11.5px; color: var(--fg-dim); font-weight: 600; }
.plan-in {
  width: 100%; box-sizing: border-box; border: 1px solid var(--border); border-radius: 9px;
  background: var(--bg-elev); color: var(--fg); padding: 8px 10px; font-size: 12.5px;
  font-family: inherit; outline: none;
}
.plan-in:focus { border-color: var(--accent-line); box-shadow: 0 0 0 2px var(--accent-fill); }
.plan-in-area { resize: vertical; min-height: 56px; line-height: 1.55; }
.plan-in-title { flex: 1 1 220px; font-weight: 600; }
.plan-agent-in { width: 130px; flex: 0 0 130px; }
.plan-dep-row { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.plan-dep {
  padding: 1px 6px;
  border: 1px solid var(--border-faint);
  border-radius: 99px;
  font-size: 9.5px;
  color: var(--fg-faint);
}
.plan-dep.parallel { color: var(--fg-dim); border-color: var(--border); }
.plan-tpl-title { font-size: 11.5px; color: var(--fg-dim); font-weight: 600; margin-top: 2px; }
.plan-tpl-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 8px; }
.plan-tpl {
  text-align: left; border: 1px solid var(--border); border-radius: 10px; padding: 10px;
  background: var(--bg-elev); color: var(--fg); cursor: pointer;
}
.plan-tpl:hover { border-color: var(--border-strong); }
.plan-tpl.on { border-color: var(--accent); background: var(--accent-soft); }
.plan-tpl b { display: block; font-size: 12.5px; margin-bottom: 4px; }
.plan-tpl small { display: block; font-size: 11px; line-height: 1.45; color: var(--fg-dim); }
.plan-tpl-n { font-size: 10px; color: var(--fg-faint); font-weight: 400; margin-left: 4px; }
.plan-goal-box { border: 1px solid var(--border); border-radius: 10px; padding: 10px 12px; background: var(--bg-elev); }
.plan-goal { margin: 5px 0 6px; font-size: 12.5px; line-height: 1.6; color: var(--fg); white-space: pre-wrap; }
.plan-tpl-tag { font-size: 10.5px; color: var(--fg-dim); border: 1px solid var(--border); border-radius: 99px; padding: 2px 8px; }
.plan-steps-edit, .plan-steps-run { display: flex; flex-direction: column; gap: 8px; }
.plan-step-edit, .plan-step-run { border: 1px solid var(--border); border-radius: 10px; padding: 10px; background: var(--bg-elev); }
.plan-step-top, .plan-step-bottom, .plan-step-run-top { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.plan-step-top { margin-bottom: 6px; }
.plan-step-bottom { margin-top: 6px; }
.plan-step-no {
  width: 20px; height: 20px; border-radius: 50%; display: inline-grid; place-items: center;
  font-size: 10.5px; font-weight: 700; color: var(--accent); background: var(--accent-soft);
  border: 1px solid var(--accent-line); flex: 0 0 auto;
}
.plan-check { display: inline-flex; align-items: center; gap: 4px; font-size: 11px; color: var(--fg-dim); white-space: nowrap; }
.plan-step-run-top b { font-size: 12.5px; color: var(--fg); }
.plan-step-state { font-size: 10.5px; color: var(--fg-dim); border: 1px solid var(--border); border-radius: 99px; padding: 1px 7px; }
.plan-step-run.st-done .plan-step-state { color: var(--ok); border-color: var(--ok-line); }
.plan-step-run.st-failed .plan-step-state { color: var(--bad); border-color: var(--bad-line); }
.plan-step-run.st-running .plan-step-state { color: var(--accent); border-color: var(--accent-line); }
.plan-step-agent { font-size: 10.5px; color: var(--fg-faint); }
.plan-mini-agent {
  margin-left: auto; width: 118px; border: 1px solid var(--border); border-radius: 6px;
  background: var(--bg); color: var(--fg); font-size: 10.5px; padding: 2px 6px; outline: none;
}
.plan-mini-agent:focus { border-color: var(--accent-line); }
.plan-step-desc { margin: 5px 0 0; font-size: 11.5px; line-height: 1.55; color: var(--fg-dim); }
.plan-step-err { margin: 5px 0 0; font-size: 11.5px; color: var(--bad); }
.plan-step-out {
  margin: 6px 0 0; font-size: 11.5px; line-height: 1.55; color: var(--fg-muted);
  white-space: pre-wrap; word-break: break-word; max-height: 110px; overflow: hidden;
}
.plan-mini-btn {
  margin-left: auto; border: 1px solid var(--border); border-radius: 7px; background: transparent;
  color: var(--fg-dim); font-size: 10.5px; padding: 2px 7px; cursor: pointer;
}
.plan-mini-btn:hover { color: var(--accent); border-color: var(--accent-line); }
.plan-reassign-btn { margin-left: 0; }
.plan-active-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.plan-active-head > div { display: flex; align-items: center; gap: 8px; min-width: 0; }
.plan-active-title { font-size: 13.5px; color: var(--fg); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.plan-status {
  font-size: 10.5px; border-radius: 99px; padding: 2px 8px; border: 1px solid var(--border);
  color: var(--fg-dim); white-space: nowrap;
}
.plan-status.small { font-size: 10px; padding: 1px 6px; }
.plan-status.st-running { color: var(--accent); border-color: var(--accent-line); }
.plan-status.st-waiting_approval, .plan-status.st-waiting_human { color: var(--warn); border-color: var(--warn-line); }
.plan-status.st-done { color: var(--ok); border-color: var(--ok-line); }
.plan-status.st-failed { color: var(--bad); border-color: var(--bad-line); }
.plan-active-goal { margin: 0; font-size: 12px; line-height: 1.6; color: var(--fg-dim); white-space: pre-wrap; }
.plan-approval-box, .plan-summary-box {
  border: 1px solid var(--warn-line); background: var(--warn-soft); border-radius: 10px; padding: 9px 11px;
}
.plan-summary-box { border-color: var(--border); background: var(--bg-elev); }
.plan-approval-box b, .plan-summary-box b { font-size: 12px; color: var(--fg); }
.plan-approval-box p { margin: 4px 0 0; font-size: 12px; color: var(--fg-muted); }
.plan-summary-box pre { margin: 6px 0 0; font-size: 11px; line-height: 1.6; color: var(--fg-dim); white-space: pre-wrap; font-family: inherit; }
.plan-final-excerpt { margin: 8px 0 0; font-size: 12px; line-height: 1.65; color: var(--fg-muted); white-space: pre-wrap; }
.plan-err { margin-top: 8px; font-size: 12px; color: var(--bad); }
.plan-foot { display: flex; justify-content: flex-end; align-items: center; gap: 8px; flex-wrap: wrap; margin-top: 4px; }
.plan-hint { margin-right: auto; font-size: 11px; color: var(--fg-faint); }
.plan-btn {
  border: 1px solid var(--border-strong); border-radius: 9px; padding: 7px 14px;
  background: var(--bg-elev); color: var(--fg); font-size: 12px; cursor: pointer;
}
.plan-btn:hover:not(:disabled) { background: var(--bg-hover); }
.plan-btn.primary { border-color: var(--accent-line); background: var(--accent-soft); color: var(--accent); font-weight: 600; }
.plan-btn.ghost { background: transparent; }
.plan-btn.small { padding: 4px 9px; font-size: 11px; }
.plan-btn:disabled { opacity: 0.5; cursor: default; }
.plan-recent { border-top: 1px solid var(--border-faint); margin-top: 12px; padding-top: 10px; display: flex; flex-direction: column; gap: 5px; }
.plan-recent-row {
  display: flex; align-items: center; gap: 8px; width: 100%; text-align: left; border: 1px solid transparent;
  background: transparent; color: var(--fg); padding: 5px 6px; border-radius: 8px; cursor: pointer; font-size: 12px;
}
.plan-recent-row:hover, .plan-recent-row.on { background: var(--bg-elev); border-color: var(--border); }
.plan-recent-row b { font-size: 12px; white-space: nowrap; }
.plan-recent-goal { color: var(--fg-dim); font-size: 11px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
@media (max-width: 560px) {
  .plan-mask { padding: 10px; }
  .plan-modal { padding: 14px; max-height: 92vh; }
  .plan-agent-in { width: 100%; flex: 1 1 100%; }
}
</style>
