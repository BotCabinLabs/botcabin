<template>
  <div class="page home">
    <div class="dispatch-hero">
      <div class="brand-mark" aria-hidden="true">
        <img :src="markSrc" alt="" />
      </div>
      <h1>今天要做什么？</h1>
      <p class="sub">一句话交给最合适的执行体；要指定执行体、模型、档位或技能，也都在这里。</p>

      <!-- 唯一派发输入框: 首页不再跳到第二个相同界面 -->
      <DispatchComposer ref="composer" @dispatched="onDispatched" />

      <!-- 一眼看见能干什么: 一行建议, 点一下填进输入框 -->
      <div class="suggest">
        <span class="suggest-label">试试</span>
        <button v-for="e in examples" :key="e.label" type="button"
                :title="e.desc" @click="fillExample(e)">
          {{ e.label }}
        </button>
      </div>

      <!-- 状态收成一行, 不抢主操作 -->
      <div class="statusline">
        <span class="dot" :class="online ? 'g' : 'r'"></span>
        <span>{{ agents.length || '—' }} 个执行体 · {{ usableCount }} 可用</span>
        <span class="sep">·</span>
        <span>今日签到 {{ checkinOk }}/{{ checkinTotal }}</span>
        <template v-if="attention.length">
          <span class="sep">·</span>
          <span class="warn">{{ attention.length }} 项需处理</span>
        </template>
        <router-link to="/agents" class="status-link">查看 →</router-link>
      </div>

      <!-- 需处理(2026-12-14): 自动决策不了/客户端权限拦截时, 首页第一屏就提醒 -->
      <section v-if="needs.length" class="need-home" role="button" tabindex="0"
               @click="goNeeds" @keydown.enter="goNeeds">
        <span class="nh-icon" aria-hidden="true">!</span>
        <span class="nh-main">
          <b>{{ needs.length }} 个任务需要你处理</b>
          <small>{{ needSummary }}</small>
        </span>
        <span class="nh-go">去处理 →</span>
      </section>

      <!-- 离开期间摘要(2026-12-15): 重新打开控制台时告诉你完成了多少任务 -->
      <section v-if="away" class="need-home away-home" role="button" tabindex="0"
               @click="openAway" @keydown.enter="openAway">
        <span class="nh-icon" aria-hidden="true">✓</span>
        <span class="nh-main">
          <b>你不在时完成了 {{ away.done }} 个任务<span v-if="away.other">，另有 {{ away.other }} 个需查看</span></b>
          <small>点击查看最近结果</small>
        </span>
        <span class="nh-go">查看 →</span>
      </section>

      <!-- 首次准备清单(beta.2): 不打扰的轻提示, 完成后/忽略后消失 -->
      <section v-if="showChecklist" class="setup-home" aria-label="首次准备清单">
        <span class="sh-badge" aria-hidden="true">准备</span>
        <span class="sh-main">
          <b>还差几步就能发第一个任务</b>
          <span class="sh-items">
            <span :class="{ ok: onboarding.steps?.env_ok }">
              {{ onboarding.steps?.env_ok ? '✓' : '○' }} 环境检查</span>
            <span :class="{ ok: onboarding.steps?.agent_ok }">
              {{ onboarding.steps?.agent_ok ? '✓' : '○' }} 至少一个 AI 应用可用</span>
            <span :class="{ ok: onboarding.steps?.has_task }">
              {{ onboarding.steps?.has_task ? '✓' : '○' }} 发出第一个任务</span>
          </span>
        </span>
        <span class="sh-ops">
          <button type="button" class="sh-btn primary" @click="goWelcome">继续准备</button>
          <button type="button" class="sh-btn" @click="dismissChecklist">不再提示</button>
        </span>
      </section>

      <!-- 运行态(2026-12-14): 派发后不只给一个 toast, 直接看到走到哪一步 -->
      <section v-if="active.length" class="runtime" aria-label="运行中的任务">
        <div class="runtime-head">
          <span>运行中 <b>{{ active.length }}</b></span>
          <router-link :to="{ path: '/tasks', query: { tab: 'running' } }">全部 →</router-link>
        </div>
        <button v-for="t in active" :key="t.task_id" type="button"
                class="runtime-row" @click="openRuntime(t)">
          <span class="rt-dot" :class="dotCls(t.status)"></span>
          <span class="rt-main">
            <span class="rt-title">{{ shortTitle(t) }}</span>
            <span class="rt-sub">
              <b>{{ phaseLabel(t) }}</b>
              <template v-if="lastEvent(t) && lastEvent(t) !== phaseLabel(t)">
                <span class="sep">·</span>{{ lastEvent(t) }}
              </template>
            </span>
          </span>
          <span class="rt-agent">{{ agentLabel(t.agent) }}</span>
          <span class="rt-time" :title="'开始于 ' + fmtClock(t.created_ts || t.ts)">
            {{ elapsed(t) }}
          </span>
        </button>
      </section>
    </div>

    <section v-if="recentTasks.length" class="recent">
      <div class="recent-head">
        <span>最近任务</span>
        <router-link to="/tasks">全部 →</router-link>
      </div>
      <button v-for="t in recentTasks" :key="t.task_id" type="button"
              class="recent-row" @click="openTask(t)">
        <span class="r-dot" :class="dotCls(t.status)"></span>
        <span class="r-title">{{ shortTitle(t) }}</span>
        <span class="r-agent">{{ agentLabel(t.active_agent || t.agent) }}</span>
        <span class="r-time">{{ relTime(t.ts || t.updated_ts) }}</span>
      </button>
    </section>

    <!-- 最近结果(2026-12-14): 完成/失败/停止都在这里, 点击直达任务详情 -->
    <section v-if="recentDone.length" class="recent done-list">
      <div class="recent-head">
        <span>最近结果</span>
        <router-link :to="{ path: '/tasks', query: { tab: 'done' } }">全部 →</router-link>
      </div>
      <button v-for="t in recentDone" :key="t.task_id" type="button"
              class="recent-row done-row" @click="openTask(t)">
        <span class="r-dot" :class="dotCls(t.status)"></span>
        <span class="r-main">
          <span class="r-title">{{ shortTitle(t) }}</span>
          <span v-if="t.reply" class="r-reply">{{ shortReply(t) }}</span>
        </span>
        <span class="r-agent">{{ agentLabel(t.active_agent || t.agent) }}</span>
        <span class="r-time">{{ relTime(t.ts || t.updated_ts) }}</span>
      </button>
    </section>

    <WidgetDock :agents="agents" :attention="attention" :usage="usage"
                :decisions="decisions" />
  </div>
