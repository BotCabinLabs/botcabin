<template>
  <div class="page">
    <PageHeader icon="tasks" eyebrow="Operations · 任务" title="任务中心" subtitle="全生命周期可见 · 控制面 · 分叉待选" />
    <div class="flex gap-2 mb-5 flex-wrap">
      <button v-for="t in tabs" :key="t.key" @click="cur = t.key"
              class="px-3 py-1.5 rounded-lg text-sm transition-all"
              :class="cur === t.key ? 'bg-cyan-500/15 text-cyan-400 border border-cyan-500/30'
                      : 'text-white/50 hover:text-white/80 border border-transparent'">
        {{ t.label }} <span class="ml-1 text-xs opacity-60">{{ counts[t.key] || 0 }}</span>
      </button>
      <router-link to="/home"
                   class="px-3 py-1.5 rounded-lg text-sm text-white/40 hover:text-white/70 transition-all">
        ＋ 新建任务
      </router-link>
      <button @click="load()" class="ml-auto px-3 py-1.5 rounded-lg text-sm
              text-white/40 hover:text-white/70 transition-all">↻ 刷新</button>
    </div>


    <div v-if="loading" class="glass p-5"><SkeletonBlock :rows="5" /></div>
    <div v-else-if="error" class="glass p-5">
      <InlineNotice type="error" title="无法加载任务" :message="error"
                    action-text="重试" @action="load" />
    </div>
    <div v-else-if="!filtered.length" class="empty-state glass">
      <span class="empty-mark" aria-hidden="true">✦</span>
      <b>{{ emptyText[cur] }}</b>
      <p>{{ emptyHint[cur] }}</p>
      <div class="empty-actions">
        <button class="empty-primary" @click="focusComposer">发一个任务</button>
        <button v-if="cur !== 'done' && counts.done" class="empty-ghost"
                @click="cur = 'done'">查看历史 {{ counts.done }}</button>
        <button v-if="cur !== 'running' && counts.running" class="empty-ghost"
                @click="cur = 'running'">进行中 {{ counts.running }}</button>
      </div>
    </div>
    <div v-else class="space-y-2">
      <div v-for="t in filtered" :key="t.task_id + t.ts"
           class="task-card glass" role="button" tabindex="0"
           :aria-expanded="!!convOpen[t.task_id]"
           @click="openConv(t)"
           @keydown.enter.self.prevent="openConv(t)"
           @keydown.space.self.prevent="openConv(t)">
        <!-- 头行: 状态胶囊 + 自动标题 + agent/时间 -->
        <div class="tc-head">
          <span class="st-pill" :class="'st-' + t.status">
            <i v-if="['running','dispatching'].includes(t.status)" class="st-dot"></i>
            {{ statusLabel(t.status) }}</span>
          <span class="tc-title" :title="maskPaths(t.prompt)">{{ taskTitle(t) }}</span>
          <!-- C2 内联审批: confirm/pending 卡上直接裁决 -->
          <template v-if="['confirm','pending'].includes(t.status)">
            <button @click.stop="doConfirm(t.task_id, true)" title="确认执行"
                    class="tc-act ok">✓ 执行</button>
            <button @click.stop="doConfirm(t.task_id, false)" title="拒绝关闭"
                    class="tc-act bad">✖ 拒绝</button>
          </template>
          <span class="tc-meta">
            <span class="agent-chip2">{{ agentLabel(t.agent) }}</span>
            <span v-if="['running','dispatching'].includes(t.status) && t.phase"
                  class="phase-chip">{{ phaseLabel(t) }}</span>
            <span v-if="t.effort" class="effort-chip"
                  :title="'推理强度 ' + t.effort">{{ effortLabel(t.effort) }}</span>
            <!-- 实际生效的产品档位(2026-12-13): 这单用了哪一档, 悬停看完整说明 -->
            <span v-for="tg in (t.tiers || [])" :key="tg.kind" class="effort-chip tier-chip"
                  :title="tierTitle(tg)">
              {{ tierLabel(tg) }}
            </span>
            <span v-if="['running','dispatching'].includes(t.status)"
                  class="tc-elapsed" :title="'开单 ' + fmtClock(t.ts)">
              {{ liveElapsed(t.ts) }}</span>
            <span v-else>{{ fmtTs(t.ts) }}</span>
          </span>
        </div>
        <!-- 需处理提示(2026-12-14): 不只靠状态色, 卡上直接说清要用户做什么 -->
        <div v-if="needsAction(t)" class="tc-need" @click.stop>
          <span class="tc-need-badge">{{ needLabel(t) }}</span>
          <span class="tc-need-text" :title="maskPaths(needReason(t))">{{ maskPaths(needReason(t)) }}</span>
          <span class="tc-need-guide">{{ needGuide(t) }}</span>
        </div>
        <!-- 等你选择: 选项直接列在卡上, 回复序号即可(2026-12-14) -->
        <div v-if="needsAction(t) && (t.fork_options || []).length"
             class="tc-opts" @click.stop>
          <span v-for="(o, i) in t.fork_options" :key="i" class="tc-opt">
            <b>{{ i + 1 }}</b>{{ maskPaths(o) }}
          </span>
        </div>
        <!-- 次要行: 最近回复预览(单行) / 错误码 + 人话指引 -->
        <div v-if="t.error_code" class="tc-sub">
          <span class="text-red-400">{{ t.error_label || t.error_code }}</span>
          <span class="text-white/30">·</span>
          <span class="truncate" :title="maskPaths(t.error_hint || t.reply)">
            {{ maskPaths(t.error_hint) || maskPaths(t.reply).slice(0, 100) }}</span>
        </div>
        <div v-else-if="t.reply" class="tc-sub"
             @click.stop="expanded[t.task_id] = !expanded[t.task_id]">
          {{ maskPaths(t.reply).slice(0, 110) }}
          <span v-if="t.reply.length > 110 && !expanded[t.task_id]"
                class="text-cyan-400/50">…</span>
        </div>
        <!-- 次要行: task_id + 模型(最弱化) -->
        <div class="tc-id" :title="t.task_id">
          {{ t.task_id }}<span v-if="t.model"> · {{ t.model }}</span>
        </div>
        <!-- hover 操作(运行/暂停/重派) -->
        <div class="tc-ops">
          <button v-if="['running','dispatching'].includes(t.status)"
                  @click.stop="doControl(t.task_id, 'stop')"
                  class="tc-btn bad">■ 停止</button>
          <button v-if="['running','dispatching'].includes(t.status)"
                  @click.stop="doControl(t.task_id, 'pause')"
                  class="tc-btn">⏸ 暂停</button>
          <button v-if="t.status === 'paused'"
                  @click.stop="doControl(t.task_id, 'resume')"
                  class="tc-btn ok">▶ 继续</button>
          <button v-if="['failed','cancelled'].includes(t.status)"
                  @click.stop="doRedeliver(t)"
                  class="tc-btn">↻ 重派</button>
        </div>
        <!-- 继续执行(2026-12-14): 未归档任务都可以继续; done/failed 也是同一任务追加回合 -->
        <div v-if="showContinue(t)" class="tc-follow" @click.stop>
          <input v-model="fuText[t.task_id]" type="text"
                 :placeholder="followPlaceholder(t)"
                 class="tc-follow-input"
                 @keyup.enter="doFollowUp(t.task_id)" />
          <button @click="doFollowUp(t.task_id)"
                  :disabled="!fuText[t.task_id]?.trim() || fuBusy[t.task_id]"
                  class="send-btn" style="padding: 5px 14px;">
            {{ fuBusy[t.task_id] ? '发送中…' : '继续' }}</button>
        </div>
        <!-- 换执行体接力: 会先把任务上下文发给目标执行体, 必须确认 -->
        <div v-if="canHandoff(t)" class="tc-handoff" @click.stop>
          <span class="tc-handoff-label">换执行体接力</span>
          <button v-for="a in handoffCandidates(t)" :key="a.name" type="button"
                  class="tc-btn" :disabled="hoBusy[t.task_id]"
                  @click="doHandoff(t, a.name)">
            {{ agentLabel(a.name) }}</button>
        </div>
        <!-- 展开的完整回复 -->
        <div v-if="expanded[t.task_id] && t.reply" class="tc-full"
             @click.stop>
          <div class="conv-md" v-html="renderMd(maskPaths(t.reply))"></div>
        </div>
        <!-- 任务过程工作区(参考 Manus/Devin 任务详情: 过程 stepper + 对话流) -->
        <div v-if="convOpen[t.task_id]" class="ws mt-3 rounded-xl
             bg-black/20 border border-white/10 p-4 space-y-4 max-h-[520px] overflow-y-auto"
             @click.stop>
          <div class="ws-head">
            <span class="ws-title">{{ taskTitle(t) }}</span>
            <span class="st-pill" :class="'st-' + t.status">{{ statusLabel(t.status) }}</span>
            <span v-if="['running','dispatching'].includes(t.status) && t.phase"
                  class="phase-chip">{{ phaseLabel(t) }}</span>
            <button type="button" class="ws-close" aria-label="关闭任务详情"
                    @click="convOpen[t.task_id] = false">✕</button>
          </div>
          <!-- 过程时间线(2026-12-14): 由后端事件驱动, 不再用"轮次>0"猜进度 -->
          <div class="ws-timeline">
            <div v-for="(ev, i) in (t.events || [])" :key="i"
                 class="tl-row" :class="'tl-' + (ev.kind || 'info')">
              <span class="tl-time mono">{{ fmtClock(ev.ts) }}</span>
              <span class="tl-rail"><i></i></span>
              <span class="tl-main">
                <b>{{ ev.label }}</b>
                <small v-if="ev.detail">{{ maskPaths(ev.detail) }}</small>
              </span>
            </div>
            <div v-if="!(t.events || []).length" class="tl-empty">
              旧任务没有过程事件；新任务会从受理开始逐条记录。
            </div>
          </div>
          <!-- 任务记忆(2026-12-14): 链路/会话/项目 memory.md/轮次/排队跟进 -->
          <div class="ws-memory">
            <div class="wm-head">任务记忆 <span>累积上下文</span></div>
            <div class="wm-grid">
              <div class="wm-cell">
                <span>任务链</span>
                <b :title="t.chain_id || ''">{{ chainLabel(t) }}</b>
              </div>
              <div class="wm-cell">
                <span>会话</span>
                <b :title="t.session_title || ''">{{ t.session_title || '尚未记录' }}</b>
              </div>
              <div class="wm-cell">
                <span>项目记忆</span>
                <b>{{ memoryLabel(t) }}</b>
              </div>
              <div class="wm-cell">
                <span>轮次 / 跟进</span>
                <b>{{ t.turns || 1 }} 轮 · {{ t.followups_queued || 0 }} 条排队</b>
              </div>
            </div>
            <div v-if="t.memory && t.memory.path" class="wm-path mono"
                 :title="t.memory.path">{{ maskPaths(t.memory.path) }}</div>
            <!-- 决策记录(2026-12-14): 这单经历过哪些待选择/待确认, 各自怎么处置 -->
            <div v-if="(t.decisions || []).length" class="wm-extra">
              <div v-for="(d, i) in t.decisions.slice(-5)" :key="i" class="wm-line">
                <span class="wm-dec" :class="'dec-' + d.decision">{{ d.decision_label }}</span>
                · {{ d.kind_label }} · {{ maskPaths(d.question).slice(0, 70) }}
                <small v-if="d.answer">{{ maskPaths(d.answer).slice(0, 60) }}</small>
              </div>
            </div>
            <div v-if="(t.follow_ups || []).length" class="wm-extra">
              <div v-for="(f, i) in t.follow_ups" :key="i" class="wm-line">
                ↳ 待续发：{{ maskPaths(f) }}
              </div>
            </div>
            <div v-if="(t.turns_detail || []).length" class="wm-extra">
              <div v-for="td in t.turns_detail.slice(-3)" :key="td.turn" class="wm-line">
                第 {{ td.turn }} 轮 · {{ td.seconds }}s · {{ maskPaths(td.reply).slice(0, 90) }}
              </div>
            </div>
          </div>
          <!-- 对话流 -->
          <div class="ws-chat">
            <div class="flex justify-end">
              <div class="max-w-[80%] px-3 py-2 rounded-2xl rounded-br-sm
                          bg-cyan-500/15 border border-cyan-500/25 text-sm text-white/85
                          whitespace-pre-wrap">{{ maskPaths(t.prompt) || '(无文本)' }}</div>
            </div>
            <div class="flex justify-start">
              <div v-if="t.reply" class="max-w-[85%] px-3 py-2 rounded-2xl rounded-bl-sm
                          bg-white/5 border border-white/10 text-sm text-white/75
                          conv-md" v-html="renderMd(t.reply)"></div>
              <div v-else class="px-3 py-2 text-xs text-white/30">
                {{ ['done'].includes(t.status) ? '(无回复文本)' : '执行中…' }}
              </div>
            </div>
            <div v-if="t.follow_ups_queued" class="text-[10px] text-amber-400/60 pl-1">
              ↳ {{ t.follow_ups_queued }} 条跟进指令排队中,将自动续发
            </div>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref, computed, onMounted, onUnmounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import PageHeader from '../components/PageHeader.vue'
