<template>
  <Teleport to="body">
    <div v-if="open" class="cmdk-backdrop" @click.self="close" @keydown.capture="onCaptureKey">
      <section class="cmdk-dialog" role="dialog" aria-modal="true" aria-label="全局搜索与命令">
        <div class="cmdk-head">
          <AppIcon name="search" :size="16" />
          <input ref="inputEl" v-model="query" class="cmdk-input" type="text"
                 placeholder="搜索页面、任务、执行体、模板或命令…"
                 aria-label="搜索页面、任务、执行体、模板或命令"
                 autocomplete="off" spellcheck="false"
                 @keydown="onInputKey" />
          <button type="button" class="cmdk-esc" aria-label="关闭搜索" @click="close">Esc</button>
        </div>
        <div ref="listEl" class="cmdk-body">
          <template v-if="groups.length">
            <div v-for="g in groups" :key="g.label" class="cmdk-group">
              <div class="cmdk-group-label">{{ g.label }}</div>
              <button v-for="it in g.items" :key="it.key" type="button"
                      class="cmdk-row" :class="{ on: it.key === activeKeyResolved }"
                      :data-key="it.key"
                      @mouseenter="activeKey = it.key"
                      @click="choose(it)">
                <span class="cmdk-ic"><AppIcon :name="it.icon || 'search'" :size="14" /></span>
                <span class="cmdk-main">
                  <b>{{ it.label }}</b>
                  <small v-if="it.sub">{{ it.sub }}</small>
                </span>
                <span v-if="it.tag" class="cmdk-tag">{{ it.tag }}</span>
                <span class="cmdk-go">↵</span>
              </button>
            </div>
          </template>
          <div v-else class="cmdk-empty">
            <b>没有找到匹配项</b>
            <span>试试页面名、任务标题、执行体名称或模板标题。</span>
          </div>
        </div>
        <div class="cmdk-foot">
          <span><kbd>↑</kbd><kbd>↓</kbd> 选择</span>
          <span><kbd>Enter</kbd> 打开</span>
          <span><kbd>Esc</kbd> 关闭</span>
          <span class="cmdk-foot-r">Ctrl K 随时打开</span>
        </div>
      </section>
    </div>
  </Teleport>
</template>

<script setup>
import { computed, nextTick, ref, watch, onMounted, onUnmounted } from 'vue'
import { useRouter } from 'vue-router'
import AppIcon from './AppIcon.vue'
import { overview } from '../utils/overviewStore.js'
import { api } from '../api.js'
import { agentLabel } from '../utils/agents.js'
import { statusLabel } from '../utils/taskStatus.js'

const props = defineProps({ open: { type: Boolean, default: false } })
const emit = defineEmits(['close', 'action'])
const router = useRouter()
const inputEl = ref(null)
const listEl = ref(null)
const query = ref('')
const activeKey = ref('')
let restoreFocus = null

const PAGES = [
  { label: '首页', to: '/home', icon: 'home', kw: 'home 派发 首页' },
  { label: '任务中心', to: '/tasks', icon: 'tasks', kw: 'tasks 任务 列表' },
  { label: '需要你', to: '/tasks?tab=action', icon: 'alert', kw: 'needs 需要你 待处理 确认' },
  { label: '自动化', to: '/automations', icon: 'clock', kw: 'automation 自动化 定时 签到 计划 流水线' },
  { label: '模板库', to: '/automations?view=templates', icon: 'file', kw: 'templates 模板 库' },
  { label: '记忆', to: '/memory', icon: 'spark', kw: 'memory 记忆 告警 工作区 项目 a2a' },
  { label: '决策记忆', to: '/memory?view=decisions', icon: 'branch', kw: 'decisions 决策 偏好' },
  { label: '执行体', to: '/agents', icon: 'bot', kw: 'agents 执行体 应用 登录 签到' },
  { label: '用量', to: '/usage', icon: 'chart', kw: 'usage 用量 积分 额度 模型 会话' },
  { label: '设置', to: '/settings', icon: 'sliders', kw: 'settings 设置 更新 接入 隐私' },
  { label: '诊断', to: '/settings?view=diag', icon: 'bolt', kw: 'diag 诊断 体检 日志' },
  { label: '帮助与反馈', to: '/help', icon: 'book', kw: 'help 帮助 快捷键 反馈' },
  { label: '高级接入', to: '/plugins', icon: 'grid', kw: 'plugins 插件 高级 接入' }
]
const ACTIONS = [
  { id: 'new-task', label: '新建任务', sub: '回到首页并聚焦输入框（N）', icon: 'plus', kw: 'new task 新建 任务 发任务' },
  { id: 'toggle-theme', label: '切换深浅主题', sub: '深色 / 白亮', icon: 'sun', kw: 'theme 主题 亮色 暗色' },
  { id: 'toggle-language', label: '切换语言 / Switch language', sub: '中文 / English（即时生效）', icon: 'globe', kw: 'language english chinese 语言 英文 中文 i18n' },
  { id: 'feedback', label: '反馈问题或建议', sub: '本地生成脱敏摘要，不自动上传', icon: 'info', kw: 'feedback 反馈 建议 问题' }
]