</template>

<script setup>
import { ref, computed, onMounted, onBeforeUnmount } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { api } from '../api.js'
import DispatchComposer from '../components/DispatchComposer.vue'
import WidgetDock from '../components/WidgetDock.vue'
import { agentLabel } from '../utils/agents.js'
import { agentPhase } from '../utils/agentStatus.js'
import { relTime, dur, fmtClock } from '../utils/fmt.js'
import { phaseLabel as taskPhaseLabel } from '../utils/taskStatus.js'
import { maskPaths } from '../utils/text.js'

const route = useRoute()
const router = useRouter()
const markSrc = '/console/mark-128.png'
const composer = ref(null)
const agents = ref([])
const tasks = ref([])
const needs = ref([])
const attention = ref([])
const usage = ref({})
const decisions = ref({})
const online = ref(false)
const nowTs = ref(Date.now() / 1000)
const away = ref(null)
const onboarding = ref(null)
const showChecklist = computed(() =>
  !!(onboarding.value && onboarding.value.show_checklist))
async function goWelcome() { router.push('/welcome') }
async function dismissChecklist() {
  try {
    await api.onboardingUpdate({ action: 'dismiss_checklist' })
  } catch { /* 本地先隐藏, 失败下次再提示 */ }
  if (onboarding.value) onboarding.value = { ...onboarding.value, show_checklist: false }
}
let awayChecked = false
const AWAY_KEY = 'bc.lastSeenTs'
function markSeen() {
  try { localStorage.setItem(AWAY_KEY, String(Date.now() / 1000)) } catch (e) {}
}
function checkAway(list) {
  if (awayChecked || !Array.isArray(list)) return
  awayChecked = true
  let last = 0
  try { last = Number(localStorage.getItem(AWAY_KEY) || 0) } catch (e) {}
  if (!last) { markSeen(); return }
  const visible = list.filter(t => (t.lifecycle || 'open') !== 'closed')
  const done = visible.filter(t => t.status === 'done' && Number(t.ts || 0) > last)
  const other = visible.filter(t => ['failed', 'cancelled'].includes(t.status)
    && Number(t.ts || 0) > last)
  if (done.length || other.length) {
    away.value = {
      done: done.length,
      other: other.length,
      ids: done.concat(other).map(t => t.task_id),
    }
  }
  markSeen()
}
function openAway() {
  const ids = (away.value && away.value.ids) || []
  away.value = null
  if (ids[0]) router.push(`/tasks/${ids[0]}`)
  else router.push({ path: '/tasks', query: { tab: 'done' } })
}