import InlineNotice from '../components/InlineNotice.vue'
import SkeletonBlock from '../components/SkeletonBlock.vue'
import { api } from '../api.js'
import { toast, showError, confirmAction } from '../feedback.js'
import { explainError, serverError } from '../utils/errors.js'
import { relTime, dur, fmtClock } from '../utils/fmt.js'
import { agentLabel } from '../utils/agents.js'
import { maskPaths } from '../utils/text.js'

const tabs = [
  { key: 'confirm', label: '待确认' },
  { key: 'running', label: '进行中' },
  { key: 'action', label: '需处理' },
  { key: 'paused', label: '已暂停' },
  { key: 'done', label: '历史' },
]
const cur = ref('confirm')
const tasks = ref([])
const router = useRouter()
const route = useRoute()
const pendingOpen = ref('')
const loading = ref(true)
const error = ref('')
const fuText = ref({})
const fuBusy = ref({})
const agents = ref([])
const hoBusy = ref({})
const expanded = ref({})
const convOpen = ref({})

// C3 自动刷新(5s, 页面不可见时暂停 — 照 EXECUTION-PLAN M2-C3)
let pollTimer = null
function startPolling() {
  if (pollTimer) return
  pollTimer = setInterval(() => {
    if (!document.hidden) load(true)
  }, 5000)
}
function stopPolling() {
  if (pollTimer) { clearInterval(pollTimer); pollTimer = null }
}
onMounted(() => {
  const tab = String(route.query.tab || '')
  if (tabs.some(t => t.key === tab)) cur.value = tab
  pendingOpen.value = String(route.query.open || '')
  load()
  loadAgents()
  startPolling()
})
onUnmounted(stopPolling)