const templates = ref([])
const plans = ref([])
let extraLoadedAt = 0
let extraLoading = false

function norm(s) { return String(s || '').toLowerCase() }
function matchScore(q, fields) {
  if (!q) return 1
  let best = 0
  for (const raw of fields) {
    const s = norm(raw)
    if (!s) continue
    if (s === q) best = Math.max(best, 10)
    else if (s.startsWith(q)) best = Math.max(best, 7)
    else if (s.includes(q)) best = Math.max(best, 4)
    else {
      // 多词查询：每个词都命中才保留，避免长标题漏搜
      const parts = q.split(/\s+/).filter(Boolean)
      if (parts.length > 1 && parts.every(p => s.includes(p))) best = Math.max(best, 2)
    }
  }
  return best
}

function taskTitle(t) {
  const s = String((t && (t.prompt || t.title || t.task_id)) || '').trim()
  return s || '未命名任务'
}

function buildStatic() {
  return [
    ...PAGES.map(p => ({
      key: 'page:' + p.to, kind: 'route', label: p.label, to: p.to, icon: p.icon,
      tag: '页面', fields: [p.label, p.kw, p.to]
    })),
    ...ACTIONS.map(a => ({
      key: 'action:' + a.id, kind: 'action', id: a.id, label: a.label, sub: a.sub,
      icon: a.icon, tag: '命令', fields: [a.label, a.kw]
    }))
  ]
}

const groups = computed(() => {
  const q = norm(query.value.trim())
  const out = []
  const take = (arr) => {
    const scored = arr.map(it => ({ it, s: matchScore(q, it.fields || [it.label]) }))
      .filter(x => x.s > 0)
    if (q) scored.sort((a, b) => b.s - a.s)
    return scored.slice(0, q ? 6 : 5).map(x => x.it)
  }
  // 页面 / 命令
  const statics = buildStatic()
  const pages = take(statics.filter(x => x.kind === 'route'))
  if (pages.length) out.push({ label: '页面', items: pages })
  const actions = take(statics.filter(x => x.kind === 'action'))
  if (actions.length) out.push({ label: '命令', items: actions })

  // 任务（来自壳层共享 overview，不额外轮询）
  const tasks = (overview.tasks || []).slice(0, 200).map(t => ({
    key: 'task:' + t.task_id, kind: 'route', label: taskTitle(t),
    sub: [agentLabel(t.active_agent || t.agent), statusLabel(t.status || 'pending'),
          t.task_id].filter(Boolean).join(' · '),
    to: `/tasks/${t.task_id}`, icon: 'tasks', tag: t.needs_action ? '需要你' : '任务',
    fields: [taskTitle(t), t.task_id, agentLabel(t.agent), t.model, t.last_event, t.error_code]
  }))
  const hitTasks = take(tasks)
  if (hitTasks.length) out.push({ label: '任务', items: hitTasks })

  // 模板
  const tpls = templates.value.map(t => ({
    key: 'tpl:' + t.id, kind: 'template', label: t.title || (t.text || '').slice(0, 30),
    sub: (t.text || '').slice(0, 80), icon: 'file', tag: '模板',
    text: t.text || '', fields: [t.title, t.text, t.agent]
  }))
  const hitTpls = take(tpls)
  if (hitTpls.length) out.push({ label: '任务模板', items: hitTpls })

  // 最近计划
  const recentPlans = plans.value.map(p => ({
    key: 'plan:' + p.plan_id, kind: 'route', label: p.title || p.goal || p.plan_id,
    sub: ['计划', planStatusText(p.status), `${(p.steps || []).filter(s => s.status === 'done').length}/${(p.steps || []).length} 步`].join(' · '),
    to: '/automations', icon: 'branch', tag: '计划',
    fields: [p.title, p.goal, p.plan_id, p.template_name]
  }))
  const hitPlans = take(recentPlans)
  if (hitPlans.length) out.push({ label: '任务计划', items: hitPlans })

  // 执行体
  const agents = (overview.agents || []).map(a => ({
    key: 'agent:' + a.name, kind: 'route', label: agentLabel(a.name),
    sub: a.description ? String(a.description).slice(0, 90) : '本机执行体',
    to: '/agents', icon: 'bot', tag: '执行体',
    fields: [a.name, agentLabel(a.name), a.description]
  }))
  const hitAgents = take(agents)
  if (hitAgents.length) out.push({ label: '执行体', items: hitAgents })
  return out
})