const examples = [
  { label: '写文件', desc: '生成笔记、清单、报告，完成后报出路径',
    text: '在 wb_tasks 目录创建 notes.md，写 3 条今日工作笔记，完成后报出文件路径和行数。' },
  { label: '快速问答', desc: '算术、事实类问题，通常几秒返回',
    text: '用执行体回答：128 乘以 4 等于几？只回答数字' },
  { label: '目录整理', desc: '列目录、分类梳理、重命名建议',
    text: '列出 wb_tasks/landing 目录下的文件，按修改时间排序，只报文件名。' },
  { label: '长任务', desc: '分步执行，过程在任务中心实时可见',
    text: '写入数字 1 到 20 每行一个，每写 5 个停 3 秒，写完报总行数。' }
]

const usableCount = computed(() =>
  agents.value.filter(a => agentPhase(a) === 'ready').length)
const checkinTotal = computed(() =>
  agents.value.filter(a => a.checkin).length || 4)
const checkinOk = computed(() =>
  agents.value.filter(a => a.checkin && a.checkin.ok).length)
// 首页列表改成真实任务(2026-12-14): 原先「最近任务」取的是执行体会话, 完成
// 的任务不保证出现, 点击也不带任务 id。现在按 updated_ts 取最近任务,
// done/failed 单独一块「最近完成」, 两处都能点进对应任务。
const recentTasks = computed(() =>
  tasks.value
    .filter(t => (t.lifecycle || 'open') !== 'closed')
    .sort((a, b) => (b.ts || b.updated_ts || 0) - (a.ts || a.updated_ts || 0))
    .slice(0, 6))
const recentDone = computed(() =>
  tasks.value
    .filter(t => (t.lifecycle || 'open') !== 'closed'
      && ['done', 'failed', 'cancelled'].includes(t.status))
    .sort((a, b) => (b.ts || b.updated_ts || 0) - (a.ts || a.updated_ts || 0))
    .slice(0, 5))
const needSummary = computed(() => {
  const first = needs.value[0]
  if (!first) return ''
  return (first.title || first.task_id || '') + ' — '
    + (first.reason || '需要你确认或补充信息')
})
function goNeeds() {
  const first = needs.value[0]
  if (first && first.task_id) router.push(`/tasks/${first.task_id}`)
  else router.push({ path: '/tasks', query: { tab: 'action' } })
}
const active = computed(() =>
  tasks.value
    .filter(t => ['queued', 'dispatching', 'running'].includes(t.status))
    .sort((a, b) => (b.created_ts || b.ts || 0) - (a.created_ts || a.ts || 0))
    .slice(0, 3))