// C1 轻量 markdown(转义优先, 支持代码块/行内码/粗体/换行 — 零依赖)
function escapeHtml(s) {
  return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
}
function renderMd(src) {
  if (!src) return ''
  const esc = escapeHtml(src)
  const blocks = []
  // 代码块先摘出
  const withCode = esc.replace(/```(\w*)\n([\s\S]*?)```/g, (_, lang, code) => {
    blocks.push('<pre class="bg-black/40 rounded-lg p-2 my-1 overflow-x-auto'
                + ' text-xs font-mono text-cyan-200/90">'
                + code.replace(/\n$/, '') + '</pre>')
    return '\u0000CB' + (blocks.length - 1) + '\u0000'
  })
  const inline = withCode
    .replace(/`([^`\n]+)`/g,
             '<code class="bg-white/10 rounded px-1 text-cyan-200/90">$1</code>')
    .replace(/\*\*([^*\n]+)\*\*/g, '<strong class="text-white/90">$1</strong>')
    .replace(/\n/g, '<br/>')
  return inline.replace(/\u0000CB(\d+)\u0000/g, (_, i) => blocks[+i])
}

function openConv(t) {
  convOpen.value[t.task_id] = !convOpen.value[t.task_id]
}

// C2 内联审批
async function doConfirm(taskId, ok) {
  try {
    const r = await api.confirmTask(taskId, ok)
    if (r && r.ok === false) {
      showError({
        ...serverError(ok ? '确认失败' : '拒绝失败',
          r.message || '操作没有生效', JSON.stringify(r, null, 2)),
        retry: () => doConfirm(taskId, ok),
      })
    } else {
      toast((r && r.message) || (ok ? '已确认执行' : '已拒绝'), ok ? 'success' : 'info')
    }
  } catch (e) {
    showError({
      ...explainError(e, ok ? '确认失败' : '拒绝失败'),
      retry: () => doConfirm(taskId, ok),
    })
  }
  setTimeout(() => load(true), 800)
}

// A13 失败重派
async function doRedeliver(t) {
  try {
    const r = await api.redeliver(t.task_id, t.agent || undefined)
    if (r && r.ok === false) {
      showError({
        ...serverError('重派失败', r.message || '没有创建新任务', JSON.stringify(r, null, 2)),
        retry: () => doRedeliver(t),
      })
    } else {
      toast('已重派: ' + (r.new_task_id || ''), 'success')
    }
  } catch (e) {
    showError({
      ...explainError(e, '重派失败'),
      retry: () => doRedeliver(t),
    })
  }
  setTimeout(() => load(true), 1500)
}

const filtered = computed(() => {
  if (cur.value === 'confirm')
    return tasks.value.filter(t => ['confirm', 'pending'].includes(t.status))
  if (cur.value === 'action')
    return tasks.value.filter(t => needsAction(t))
  if (cur.value === 'paused')
    return tasks.value.filter(t => t.status === 'paused')
  if (cur.value === 'running')
    // v2 修复(2026-12-04): 与 counts.running 对齐, awaiting_input 也列出
    // (此前计数含 awaiting 但列表排除 → 任务"隐形", 计 19 条实际看不到)
    return tasks.value.filter(t => ['running', 'dispatching', 'awaiting_input'].includes(t.status))
  return tasks.value.filter(t => ['done', 'failed', 'cancelled'].includes(t.status)
    && !needsAction(t))
})

const counts = computed(() => ({
  confirm: tasks.value.filter(t => ['confirm','pending'].includes(t.status)).length,
  action: tasks.value.filter(t => needsAction(t)).length,
  running: tasks.value.filter(t => ['running','dispatching','awaiting_input'].includes(t.status)).length,
  paused: tasks.value.filter(t => t.status === 'paused').length,
  done: tasks.value.filter(t => ['done','failed','cancelled'].includes(t.status)
    && !needsAction(t)).length,
}))

const emptyText = {
  confirm: '没有需要确认的任务', action: '没有需要你处理的任务',
  running: '没有正在执行的任务', paused: '没有暂停的任务',
  done: '还没有已完成的任务'
}
const emptyHint = {
  confirm: '新任务会先停在这里，等你确认执行；也可以直接在看板里批准。',
  action: '执行体提问、需要确认或客户端权限拦截时，会集中出现在这里。',
  running: '从首页输入框派发任务，进度会在这里实时更新。',
  paused: '暂停的任务会保留在这里，随时可以继续。',
  done: '完成、失败和取消的任务会归档在这里。'
}
function focusComposer() {
  router.push('/home')
}

function dotClass(s) {
  if (s === 'done') return 'g'
  if (s === 'failed') return 'r'
  if (['running','awaiting_input','confirm','pending','paused'].includes(s)) return 'y'
  return 'gy'
}
function statusLabel(s) {
  return { confirm:'待确认', pending:'排队中', dispatching:'派发中',
           running:'执行中', awaiting_input:'等待指令', paused:'已暂停',
           done:'完成', failed:'失败', cancelled:'已取消' }[s] || s
}
const PHASE_LABEL = {
  accepted: '已受理', preparing: '准备执行体', waiting_reply: '等待回复',
  running: '执行中', dispatching: '派发中', queued: '排队中',
  awaiting_input: '等你回复', paused: '已暂停', done: '已完成',
  failed: '失败', cancelled: '已停止'
}
function phaseLabel(t) {
  return PHASE_LABEL[t.phase] || PHASE_LABEL[t.status] || t.phase || ''
}
function needsAction(t) {
  if (!t) return false
  if (t.error_code === 'SEND_FAIL'
      && Date.now() / 1000 - (t.ts || 0) > 2 * 3600) return false
  if (t.needs_action) return true
  if (t.status === 'awaiting_input') return true
  return ['CONFIRM_REQUIRED', 'MISSING_INFO', 'SEND_FAIL'].includes(t.error_code)
}
function needReason(t) {
  if (t.needs_action_reason) return t.needs_action_reason
  if (t.error_hint) return t.error_hint
  if (t.status === 'awaiting_input') return '执行体在等你选择或补充信息'
  return '需要你处理'
}
function needLabel(t) {
  if (t.needs_action_kind === 'confirm') return '需要确认'
  if (t.needs_action_kind === 'permission') return '客户端权限'
  if (t.needs_action_kind === 'info') return '缺少信息'
  if (t.needs_action_kind === 'choice') return '等你选择'
  return '需处理'
}
function needGuide(t) {
  if (t.needs_action_kind === 'permission')
    return '到客户端点“允许”后，再点“重派”'
  if (t.needs_action_kind === 'choice')
    return (t.fork_options || []).length
      ? '在下方回复序号（如 2）或直接说明' : '在下方回复，或打开详情看选项'
  if (t.needs_action_kind === 'confirm')
    return '在下方输入“确认执行”继续，或修改后重派'
  return '在下方补充一句后继续'
}
function chainLabel(t) {
  if (t.chain && t.chain.chain_id) {
    return t.chain.chain_id + ' · ' + (t.chain.turns || 1) + ' 个任务 · '
      + (t.turns || 1) + ' 轮'
  }
  return t.chain_id || '单任务（完成后成链）'
}
function memoryLabel(t) {
  const m = t.memory || {}
  if (m.injected) return '已携带 ' + (m.chars || 0) + ' 字'
  return '未携带项目记忆'
}
// 自动标题(参考 Manus/Devin 会话卡): 剥模板前缀, 取第一行, 截 28 字
function taskTitle(t) {
  let s = maskPaths(t.prompt).trim()
  s = s.replace(/^(协助开发任务|实际任务|接力任务|快速任务)[:：]\s*/i, '')
  s = s.replace(/^(用|让)\s*\S+\s*(回答|执行)[:：]\s*/i, '')
  s = s.split('\n')[0]
  return s.length > 30 ? s.slice(0, 30) + '…' : (s || t.task_id)
}
function statusColor(s) {
  if (s === 'done') return 'text-emerald-400'
  if (s === 'failed') return 'text-red-400'
  if (['running','awaiting_input'].includes(s)) return 'text-cyan-400'
  if (s === 'paused') return 'text-amber-400'
  return 'text-white/40'
}
// 统一格式化层(fmt.js): 页面不再自写时间/时长/数字口径
function fmtTs(ts) {
  return relTime(ts)
}
// 运行中任务实时已运行时长(5s 轮询刷新; 过程管理可视化, 2026-12-04)
function liveElapsed(ts) {
  if (!ts) return ''
  return dur(Date.now() / 1000 - ts)
}
// 终态判定(过程 stepper 用)
function terminal(s) {
  return ['done', 'failed', 'cancelled'].includes(s)
}
// 推理强度中文标签(M-7, 去 emoji 双主题适配)
function effortLabel(e) {
  return { low: '低', medium: '中', high: '高',
           ultra: '极高', max: '最高' }[e] || e
}

// 产品档位标签(2026-12-13): tiers = [{kind:context|thinking|max, level|on}]
function tierLabel(tg) {
  if (!tg) return ''
  if (tg.kind === 'context') return 'ctx ' + tg.level
  if (tg.kind === 'thinking') return '思考 ' + tg.level
  if (tg.kind === 'max') return tg.on ? 'Max 开' : 'Max 关'
  return ''
}
function tierTitle(tg) {
  if (!tg) return ''
  if (tg.kind === 'context') return '这单用的上下文档位 ' + tg.level + '（更高档更费积分）'
  if (tg.kind === 'thinking') return '这单用的思考强度 ' + tg.level
  if (tg.kind === 'max') return 'Trae Max ' + (tg.on ? '已开' : '已关')
  return ''
}

async function doFollowUp(taskId) {
  const text = (fuText.value[taskId] || '').trim()
  if (!text || fuBusy.value[taskId]) return
  fuBusy.value[taskId] = true
  try {
    const r = await api.followUp(taskId, text)
    if (r && r.ok === false) {
      showError({
        ...serverError('继续失败', r.message || '指令没有发出去', JSON.stringify(r, null, 2)),
        retry: () => doFollowUp(taskId),
      })
      return
    }
    fuText.value[taskId] = ''
    toast(r && r.waiting_turn ? '已排队，本轮结束后发送' : '已发送跟进指令', 'success')
  } catch (e) {
    showError({
      ...explainError(e, '跟进失败'),
      retry: () => doFollowUp(taskId),
    })
  } finally {
    fuBusy.value[taskId] = false
    setTimeout(() => load(true), 1000)
  }
}

// 继续执行(2026-12-14): 未归档任务都能继续; done/failed 是同一任务追加回合。
function showContinue(t) {
  if (!t || !t.task_id) return false
  if ((t.lifecycle || 'open') === 'closed') return false
  return !['paused', 'confirm', 'pending'].includes(t.status)
}
function followPlaceholder(t) {
  if (['queued', 'dispatching', 'running'].includes(t.status))
    return '本轮执行中，提交后将在本轮结束后发送…'
  if (t.status === 'done') return '在这个任务上继续（同一执行体、同一会话）…'
  if (t.status === 'failed') return '补充信息或继续执行…'
  return '回复它的问题，或输入跟进指令…'
}
// 接力: 本轮执行中不能换(等结束再交接); done/failed/awaiting 都可以。
function canHandoff(t) {
  return showContinue(t) && !['queued', 'dispatching', 'running'].includes(t.status)
}
function handoffCandidates(t) {
  const cur = t.active_agent || t.agent
  return agents.value.filter(a => a && a.name && a.enabled !== false && a.name !== cur)
}
async function loadAgents() {
  try {
    const r = await api.agentsOverview()
    agents.value = r.agents || []
  } catch { /* 接力选择器空着, 不影响继续 */ }
}
async function doHandoff(t, agent) {
  const id = t.task_id
  if (!agent || hoBusy.value[id]) return
  const text = (fuText.value[id] || '').trim() || '继续完成剩余部分。'
  const ok = await confirmAction({
    title: '换执行体接力',
    message: `将把任务上下文发送给 ${agentLabel(agent)}，由它接着做。`,
    details: '上下文包含原任务、上一轮回复和当时在等的问题；发送后这些内容会进入该执行体的模型服务。',
    confirmLabel: '确认接力',
  })
  if (!ok) return
  hoBusy.value[id] = true
  try {
    const r = await api.handoffTask(id, agent, text, true)
    if (r && r.ok === false) {
      showError({
        ...serverError('接力失败', r.message || '接力没有生效', JSON.stringify(r, null, 2)),
        retry: () => doHandoff(t, agent),
      })
      return
    }
    fuText.value[id] = ''
    toast('已接力给 ' + agentLabel(agent), 'success')
  } catch (e) {
    showError({ ...explainError(e, '接力失败'), retry: () => doHandoff(t, agent) })
  } finally {
    hoBusy.value[id] = false
    setTimeout(() => load(true), 1200)
  }
}

async function doControl(taskId, op) {
  const label = { stop: '停止', pause: '暂停', resume: '继续' }[op] || '操作'
  try {
    let r
    if (op === 'stop') r = await api.stopTask(taskId)
    else if (op === 'pause') r = await api.pauseTask(taskId)
    else if (op === 'resume') r = await api.resumeTask(taskId)
    if (r && r.ok === false) {
      showError({
        ...serverError(label + '失败', r.message || '操作没有生效', JSON.stringify(r, null, 2)),
        retry: () => doControl(taskId, op),
      })
    } else {
      const msg = (r && r.message) || (op === 'stop' ? '停止指令已发' : op === 'pause' ? '已暂停' : '已继续')
      toast(msg, op === 'stop' && r && !r.stopped ? 'info' : 'success')
    }
  } catch (e) {
    showError({
      ...explainError(e, label + '失败'),
      retry: () => doControl(taskId, op),
    })
  }
  setTimeout(() => load(true), 1500)
}

async function load(silent = false) {
  if (!silent) { loading.value = true; error.value = '' }
  try {
    const r = await api.tasks()
    tasks.value = (r.tasks || []).sort((a, b) => (b.ts || 0) - (a.ts || 0))
    error.value = ''
    if (pendingOpen.value) {
      const t = tasks.value.find(x => x.task_id === pendingOpen.value)
      if (t) {
        if (needsAction(t)) cur.value = 'action'
        else if (['confirm', 'pending'].includes(t.status)) cur.value = 'confirm'
        else if (['running', 'dispatching', 'awaiting_input'].includes(t.status)) cur.value = 'running'
        else if (t.status === 'paused') cur.value = 'paused'
        else cur.value = 'done'
        convOpen.value[t.task_id] = true
        pendingOpen.value = ''
      }
    }
  } catch(e) { if (!silent) error.value = explainError(e, '无法加载任务').message }
  finally { if (!silent) loading.value = false }
}
</script>

<style scoped>
/* ---- 会话卡(参考 Manus/Devin 任务列表, 2026-12-04) ---- */
.task-card {
  padding: 12px 16px;
  cursor: pointer;
  transition: border-color 0.15s ease, background 0.15s ease;
}
.task-card:hover {
  border-color: var(--border-strong);
  background: rgb(var(--ink) / 0.03);
}
.tc-head {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}
/* 需处理提示条: 琥珀色, 卡上第一眼就能看到 */
.tc-need {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 8px;
  padding: 7px 10px;
  border: 1px solid oklch(76% 0.15 75 / 0.4);
  border-left: 3px solid var(--warn);
  border-radius: 8px;
  background: oklch(76% 0.15 75 / 0.10);
  font-size: 11px;
  color: var(--fg-muted);
}
.tc-need-badge {
  flex: none;
  padding: 1px 7px;
  border-radius: 99px;
  background: var(--warn);
  color: var(--bg);
  font-size: 9.5px;
  font-weight: 650;
}
.tc-need-text {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--fg);
}
.tc-need-guide {
  flex: none;
  font-size: 10px;
  color: var(--warn);
}
.tc-opts {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 6px;
}
.tc-opt {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  max-width: 100%;
  padding: 3px 9px;
  border: 1px solid var(--border-faint);
  border-radius: 99px;
  font-size: 11px;
  color: var(--fg-dim);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.tc-opt b {
  font-family: var(--mono);
  font-size: 10.5px;
  color: var(--accent);
}
.st-pill {
  flex: none;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 10.5px;
  padding: 2px 9px;
  border-radius: 99px;
  border: 1px solid var(--border-faint);
  color: var(--fg-dim);
  font-family: var(--mono);
}
.st-dot {
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: var(--fg);
  animation: stpulse 1.2s ease-in-out infinite;
}
@keyframes stpulse {
  0%, 100% { opacity: 1; }
  50% { opacity: 0.3; }
}
.st-running, .st-dispatching {
  color: var(--fg);
  border-color: var(--border-strong);
  background: var(--bg-active);
}
.st-awaiting_input {
  color: var(--warn);
  border-color: var(--border);
  background: var(--warn-soft);
}
.st-done {
  color: var(--ok);
  border-color: var(--border);
  background: var(--ok-soft);
}
.st-failed {
  color: var(--bad);
  border-color: var(--border);
  background: var(--bad-soft);
}
.st-cancelled, .st-paused, .st-pending, .st-confirm {
  color: rgb(var(--ink) / 0.45);
}
.tc-title {
  flex: 1;
  min-width: 0;
  font-size: 13.5px;
  color: var(--fg);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.tc-meta {
  flex: none;
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 11px;
  color: rgb(var(--ink) / 0.35);
}
.tc-elapsed {
  font-family: var(--mono);
  color: var(--fg);
  background: var(--bg-hover);
  border: 1px solid var(--border-strong);
  border-radius: 99px;
  padding: 1px 8px;
  font-size: 10px;
}
.agent-chip2 {
  font-family: var(--mono);
  font-size: 10px;
  padding: 1px 8px;
  border-radius: 99px;
  border: 1px solid var(--border-faint);
  color: var(--fg-dim);
}
.effort-chip {
  font-size: 10px;
  padding: 1px 8px;
  border-radius: 99px;
  border: 1px solid var(--border);
  background: var(--bg-hover);
  color: var(--fg-muted);
}
.tc-sub {
  margin-top: 6px;
  padding-left: 2px;
  font-size: 11.5px;
  line-height: 1.6;
  color: rgb(var(--ink) / 0.4);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.tc-id {
  margin-top: 4px;
  font-family: var(--mono);
  font-size: 9.5px;
  color: rgb(var(--ink) / 0.22);
  cursor: default;
}
.tc-ops {
  position: absolute;
  right: 14px;
  bottom: 12px;
  display: none;
  gap: 6px;
}
.task-card {
  position: relative;
}
.task-card:hover .tc-ops,
.task-card:focus-within .tc-ops {
  display: flex;
}
@media (hover: none) {
  .tc-ops { display: flex; }
}
.tc-btn {
  font-size: 10.5px;
  padding: 3px 10px;
  border-radius: 7px;
  background: rgb(var(--ink) / 0.05);
  border: 1px solid var(--border-faint);
  color: rgb(var(--ink) / 0.6);
}
.tc-btn:hover { color: var(--fg); }
.tc-btn.bad:hover { color: var(--bad); border-color: var(--border); }
.tc-btn.ok:hover { color: var(--ok); border-color: var(--border); }
.tc-act {
  flex: none;
  font-size: 10.5px;
  padding: 3px 10px;
  border-radius: 7px;
}
.tc-act.ok {
  background: var(--ok-soft);
  color: var(--ok);
  border: 1px solid var(--border);
}
.tc-act.bad {
  background: var(--bad-soft);
  color: var(--bad);
  border: 1px solid var(--border);
}
.tc-follow {
  margin-top: 9px;
  display: flex;
  gap: 8px;
}
.tc-handoff {
  margin-top: 7px;
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
}
.tc-handoff-label {
  font-size: 10.5px;
  color: var(--fg-faint);
  margin-right: 2px;
}
.tc-follow-input {
  flex: 1;
  padding: 6px 12px;
  border-radius: 9px;
  border: 1px solid var(--border);
  background: var(--warn-soft);
  color: var(--fg);
  font-size: 12px;
  outline: none;
}
.tc-follow-input:focus {
  border-color: var(--border-strong);
}
.tc-full {
  margin-top: 9px;
  padding: 10px 12px;
  border-radius: 10px;
  background: rgb(var(--shade) / 0.22);
  border: 1px solid var(--border-faint);
  font-size: 12px;
  line-height: 1.7;
  color: rgb(var(--ink) / 0.7);
  max-height: 320px;
  overflow-y: auto;
}

/* ---- 任务过程工作区(Manus/Devin 式 stepper + 对话流) ---- */
.ws-head {
  display: flex;
  align-items: center;
  gap: 10px;
}
.ws-title {
  flex: 1;
  min-width: 0;
  font-size: 13.5px;
  color: var(--fg);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.ws-close {
  cursor: pointer;
  color: rgb(var(--ink) / 0.35);
  padding: 2px 6px;
  border: 0;
  border-radius: 5px;
  background: transparent;
  font-size: 12px;
}
.ws-close:hover { color: var(--fg); }
.ws-steps {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 10px 12px;
  border-radius: 10px;
  background: rgb(var(--shade) / 0.18);
  border: 1px solid var(--border-faint);
  overflow-x: auto;
}
.ws-step {
  display: flex;
  align-items: center;
  gap: 7px;
  flex: none;
}
.ws-node {
  width: 20px;
  height: 20px;
  border-radius: 50%;
  border: 1px solid var(--border);
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 10px;
  color: var(--fg-faint);
  flex: none;
}
.ws-step.done .ws-node {
  background: var(--ok-soft);
  border-color: var(--border);
  color: var(--ok);
}
.ws-step.active .ws-node {
  border-color: var(--border-strong);
  color: var(--fg);
  animation: stpulse 1.2s ease-in-out infinite;
}
.ws-step.bad .ws-node {
  background: var(--bad-soft);
  border-color: var(--border);
  color: var(--bad);
}
.ws-label {
  display: flex;
  flex-direction: column;
  font-size: 11px;
  color: var(--fg-muted);
  line-height: 1.3;
}
.ws-label small {
  font-size: 9.5px;
  color: var(--fg-faint);
  font-family: var(--mono);
}
.ws-line {
  flex: 1;
  min-width: 14px;
  height: 1px;
  background: var(--border-faint);
}
.ws-line.done { background: var(--border); }
/* 过程时间线(2026-12-14): 事件驱动, 逐条显示时间/阶段/说明 */
.ws-timeline {
  padding: 8px 10px;
  border-radius: 10px;
  background: rgb(var(--shade) / 0.14);
  border: 1px solid var(--border-faint);
  max-height: 230px;
  overflow-y: auto;
}
.tl-row {
  display: grid;
  grid-template-columns: 48px 12px minmax(0, 1fr);
  gap: 6px;
  align-items: start;
  padding: 3px 0;
}
.tl-time {
  font-size: 9.5px;
  color: var(--fg-faint);
  padding-top: 1px;
}
.tl-rail {
  position: relative;
  display: flex;
  justify-content: center;
}
.tl-rail::before {
  content: "";
  position: absolute;
  top: 0;
  bottom: -7px;
  width: 1px;
  background: var(--border-faint);
}
.tl-row:last-child .tl-rail::before { display: none; }
.tl-rail i {
  position: relative;
  z-index: 1;
  width: 6px;
  height: 6px;
  margin-top: 4px;
  border-radius: 50%;
  background: var(--fg-faint);
  border: 1px solid var(--bg-card);
}
.tl-status i { background: var(--accent); }
.tl-phase i { background: var(--warn); }
.tl-turn i { background: var(--ok); }
.tl-main {
  display: flex;
  flex-direction: column;
  gap: 1px;
  min-width: 0;
  font-size: 11px;
}
.tl-main b { font-weight: 550; color: var(--fg-muted); }
.tl-main small {
  font-size: 10px;
  color: var(--fg-faint);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.tl-empty {
  padding: 6px 2px;
  font-size: 10.5px;
  color: var(--fg-faint);
}
/* 任务记忆面板 */
.ws-memory {
  padding: 9px 11px;
  border-radius: 10px;
  border: 1px solid var(--border-faint);
  background: rgb(var(--ink) / 0.02);
}
.wm-head {
  display: flex;
  align-items: baseline;
  gap: 7px;
  margin-bottom: 6px;
  font-size: 11px;
  font-weight: 550;
  color: var(--fg-muted);
}
.wm-head span { font-size: 9.5px; color: var(--fg-faint); font-weight: 400; }
.wm-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 6px;
}
.wm-cell {
  display: flex;
  flex-direction: column;
  gap: 1px;
  min-width: 0;
  padding: 5px 7px;
  border-radius: 7px;
  background: rgb(var(--shade) / 0.12);
}
.wm-cell span { font-size: 9.5px; color: var(--fg-faint); }
.wm-cell b {
  font-size: 10.5px;
  font-weight: 500;
  color: var(--fg-dim);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.wm-path {
  margin-top: 6px;
  font-size: 9.5px;
  color: var(--fg-faint);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.wm-extra {
  margin-top: 5px;
  padding-top: 5px;
  border-top: 1px solid var(--border-faint);
  font-size: 10px;
  color: var(--fg-faint);
}
.wm-line {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  line-height: 1.6;
}
.wm-dec { font-weight: 600; }
.dec-auto { color: var(--ok); }
.dec-learned { color: var(--accent); }
.dec-user { color: var(--fg); }
.dec-deferred { color: var(--warn); }
.phase-chip {
  flex: none;
  padding: 1px 7px;
  border-radius: 99px;
  border: 1px solid var(--accent-line);
  background: var(--accent-fill);
  color: var(--accent);
  font-size: 9.5px;
  font-family: var(--mono);
  animation: stpulse 1.6s ease-in-out infinite;
}
.ws-chat {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

/* ---- 对话式派发框(参考 Manus/Devin 任务框, 2026-12-04) ---- */
.composer {
  border-radius: 14px;
  padding: 12px 14px 10px;
}
.composer:focus-within {
  border-color: var(--accent-line);
  box-shadow: 0 0 0 3px var(--accent-fill);
}
.composer-row {
  display: flex;
  gap: 10px;
  align-items: flex-start;
}
.composer-spark {
  flex: none;
  color: var(--accent);
  font-size: 15px;
  margin-top: 4px;
}
.composer-input {
  flex: 1;
  min-height: 44px;
  resize: none;
  border: 0;
  outline: none;
  background: transparent;
  color: var(--fg);
  font-size: 13.5px;
  line-height: 1.6;
  font-family: inherit;
}
.composer-input::placeholder {
  color: var(--fg-faint);
}
.composer-foot {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-top: 6px;
  padding-top: 8px;
  border-top: 1px solid var(--border-faint);
}
.composer-note {
  font-size: 10.5px;
  color: var(--fg-faint);
}
.composer-more {
  font-size: 10.5px;
  color: var(--fg-faint);
  text-decoration: none;
  border-bottom: 1px dashed var(--border);
  margin-left: 4px;
  white-space: nowrap;
}
.composer-more:hover { color: var(--accent); border-color: var(--accent-line); }
.send-btn {
  margin-left: auto;
  padding: 6px 18px;
  border-radius: 10px;
  font-size: 12.5px;
  background: var(--accent);
  color: var(--on-accent);
  border: 1px solid var(--accent-line);
  font-weight: 600;
  transition: background var(--t), border-color var(--t);
}
.send-btn:hover:not(:disabled) {
  background: var(--accent-hover);
}
.send-btn:disabled {
  color: var(--fg-faint);
  background: var(--bg-elev);
  border-color: var(--border);
  font-weight: 400;
}
.composer-msg {
  margin-top: 8px;
  font-size: 11.5px;
}
.composer-msg.ok { color: var(--ok); }
.composer-msg.bad { color: var(--bad); }
.msg-link {
  color: inherit;
  text-decoration: none;
  cursor: pointer;
}
/* 快速开始示例 chips */
.quick-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.quick-label {
  font-size: 11px;
  color: rgb(var(--ink) / 0.35);
}
.quick-chip {
  font-size: 11.5px;
  padding: 4px 12px;
  border-radius: 99px;
  border: 1px dashed rgb(var(--ink) / 0.15);
  color: rgb(var(--ink) / 0.55);
  background: transparent;
  transition: all 0.15s ease;
}
.quick-chip:hover {
  border-color: var(--border-strong);
  color: var(--fg);
  border-style: solid;
}

/* 空态: 给出下一步动作, 不让页面只剩一句灰字 */
.empty-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 8px;
  padding: 48px 24px;
  text-align: center;
}
.empty-mark {
  width: 42px;
  height: 42px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  margin-bottom: 4px;
  border-radius: 12px;
  color: var(--accent);
  background: var(--accent-fill);
  border: 1px solid var(--accent-line);
  font-size: 17px;
}
.empty-state b {
  font-size: 14px;
  font-weight: 600;
  color: var(--fg);
}
.empty-state p {
  max-width: 430px;
  margin: 0;
  font-size: 12px;
  line-height: 1.7;
  color: var(--fg-dim);
}
.empty-actions {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 8px;
  margin-top: 10px;
}
.empty-primary,
.empty-ghost {
  padding: 6px 14px;
  border-radius: 8px;
  font-size: 12px;
  cursor: pointer;
}
.empty-primary {
  color: var(--on-accent);
  background: var(--accent);
  border: 1px solid var(--accent-line);
  font-weight: 600;
}
.empty-ghost {
  color: var(--fg-muted);
  background: transparent;
  border: 1px solid var(--border);
}
.empty-ghost:hover {
  color: var(--fg);
  border-color: var(--border-strong);
}
</style>