const flatItems = computed(() => groups.value.flatMap(g => g.items))
const activeKeyResolved = computed(() => {
  const list = flatItems.value
  if (!list.length) return ''
  return list.some(x => x.key === activeKey.value) ? activeKey.value : list[0].key
})

function planStatusText(s) {
  return ({
    draft: '草稿', running: '执行中', waiting_approval: '待批准',
    waiting_human: '待验收', done: '已完成', failed: '失败', stopped: '已停止'
  }[s] || s || '')
}

async function loadExtras(force = false) {
  if (extraLoading) return
  if (!force && Date.now() - extraLoadedAt < 60000) return
  extraLoading = true
  try {
    const [t, p] = await Promise.allSettled([api.templates(), api.plans()])
    if (t.status === 'fulfilled' && t.value && t.value.ok !== false) {
      templates.value = t.value.items || []
    }
    if (p.status === 'fulfilled' && p.value && p.value.ok !== false) {
      plans.value = (p.value.plans || []).slice(0, 20)
    }
    extraLoadedAt = Date.now()
  } finally {
    extraLoading = false
  }
}

function close() {
  emit('close')
}
function choose(it) {
  if (!it) return
  if (it.kind === 'action') {
    emit('action', it.id)
    close()
    return
  }
  if (it.kind === 'template') {
    router.push({ path: '/home', query: { draft: it.text } })
    close()
    return
  }
  if (it.to) router.push(it.to)
  close()
}
function move(step) {
  const list = flatItems.value
  if (!list.length) return
  const cur = activeKeyResolved.value
  let idx = list.findIndex(x => x.key === cur)
  if (idx < 0) idx = 0
  idx = (idx + step + list.length) % list.length
  activeKey.value = list[idx].key
  nextTick(() => {
    const el = listEl.value && listEl.value.querySelector(`[data-key="${CSS.escape(list[idx].key)}"]`)
    if (el && el.scrollIntoView) el.scrollIntoView({ block: 'nearest' })
  })
}
function onInputKey(e) {
  if (e.isComposing) return
  if (e.key === 'ArrowDown') { e.preventDefault(); move(1) }
  else if (e.key === 'ArrowUp') { e.preventDefault(); move(-1) }
  else if (e.key === 'Enter') {
    e.preventDefault()
    const list = flatItems.value
    const it = list.find(x => x.key === activeKeyResolved.value)
    if (it) choose(it)
  } else if (e.key === 'Escape') {
    e.preventDefault(); e.stopPropagation(); close()
  } else if (e.key === 'Tab') {
    // 焦点留在搜索框内，避免 Tab 跳到背景页面
    e.preventDefault()
  }
}
function onCaptureKey(e) {
  if (e.key === 'Escape') {
    e.preventDefault(); e.stopPropagation(); close()
  }
}

watch(() => props.open, async (v) => {
  if (v) {
    restoreFocus = document.activeElement
    query.value = ''
    activeKey.value = ''
    await nextTick()
    if (inputEl.value) inputEl.value.focus()
    loadExtras()
  } else if (restoreFocus && restoreFocus.focus) {
    try { restoreFocus.focus() } catch { /* 元素可能已被卸载 */ }
    restoreFocus = null
  }
})
watch(query, () => { activeKey.value = '' })
onMounted(() => {})
onUnmounted(() => {})
</script>

