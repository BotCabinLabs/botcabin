<template>
  <div class="page needs-page" :class="{ embedded }">
    <PageHeader v-if="!embedded" icon="alert" eyebrow="Needs-You · 需要你" title="需要你"
                subtitle="只看真正需要你处理的事。" />
    <div class="needs-digest">
      <div class="needs-stat primary" data-testid="needs-digest-needs">
        <span>需要你处理</span>
        <b>{{ digest.needs_you || 0 }}</b>
      </div>
      <div class="needs-stat">
        <span>进行中</span>
        <b>{{ digest.working || 0 }}</b>
      </div>
      <div class="needs-stat">
        <span>已结束</span>
        <b>{{ digest.done || 0 }}</b>
      </div>
      <button v-if="!embedded" type="button" class="needs-refresh" :disabled="loading" @click="load">
        {{ loading ? '刷新中…' : '刷新' }}
      </button>
    </div>

    <InlineNotice v-if="error" type="error" title="无法加载需要你处理的事项" :message="error"
                  action-text="重试" @action="load" />

    <div v-if="loading && !loaded" class="glass needs-loading"><SkeletonBlock :rows="4" /></div>

    <div v-else-if="!tasks.length && !agents.length" class="needs-empty">
      <b>现在没有需要你处理的事</b>
      <p>待确认、执行体提问或失败可重试时，会集中出现在这里。</p>
      <router-link to="/home" class="needs-link">去首页发一个任务 →</router-link>
    </div>

    <div v-else class="needs-list">
      <article v-for="t in tasks" :key="t.task_id" class="needs-card glass" data-testid="needs-card">
        <div class="needs-card-top">
          <span class="needs-kind">{{ kindLabel((t.ask && t.ask.kind) || t.kind) }}</span>
          <span class="needs-agent">{{ agentLabel(t.agent) }}</span>
          <span v-if="t.ask && t.ask.error_code" class="needs-code mono">{{ t.ask.error_code }}</span>
          <span class="needs-age">{{ ageText(t.age_s) }}</span>
        </div>
        <h3 class="needs-title">{{ t.title || t.task_id }}</h3>
        <p class="needs-question">{{ (t.ask && t.ask.question) || t.reason || t.error_hint || t.error_label || '任务需要你处理' }}</p>
        <div v-if="(t.ask && t.ask.actions && t.ask.actions.length) || t.error_actions.length" class="needs-actions">
          <span class="needs-actions-label">可执行：</span>
          <span v-for="a in ((t.ask && t.ask.actions) || actionList(t))" :key="a.id || a.action"
                class="needs-act-chip" :class="{ primary: a.primary }">{{ a.label }}</span>
        </div>
        <div class="needs-card-foot">
          <template v-if="t.status === 'confirm' || (t.ask && t.ask.kind === 'confirm' && t.status === 'confirm')">
            <button type="button" class="needs-btn" :disabled="busyId === t.task_id"
                    @click="confirm(t, true)">✓ 确认执行</button>
            <button type="button" class="needs-btn danger" :disabled="busyId === t.task_id"
                    @click="confirm(t, false)">✖ 拒绝</button>
          </template>
          <button v-for="a in askActions(t)" :key="a.id" type="button"
                  class="needs-btn" :class="{ primary: a.primary }" data-no-i18n
                  :disabled="busyId === t.task_id" @click="doAskAction(t, a)">
            {{ a.label }}
          </button>
          <button type="button" class="needs-btn" :class="{ primary: !askActions(t).length }"
                  @click="openTask(t.task_id)">
            查看并处理 →
          </button>
        </div>
      </article>

      <article v-for="(a, i) in agents" :key="'ag-' + i" class="needs-card glass" data-testid="needs-card">
        <div class="needs-card-top">
          <span class="needs-kind">执行体</span>
          <span class="needs-agent">{{ agentLabel(a.agent || a.name) }}</span>
        </div>
        <h3 class="needs-title">{{ a.title || a.reason || a.message || '执行体需要你处理' }}</h3>
        <p class="needs-question">{{ a.hint || a.next || '请打开执行体页查看状态' }}</p>
        <div class="needs-card-foot">
          <router-link to="/agents" class="needs-btn primary">去执行体页 →</router-link>
        </div>
      </article>
    </div>
  </div>