function phaseLabel(t) {
  return taskPhaseLabel(t, '处理中')
}
function lastEvent(t) {
  const ev = (t.events || []).slice(-1)[0]
  if (!ev) return ''
  const label = ev.label || ''
  return label.length > 38 ? label.slice(0, 38) + '…' : label
}
function elapsed(t) {
  const start = Number(t.created_ts || t.ts || 0)
  if (!start) return '—'
  return dur(Math.max(0, nowTs.value - start))
}
function openRuntime(t) {
  router.push(`/tasks/${t.task_id}`)
}

function fillExample(e) {
  if (composer.value) composer.value.fill(e.text)
}

function focusComposer() {
  if (composer.value) composer.value.focus()
}

function onDispatched(taskId) {
  // 2026-12-17: 首页/新建任务提交成功后直接进入该任务的聚焦线程，
  // 不再停留首页只靠 toast 提示去任务中心手动找。
  if (taskId) {
    router.push(`/tasks/${taskId}`)
    return
  }
  loadTasks()
  setTimeout(loadTasks, 1200)
  setTimeout(loadRecent, 4000)
}

function openTask(t) {
  router.push(`/tasks/${t.task_id}`)
}

function dotCls(s) {
  if (s === 'done') return 'g'
  if (s === 'failed' || s === 'cancelled') return 'r'
  return 'y'
}

function shortTitle(s) {
  const t = (s.prompt || s.title || s.speak || s.task_id || '')
  return maskPaths(String(t)).replace(/\s+/g, ' ').trim().slice(0, 60) || s.task_id
}

function shortReply(s) {
  return maskPaths(String(s.reply || '')).replace(/\s+/g, ' ').trim().slice(0, 70)
}

async function loadTasks() {
  const [tk, na] = await Promise.allSettled([api.tasks(), api.attention()])
  if (tk.status === 'fulfilled') tasks.value = tk.value.tasks || []
  if (na.status === 'fulfilled') needs.value = na.value.tasks || []
}

async function loadRecent() {
  const [a, w, u, tk, na, dc, ob] = await Promise.allSettled([
    api.agentsOverview(), api.watchdog(), api.usage(1), api.tasks(),
    api.attention(), api.decisions(20, 7), api.onboardingSummary()
  ])
  if (a.status === 'fulfilled') {
    agents.value = a.value.agents || []
    online.value = true
  }
  if (w.status === 'fulfilled') {
    attention.value = (w.value.attention || [])
  }
  if (u.status === 'fulfilled') usage.value = u.value || {}
  if (tk.status === 'fulfilled') {
    tasks.value = tk.value.tasks || []
    checkAway(tasks.value)
  }
  if (na.status === 'fulfilled') needs.value = na.value.tasks || []
  if (dc.status === 'fulfilled') {
    const by = (dc.value.stats || {}).by_decision || {}
    decisions.value = {
      auto: by.auto || 0, learned: by.learned || 0,
      user: by.user || 0, deferred: by.deferred || 0,
      prefs: (dc.value.prefs || []).length
    }
  }
  if (ob.status === 'fulfilled') onboarding.value = ob.value || null
}

let tickTimer = null
let taskTimer = null
let slowTimer = null
onMounted(() => {
  loadRecent()
  const draft = typeof route.query.draft === 'string' ? route.query.draft : ''
  if (draft) {
    setTimeout(() => {
      if (composer.value) composer.value.fill(draft)
      router.replace({ path: '/home' })
    }, 160)
  }
  tickTimer = setInterval(() => { nowTs.value = Date.now() / 1000 }, 1000)
  taskTimer = setInterval(() => {
    if (!document.hidden) loadTasks()
  }, 4000)
  slowTimer = setInterval(() => {
    if (!document.hidden) loadRecent()
  }, 45000)
  window.addEventListener('bc-focus-composer', focusComposer)
  window.addEventListener('beforeunload', markSeen)
  setTimeout(focusComposer, 80)
})
onBeforeUnmount(() => {
  if (tickTimer) clearInterval(tickTimer)
  if (taskTimer) clearInterval(taskTimer)
  if (slowTimer) clearInterval(slowTimer)
  markSeen()
  window.removeEventListener('bc-focus-composer', focusComposer)
  window.removeEventListener('beforeunload', markSeen)
})
</script>