<style scoped>
.cmdk-backdrop {
  position: fixed;
  inset: 0;
  z-index: 1070;
  display: flex;
  justify-content: center;
  align-items: flex-start;
  padding: min(14vh, 110px) 18px 18px;
  background: rgb(var(--shade) / 0.55);
  -webkit-backdrop-filter: blur(4px);
  backdrop-filter: blur(4px);
}
.cmdk-dialog {
  width: min(620px, 100%);
  max-height: min(76vh, 620px);
  display: flex;
  flex-direction: column;
  overflow: hidden;
  border: 1px solid var(--border-strong);
  border-radius: var(--r-lg);
  background: var(--bg-card);
  box-shadow: var(--shadow-pop);
}
.cmdk-head {
  flex: none;
  display: flex;
  align-items: center;
  gap: 9px;
  padding: 11px 14px;
  border-bottom: 1px solid var(--border-faint);
  color: var(--fg-faint);
}
.cmdk-input {
  flex: 1;
  min-width: 0;
  border: 0;
  outline: none;
  background: transparent;
  color: var(--fg);
  font: inherit;
  font-size: 14px;
  line-height: 1.4;
}
.cmdk-input::placeholder { color: var(--fg-faint); }
.cmdk-esc {
  flex: none;
  padding: 2px 7px;
  border: 1px solid var(--border-faint);
  border-radius: 5px;
  background: transparent;
  color: var(--fg-faint);
  font-family: var(--mono);
  font-size: 10px;
  cursor: pointer;
}
.cmdk-esc:hover { color: var(--fg); border-color: var(--border-strong); }
.cmdk-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 6px 0;
}
.cmdk-group { padding: 2px 0 4px; }
.cmdk-group-label {
  padding: 5px 14px 3px;
  font-size: 10px;
  letter-spacing: .04em;
  color: var(--fg-faint);
}
.cmdk-row {
  display: flex;
  align-items: center;
  gap: 9px;
  width: 100%;
  padding: 7px 14px;
  border: 0;
  background: transparent;
  color: var(--fg);
  font: inherit;
  text-align: left;
  cursor: pointer;
}
.cmdk-row.on { background: var(--bg-hover); }
.cmdk-ic {
  flex: none;
  display: inline-grid;
  place-items: center;
  width: 24px;
  height: 24px;
  border: 1px solid var(--border-faint);
  border-radius: 6px;
  color: var(--fg-dim);
}
.cmdk-main { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 1px; }
.cmdk-main b {
  font-size: 12.5px;
  font-weight: 550;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.cmdk-main small {
  font-size: 10.5px;
  color: var(--fg-faint);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.cmdk-tag {
  flex: none;
  padding: 1px 6px;
  border: 1px solid var(--border-faint);
  border-radius: 99px;
  font-size: 9.5px;
  color: var(--fg-faint);
}
.cmdk-go { flex: none; color: var(--fg-faint); font-size: 11px; opacity: 0; }
.cmdk-row.on .cmdk-go { opacity: 1; color: var(--accent); }
.cmdk-empty {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 28px 18px;
  text-align: center;
  color: var(--fg-faint);
  font-size: 11.5px;
}
.cmdk-empty b { color: var(--fg-muted); font-size: 12.5px; }
.cmdk-foot {
  flex: none;
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 8px 14px;
  border-top: 1px solid var(--border-faint);
  color: var(--fg-faint);
  font-size: 10px;
}
.cmdk-foot-r { margin-left: auto; }
.cmdk-foot kbd {
  display: inline-block;
  margin-right: 2px;
  padding: 0 4px;
  border: 1px solid var(--border-faint);
  border-radius: 4px;
  font-family: var(--mono);
  font-size: 9px;
  line-height: 1.5;
}
@media (max-width: 720px) {
  .cmdk-backdrop { padding: 14px; align-items: flex-start; }
  .cmdk-dialog { max-height: 80vh; border-radius: 12px; }
  .cmdk-foot { flex-wrap: wrap; gap: 6px 10px; }
  .cmdk-foot-r { margin-left: 0; }
}
</style>