</template>

<script setup>
import { onMounted, onUnmounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import PageHeader from '../components/PageHeader.vue'
import InlineNotice from '../components/InlineNotice.vue'
import SkeletonBlock from '../components/SkeletonBlock.vue'
import { api } from '../api.js'
import { toast, showError, confirmAction } from '../feedback.js'
import { explainError } from '../utils/errors.js'
import { agentLabel } from '../utils/agents.js'

// embedded：作为「任务中心 → 需要你」标签页内嵌时，隐藏自带页头与刷新按钮
defineProps({ embedded: { type: Boolean, default: false } })

const router = useRouter()
const tasks = ref([])
const agents = ref([])
const digest = ref({ needs_you: 0, working: 0, done: 0, headline: '' })
const loading = ref(false)
const loaded = ref(false)
const error = ref('')
const busyId = ref('')
let timer = null

const KIND_TEXT = {
  confirm: '待确认', answer: '等你补充', choice: '等你选择', uncertain: '待裁决',
  permission: '客户端权限', info: '缺少信息', error: '执行失败', needs_you: '需要你',
}
function kindLabel(k) { return KIND_TEXT[k] || '需要你' }
function actionList(t) {
  return Array.isArray(t.error_actions) ? t.error_actions.map(a => ({
    id: a.action, label: a.label || a.action, primary: !!a.primary,
  })) : []
}
function askActions(t) {
  const acts = (t.ask && Array.isArray(t.ask.actions)) ? t.ask.actions : []
  return acts.filter(a => a && a.id && a.id !== 'none').slice(0, 3)
}
function ageText(sec) {
  const s = Number(sec || 0)
  if (!s) return ''
  if (s < 60) return '刚刚'
  if (s < 3600) return `${Math.floor(s / 60)} 分钟前`
  if (s < 86400) return `${Math.floor(s / 3600)} 小时前`
  return `${Math.floor(s / 86400)} 天前`
}

async function load() {
  if (loading.value) return
  loading.value = true
  error.value = ''
  try {
    const r = await api.attention()
    if (!r || r.ok === false) throw new Error((r && r.message) || '加载失败')
    tasks.value = r.tasks || []
    agents.value = r.agents || []
    const d = r.digest || {}
    digest.value = {
      needs_you: Number.isFinite(d.needs_you) ? d.needs_you : tasks.value.length,
      working: Number.isFinite(d.working) ? d.working : 0,
      done: Number.isFinite(d.done) ? d.done : 0,
      headline: d.headline || '',
    }
    loaded.value = true
  } catch (e) {
    error.value = explainError(e, '需要你处理事项加载失败').message
  } finally {
    loading.value = false
  }
}

function openTask(id) {
  if (id) router.push(`/tasks/${id}`)
}

async function doAskAction(t, a) {
  const id = String((a && a.id) || '')
  const raw = (Array.isArray(t.error_actions) ? t.error_actions : [])
    .find(x => x && x.action === id) || t.error_action || {}
  if (id === 'wait_retry') {
    const sec = Number(t.error_wait_s || 0)
    toast(sec > 0 ? `请求被限流，请约 ${sec} 秒后再试` : '请稍后重试', 'info')
    return
  }
  if (id === 'login' || id === 'check_app' || id === 'check_quota') {
    router.push('/agents')
    return
  }
  if (id === 'answer' || id === 'handoff') {
    openTask(t.task_id)
    return
  }
  if (id === 'copy_diag') {
    openTask(t.task_id)
    return
  }
  if (busyId.value) return
  const yes = await confirmAction({
    title: (a && a.label) || '重试任务',
    message: '按原任务文本和执行体创建一个新任务重试。',
    details: '原任务记录会保留；可能再次消耗执行体额度。',
    confirmLabel: '重试',
  })
  if (!yes) return
  busyId.value = t.task_id
  try {
    const r = await api.redeliver(t.task_id, t.agent || undefined, {
      drop_tiers: !!raw.drop_tiers,
    })
    if (r && r.ok === false) throw new Error(r.message || '没有创建新任务')
    toast('已重派：' + (r.new_task_id || ''), 'success')
    await load()
  } catch (e) {
    showError({ ...explainError(e, '重派失败'), retry: () => doAskAction(t, a) })
  } finally {
    busyId.value = ''
  }
}

async function confirm(t, ok) {
  if (busyId.value) return
  busyId.value = t.task_id
  try {
    const r = await api.confirmTask(t.task_id, ok)
    if (r && r.ok === false) throw new Error(r.message || '确认失败')
    toast(ok ? '已确认执行' : '已拒绝任务', 'success')
    await load()
  } catch (e) {
    showError({ ...explainError(e, '确认任务失败'), retry: () => confirm(t, ok) })
  } finally {
    busyId.value = ''
  }
}

onMounted(() => {
  load()
  timer = setInterval(() => { load() }, 5000)
})
onUnmounted(() => { if (timer) clearInterval(timer) })
</script>

<style scoped>
.needs-digest {
  display: flex; align-items: baseline; gap: 20px; flex-wrap: wrap;
  margin-bottom: 12px; padding-bottom: 12px; border-bottom: 1px solid var(--border-faint);
}
.needs-stat { display: flex; align-items: baseline; gap: 6px; }
.needs-stat span { font-size: 11.5px; color: var(--fg-dim); }
.needs-stat b { font-size: 17px; font-weight: 600; color: var(--fg); line-height: 1; }
.needs-stat.primary b { color: var(--warn); }
.needs-refresh {
  margin-left: auto; align-self: center; border: 0; border-radius: 7px;
  padding: 5px 8px; background: transparent; color: var(--fg-dim); font-size: 11.5px; cursor: pointer;
}
.needs-refresh:hover { background: var(--bg-hover); color: var(--fg); }
.needs-refresh:disabled { opacity: .5; cursor: default; }
.needs-loading { padding: 24px; margin-top: 10px; }
.needs-empty { padding: 22px 2px; }
.needs-empty b { font-size: 14px; color: var(--fg); }
.needs-empty p { margin: 6px 0 12px; font-size: 12px; color: var(--fg-dim); line-height: 1.65; max-width: 62ch; }
.needs-link { color: var(--accent); font-size: 12px; text-decoration: none; }
.needs-list { display: flex; flex-direction: column; gap: 8px; }
.needs-card { padding: 13px 15px; }
.needs-card-top { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-bottom: 6px; }
.needs-kind { font-size: 11px; color: var(--warn); }
.needs-agent { font-size: 11px; color: var(--fg-dim); }
.needs-code { font-size: 10.5px; color: var(--fg-faint); }
.needs-age { margin-left: auto; font-size: 10.5px; color: var(--fg-faint); }
.needs-title { margin: 0 0 4px; font-size: 13.5px; color: var(--fg); font-weight: 600; line-height: 1.45; }
.needs-question { margin: 0; font-size: 12.5px; line-height: 1.6; color: var(--fg-muted); white-space: pre-wrap; }
.needs-actions { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; margin-top: 8px; }
.needs-actions-label { font-size: 11px; color: var(--fg-faint); }
.needs-act-chip { font-size: 11px; color: var(--fg-dim); }
.needs-act-chip.primary { color: var(--accent); }
.needs-card-foot { display: flex; justify-content: flex-end; gap: 6px; flex-wrap: wrap; margin-top: 10px; }
.needs-btn {
  border: 1px solid var(--border); border-radius: 7px; padding: 5px 10px;
  background: transparent; color: var(--fg); font-size: 11.5px; cursor: pointer; text-decoration: none;
}
.needs-btn:hover { background: var(--bg-hover); }
.needs-btn.primary { border-color: var(--accent-line); background: var(--accent-soft); color: var(--accent); font-weight: 600; }
.needs-btn.danger { border-color: var(--bad-line); color: var(--bad); }
.needs-btn:disabled { opacity: .5; cursor: default; }
@media (max-width: 560px) {
  .needs-digest { gap: 12px 16px; }
  .needs-refresh { margin-left: 0; }
}
</style>