<style scoped>
.home {
  min-height: calc(100vh - 64px);
  padding: 8vh 24px 40px;
  display: flex;
  flex-direction: column;
  align-items: center;
}
.dispatch-hero {
  width: 100%;
  max-width: 760px;
}
.brand-mark { display: flex; justify-content: center; margin-bottom: 16px; }
.brand-mark img {
  width: 52px;
  height: 52px;
  border-radius: 14px;
  box-shadow: 0 0 0 6px var(--accent-fill);
}
h1 {
  margin: 0;
  text-align: center;
  font-size: 30px;
  letter-spacing: -0.03em;
  color: var(--fg);
}
.sub {
  margin: 8px 0 26px;
  text-align: center;
  font-size: 13px;
  color: var(--fg-dim);
}
.suggest {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 14px;
  justify-content: center;
}
.suggest-label { font-size: 10.5px; letter-spacing: .08em; color: var(--fg-faint); }
.suggest button {
  padding: 5px 11px;
  border: 1px solid var(--border-faint);
  border-radius: 99px;
  background: transparent;
  color: var(--fg-dim);
  font: inherit;
  font-size: 11.5px;
  cursor: pointer;
}
.suggest button:hover {
  color: var(--accent);
  border-color: var(--accent-line);
  background: var(--accent-fill);
}
.statusline {
  display: flex;
  justify-content: center;
  align-items: center;
  gap: 6px;
  margin-top: 18px;
  font-size: 11px;
  color: var(--fg-faint);
}
.statusline .dot { width: 6px; height: 6px; border-radius: 50%; }
.statusline .dot.g { background: var(--ok); }
.statusline .dot.r { background: var(--bad); }
.statusline .sep { opacity: .5; }
.statusline .warn { color: var(--warn); }
.status-link { color: var(--fg-dim); text-decoration: none; margin-left: 4px; }
.status-link:hover { color: var(--accent); }
/* 需处理: 首页第一屏的琥珀色提醒, 直接点进任务 */
.need-home {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  margin-top: 16px;
  padding: 10px 12px;
  border: 1px solid oklch(76% 0.15 75 / 0.45);
  border-left: 3px solid var(--warn);
  border-radius: 10px;
  background: oklch(76% 0.15 75 / 0.10);
  cursor: pointer;
  transition: background var(--t), border-color var(--t);
}
.need-home:hover {
  background: oklch(76% 0.15 75 / 0.16);
  border-color: var(--warn);
}
.nh-icon {
  flex: none;
  width: 20px;
  height: 20px;
  display: grid;
  place-items: center;
  border-radius: 50%;
  background: var(--warn);
  color: var(--bg);
  font-size: 12px;
  font-weight: 800;
}
.nh-main { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 1px; }
.nh-main b { font-size: 12px; color: var(--fg); font-weight: 600; }
.nh-main small {
  font-size: 10.5px;
  color: var(--fg-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.nh-go { flex: none; font-size: 11px; color: var(--warn); }
.setup-home {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  margin-top: 16px;
  padding: 10px 12px;
  border: 1px solid var(--accent-line);
  border-left: 3px solid var(--accent);
  border-radius: 10px;
  background: var(--accent-fill);
}
.sh-badge {
  flex: none;
  padding: 2px 6px;
  border-radius: 5px;
  background: var(--accent-soft);
  color: var(--accent);
  font-size: 10px;
  font-weight: 600;
}
.sh-main { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 3px; }
.sh-main b { font-size: 12px; color: var(--fg); font-weight: 600; }
.sh-items {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 10px;
  font-size: 10.5px;
  color: var(--fg-muted);
}
.sh-items .ok { color: var(--ok); }
.sh-ops { flex: none; display: flex; align-items: center; gap: 6px; }
.sh-btn {
  padding: 4px 9px;
  border-radius: 7px;
  border: 1px solid var(--border);
  background: transparent;
  color: var(--fg-dim);
  font-size: 11px;
  cursor: pointer;
}
.sh-btn:hover { color: var(--fg); border-color: var(--border-strong); }
.sh-btn.primary {
  border-color: var(--accent-line);
  background: var(--accent-soft);
  color: var(--accent);
}
@media (max-width: 720px) {
  .setup-home { flex-wrap: wrap; }
  .sh-ops { width: 100%; justify-content: flex-end; }
}
.runtime {
  width: 100%;
  margin-top: 18px;
  padding: 10px 12px;
  border: 1px solid var(--border);
  border-radius: 12px;
  background: var(--bg-card);
  box-shadow: var(--shadow-panel);
}
.runtime-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 4px;
  font-size: 10.5px;
  letter-spacing: .06em;
  color: var(--fg-dim);
}
.runtime-head b { color: var(--accent); font-weight: 600; }
.runtime-head a { color: var(--fg-faint); text-decoration: none; }
.runtime-head a:hover { color: var(--accent); }
.runtime-row {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  padding: 8px 6px;
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: var(--fg-muted);
  font: inherit;
  text-align: left;
  cursor: pointer;
}
.runtime-row:hover { background: var(--bg-hover); }
.runtime-row + .runtime-row { border-top: 1px solid var(--border-faint); }
.rt-dot { width: 6px; height: 6px; border-radius: 50%; flex: none; }
.rt-dot.g { background: var(--ok); }
.rt-dot.y { background: var(--warn); animation: rtPulse 1.4s ease-in-out infinite; }
.rt-dot.r { background: var(--bad); }
.rt-main { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 2px; }
.rt-title {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 12.5px;
  color: var(--fg);
}
.rt-sub {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 10.5px;
  color: var(--fg-faint);
}
.rt-sub b { color: var(--accent); font-weight: 550; }
.rt-sub .sep { opacity: .5; margin: 0 2px; }
.rt-agent { font-family: var(--mono); font-size: 10px; color: var(--fg-faint); flex: none; }
.rt-time {
  flex: none;
  min-width: 46px;
  text-align: right;
  font-family: var(--mono);
  font-size: 10.5px;
  color: var(--fg-dim);
  font-variant-numeric: tabular-nums;
}
@keyframes rtPulse {
  0%, 100% { opacity: .45; }
  50% { opacity: 1; }
}
.recent {
  width: 100%;
  max-width: 760px;
  margin-top: 34px;
  padding-top: 14px;
  border-top: 1px solid var(--border-faint);
}
.recent-head {
  display: flex;
  justify-content: space-between;
  margin-bottom: 4px;
  font-size: 10.5px;
  letter-spacing: .08em;
  color: var(--fg-dim);
}
.recent-head a { color: var(--fg-faint); text-decoration: none; }
.recent-row {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  padding: 9px 10px;
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: var(--fg-muted);
  font: inherit;
  font-size: 12.5px;
  text-align: left;
  cursor: pointer;
}
.recent-row:hover { background: var(--bg-hover); }
.r-dot { width: 6px; height: 6px; border-radius: 50%; flex: none; }
.r-dot.g { background: var(--ok); }
.r-dot.y { background: var(--warn); }
.r-dot.r { background: var(--bad); }
.r-title {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.r-agent { font-family: var(--mono); font-size: 10.5px; color: var(--fg-faint); }
.r-time { font-size: 10.5px; color: var(--fg-faint); }
.r-main { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 1px; }
.r-main .r-title { flex: none; }
.done-list { margin-top: 20px; }
.done-row .r-reply {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 11px;
  color: var(--fg-faint);
}
</style>
