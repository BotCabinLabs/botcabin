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

      <!-- 状态收成一行, 不抢主操作; 就绪执行体做成可点选胶囊，点一下直接指定它干活 -->
      <div class="statusline">
        <span class="dot" :class="online ? 'g' : 'r'"></span>
        <template v-if="readyAgents.length">
          <span class="st-nowrap">待命</span>
          <button v-for="a in readyAgents.slice(0, 4)" :key="a.name" type="button"
                  class="fleet-chip"
                  :title="'点一下直接指定由 ' + agentLabel(a.name) + ' 执行本单'"
                  @click="pickReadyAgent(a.name)">
            <i class="fc-dot" aria-hidden="true"></i>{{ agentLabel(a.name) }}
          </button>
          <span v-if="readyAgents.length > 4" class="st-nowrap">+{{ readyAgents.length - 4 }}</span>
        </template>
        <span v-else class="st-nowrap">{{ agents.length || '—' }} 个执行体 · {{ usableCount }} 可用</span>
        <span v-if="agents.length && dispatchableCount === 0" class="warn st-nowrap">还没有可用执行体</span>
        <span class="sep">·</span>
        <span class="st-nowrap">今日签到 {{ checkinOk }}/{{ checkinTotal }}</span>
        <template v-if="attention.length">
          <span class="sep">·</span>
          <span class="warn st-nowrap">{{ attention.length }} 项需留意</span>
        </template>
        <router-link to="/usage" class="status-link st-nowrap">统计与导出 →</router-link>
      </div>

      <!-- beta.4 M7: 三数字最小统计（成功率 / 平均耗时 / 失败 Top1）；异常才带动作 -->
      <div v-if="stats && (stats.finished || stats.total)" class="statsline" aria-live="polite">
        <template v-if="stats.finished">
          <span>近 24 小时成功率 <b>{{ stats.success_rate }}%</b></span>
          <span class="sep">·</span>
          <span>平均耗时 <b>{{ stats.avg_wait_s }}s</b></span>
          <template v-if="stats.failure_top">
            <span class="sep">·</span>
            <button type="button" class="stats-fail" @click="goFailures">
              主要失败：{{ stats.failure_top.label }} ×{{ stats.failure_top.count }}
            </button>
          </template>
        </template>
        <span v-else class="stats-muted">近 24 小时暂无已完成任务</span>
      </div>

      <!-- 需处理/离开异常合并为唯一提醒卡；详情与导出统一在「会话与用量」页 -->
      <section v-if="needs.length || away" class="need-home" role="button" tabindex="0"
               @click="needs.length ? goNeeds() : openAway()"
               @keydown.enter="needs.length ? goNeeds() : openAway()">
        <span class="nh-icon" aria-hidden="true">!</span>
        <span class="nh-main">
          <template v-if="needs.length">
            <b>{{ needs.length }} 个任务需要你处理</b>
            <small>{{ needSummary }}
              <template v-if="away && away.other"> · 另有 {{ away.other }} 个离开期间异常</template>
            </small>
          </template>
          <template v-else>
            <b>离开期间有 {{ away.other }} 个任务需要查看</b>
            <small>正常完成的任务不再打扰；点击查看异常/待处理</small>
          </template>
        </span>
        <span class="nh-go">{{ needs.length ? '去处理 →' : '查看 →' }}</span>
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
    </div>

      <!-- 单一任务流：进行中置顶 + 最近任务合并 -->
      <section v-if="recentAll.length" class="recent" aria-label="最近任务">
        <div class="recent-head">
          <span>最近任务</span>
          <router-link to="/tasks">全部 →</router-link>
        </div>
        <template v-if="active.length">
          <div class="recent-subhead" aria-label="运行中的任务">进行中</div>
          <button v-for="t in active" :key="'a-' + t.task_id" type="button"
                  class="recent-row runtime-row" @click="openTask(t)">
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
            <span class="r-agent">{{ agentLabel(t.active_agent || t.agent) }}</span>
            <span class="r-time" :title="'开始于 ' + fmtClock(t.created_ts || t.ts)">
              {{ elapsed(t) }}
            </span>
          </button>
        </template>
        <button v-for="t in recentRest" :key="t.task_id" type="button"
                class="recent-row done-row" @click="openTask(t)">
          <span class="r-dot" :class="dotCls(t.status)"></span>
          <span class="r-main">
            <span class="r-title">{{ shortTitle(t) }}</span>
            <span v-if="t.reply" class="r-reply">{{ shortReply(t) }}</span>
            <span v-else-if="t.error_hint" class="r-reply is-err">{{ cleanErrHint(t.error_hint) }}</span>
          </span>
          <span class="r-st" :class="'st-' + dotCls(t.status)">{{ statusText(t.status) }}</span>
          <span class="r-agent">{{ agentLabel(t.active_agent || t.agent) }}</span>
          <span class="r-time">{{ relTime(t.ts || t.updated_ts) }}</span>
          <span class="r-go" aria-hidden="true">→</span>
        </button>
      </section>

    <WidgetDock :agents="agents" :attention="attention" :usage="usage"
                :decisions="decisions" />
  </div>
</template>

<script setup>
import { ref, computed, onMounted, onBeforeUnmount, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { api } from '../api.js'
import DispatchComposer from '../components/DispatchComposer.vue'
import WidgetDock from '../components/WidgetDock.vue'
import { agentLabel } from '../utils/agents.js'
import { agentPhase } from '../utils/agentStatus.js'
import { relTime, dur, fmtClock } from '../utils/fmt.js'
import { phaseLabel as taskPhaseLabel, statusLabel } from '../utils/taskStatus.js'
import { maskPaths } from '../utils/text.js'
import { overview, requestOverviewRefresh } from '../utils/overviewStore.js'
import { track, errorCode } from '../analytics.js'

const route = useRoute()
const router = useRouter()
const markSrc = '/console/mark-128.png'
const composer = ref(null)
// beta.4 M5: 首页不再自己轮询，全部读取 App 的唯一 overview 数据源（去重）。
const agents = computed(() => overview.agents)
const tasks = computed(() => overview.tasks)
const needs = computed(() => overview.needs)
const attention = computed(() => overview.attention)
const usage = computed(() => overview.usage)
const stats = computed(() => overview.stats || {})
const decisions = computed(() => overview.decisions)
const online = computed(() => overview.online)
const onboarding = computed(() => overview.onboarding)
const nowTs = ref(Date.now() / 1000)
const away = ref(null)
const showChecklist = computed(() =>
  !!(onboarding.value && onboarding.value.show_checklist
     && !['done', 'skipped'].includes(onboarding.value.state?.status)))
async function goWelcome() { router.push('/welcome') }
async function dismissChecklist() {
  try {
    await api.onboardingUpdate({ action: 'dismiss_checklist' })
  } catch { /* 本地先隐藏, 失败下次再提示 */ }
  if (overview.onboarding) {
    overview.onboarding = { ...overview.onboarding, show_checklist: false }
  }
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
  // beta.4 M5: 正常完成不通知；只提示失败/取消/待处理
  const other = visible.filter(t =>
    (['failed', 'cancelled'].includes(t.status) || t.needs_action)
    && Number(t.ts || 0) > last)
  if (other.length) {
    away.value = {
      done: 0,
      other: other.length,
      ids: other.map(t => t.task_id),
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
const readyAgents = computed(() =>
  agents.value.filter(a => a && agentPhase(a) === 'ready'))
const dispatchableCount = computed(() => agents.value.filter(
  a => a && a.enabled !== false
    && !['missing', 'disabled'].includes(agentPhase(a))).length)
const checkinTotal = computed(() =>
  agents.value.filter(a => a.checkin).length || 4)
const checkinOk = computed(() =>
  agents.value.filter(a => a.checkin && a.checkin.ok).length)
// 首页只保留一条任务流：进行中置顶 + 最近任务（含完成/失败/停止），不再拆成三块重复展示。
const active = computed(() =>
  tasks.value
    .filter(t => ['queued', 'dispatching', 'running'].includes(t.status))
    .sort((a, b) => (b.created_ts || b.ts || 0) - (a.created_ts || a.ts || 0))
    .slice(0, 3))
const recentRest = computed(() => {
  const activeIds = new Set(active.value.map(t => t.task_id))
  return tasks.value
    .filter(t => !activeIds.has(t.task_id) && (t.lifecycle || 'open') !== 'closed')
    .sort((a, b) => (b.ts || b.updated_ts || 0) - (a.ts || a.updated_ts || 0))
    .slice(0, 5)
})
const recentAll = computed(() => [...active.value, ...recentRest.value])
const needSummary = computed(() => {
  const first = needs.value[0]
  if (!first) return ''
  const title = first.title && first.title !== first.task_id ? first.title + '：' : ''
  return title + cleanErrHint(first.reason || '需要你确认或补充信息')
})
function pickReadyAgent(name) {
  if (composer.value && composer.value.selectAgent) {
    composer.value.selectAgent(name)
  }
}
function statusText(s) {
  return statusLabel(s)
}
function cleanErrHint(raw) {
  let s = maskPaths(String(raw || '')).replace(/\s+/g, ' ').trim()
  // 去掉底层 Python dict 片段（如 {'path': '...'}）让首页保持人话可读
  s = s.replace(/\{['"][a-zA-Z0-9_]+['"]\s*:\s*[^}]{1,120}\}/g, '（本机路径）')
  return s.slice(0, 80)
}
function goNeeds() {
  const first = needs.value[0]
  if (first && first.error_code) {
    track('error_action_click', {
      error_code: errorCode(first.error_code),
      action: 'view_needs',
      result: 'ok',
    })
  }
  if (first && first.task_id) router.push(`/tasks/${first.task_id}`)
  else router.push({ path: '/tasks', query: { tab: 'action' } })
}
function goFailures() {
  const top = stats.value && stats.value.failure_top
  track('error_action_click', {
    error_code: errorCode(top && top.code),
    action: 'view_failures',
    result: 'ok',
  })
  router.push({ path: '/tasks', query: { tab: 'done' } })
}

function phaseLabel(t) {
  return taskPhaseLabel(t, '处理中')
}
function lastEvent(t) {
  // summary 列表清空 events，但保留轻量 last_event（beta.4 M4 review）
  const ev = t.last_event || (t.events || []).slice(-1)[0]
  if (!ev) return ''
  const label = ev.label || ''
  return label.length > 38 ? label.slice(0, 38) + '…' : label
}
function elapsed(t) {
  const start = Number(t.created_ts || t.ts || 0)
  if (!start) return '—'
  return dur(Math.max(0, nowTs.value - start))
}
function fillExample(e) {
  track('task_action', { action: 'example_fill', result: 'ok' })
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
  requestOverviewRefresh()
  setTimeout(requestOverviewRefresh, 1200)
  setTimeout(requestOverviewRefresh, 4000)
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

watch([() => overview.tasksReady, () => overview.tasks], ([ready, list]) => {
  if (ready && Array.isArray(list) && list.length) checkAway(list)
}, { immediate: true })

let tickTimer = null
onMounted(() => {
  const draft = typeof route.query.draft === 'string' ? route.query.draft : ''
  if (draft) {
    setTimeout(() => {
      if (composer.value) composer.value.fill(draft)
      router.replace({ path: '/home' })
    }, 160)
  }
  tickTimer = setInterval(() => { nowTs.value = Date.now() / 1000 }, 1000)
  window.addEventListener('bc-focus-composer', focusComposer)
  window.addEventListener('beforeunload', markSeen)
  setTimeout(focusComposer, 80)
})
onBeforeUnmount(() => {
  if (tickTimer) clearInterval(tickTimer)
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
  gap: 4px 6px;
  margin-top: 12px;
  justify-content: center;
}
.suggest-label { font-size: 10.5px; letter-spacing: .06em; color: var(--fg-faint); margin-right: 2px; }
.suggest button {
  padding: 4px 9px;
  border: 1px solid transparent;
  border-radius: 99px;
  background: transparent;
  color: var(--fg-dim);
  font: inherit;
  font-size: 11.5px;
  cursor: pointer;
  transition: color var(--t), border-color var(--t), background var(--t);
}
.suggest button:hover {
  color: var(--accent);
  border-color: var(--accent-line);
  background: var(--accent-fill);
}
.statusline {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  align-items: center;
  gap: 6px 8px;
  margin-top: 14px;
  font-size: 11px;
  color: var(--fg-faint);
}
.st-nowrap { white-space: nowrap; }
.fleet-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 2px 9px;
  border-radius: 99px;
  border: 1px solid var(--border);
  background: var(--bg-card);
  color: var(--fg-muted);
  font-size: 11px;
  line-height: 1.5;
  white-space: nowrap;
  cursor: pointer;
  transition: border-color .16s ease, color .16s ease, background .16s ease, transform .12s ease;
}
.fleet-chip:hover {
  border-color: var(--accent-line);
  background: var(--accent-soft);
  color: var(--fg);
  transform: translateY(-1px);
}
.fleet-chip:active { transform: translateY(0); }
.fc-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--ok);
  flex: none;
}
.statusline .dot { width: 6px; height: 6px; border-radius: 50%; flex: none; }
.statusline .dot.g { background: var(--ok); }
.statusline .dot.r { background: var(--bad); }
.statusline .sep { opacity: .5; }
.statusline .warn { color: var(--warn); }
.status-link { color: var(--fg-faint); text-decoration: none; margin-left: 6px; }
.status-link:hover { color: var(--accent); }
.statsline {
  display: flex;
  justify-content: center;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 8px;
  font-size: 10.5px;
  color: var(--fg-faint);
}
.statsline b { color: var(--fg-dim); font-weight: 600; }
.statsline .sep { opacity: .5; }
.statsline .stats-muted { opacity: .75; }
.stats-fail {
  border: 0;
  padding: 0;
  background: transparent;
  color: var(--warn);
  font: inherit;
  cursor: pointer;
  text-decoration: underline;
  text-underline-offset: 2px;
}
.stats-fail:hover { color: var(--fg); }
.insights {
  max-width: 680px;
  margin: 8px auto 0;
  font-size: 11px;
  color: var(--fg-faint);
  text-align: left;
}
.insights summary {
  cursor: pointer;
  list-style: none;
  text-align: center;
  color: var(--fg-faint);
  font-size: 10.5px;
  user-select: none;
}
.insights summary::-webkit-details-marker { display: none; }
.insights summary::before { content: '▸ '; }
.insights[open] summary::before { content: '▾ '; }
.insights summary:hover { color: var(--fg-dim); }
.ins-body {
  margin-top: 8px;
  padding: 10px 12px;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--bg-elev);
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.ins-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 8px;
}
.ins-grid > div { display: flex; flex-direction: column; gap: 1px; }
.ins-grid span { font-size: 10px; color: var(--fg-faint); }
.ins-grid b { font-size: 12.5px; color: var(--fg-dim); font-weight: 600; }
.ins-row { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 6px; }
.ins-k { font-size: 10px; color: var(--fg-faint); margin-right: 2px; }
.ins-tag {
  font-family: var(--mono);
  font-size: 10px;
  padding: 1px 5px;
  border-radius: 5px;
  background: var(--bg-card);
  color: var(--fg-dim);
}
.ins-export {
  align-self: flex-start;
  margin-top: 2px;
  color: var(--accent);
  text-decoration: none;
  font-size: 10.5px;
}
.ins-export:hover { text-decoration: underline; }
.ins-err { margin-top: 8px; color: var(--warn); text-align: center; }
.ins-retry {
  margin-left: 6px;
  border: 0;
  background: transparent;
  color: var(--accent);
  font: inherit;
  cursor: pointer;
  text-decoration: underline;
}
.ins-muted { margin-top: 8px; text-align: center; color: var(--fg-faint); }
/* 需处理: 首页第一屏的琥珀色提醒, 直接点进任务 */
.need-home {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  margin-top: 16px;
  padding: 10px 12px;
  border: 1px solid var(--warn-line);
  border-left: 3px solid var(--warn);
  border-radius: 10px;
  background: var(--warn-soft);
  cursor: pointer;
  transition: background var(--t), border-color var(--t);
}
.need-home:hover {
  background: var(--warn-soft);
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
.r-agent { font-family: var(--mono); font-size: 10.5px; color: var(--fg-faint); flex: none; }
.r-time { font-size: 10.5px; color: var(--fg-faint); flex: none; min-width: 44px; text-align: right; }
.r-st {
  flex: none;
  padding: 1px 6px;
  border-radius: 5px;
  font-size: 10px;
  border: 1px solid var(--border-faint);
  color: var(--fg-dim);
  background: var(--bg-elev);
}
.r-st.st-g { color: var(--ok); border-color: var(--ok-line); background: var(--ok-soft); }
.r-st.st-r { color: var(--bad); border-color: var(--bad-line); background: var(--bad-soft); }
.r-st.st-y { color: var(--warn); border-color: var(--warn-line); background: var(--warn-soft); }
.r-go {
  flex: none;
  font-size: 11px;
  color: var(--fg-faint);
  opacity: 0;
  transform: translateX(-3px);
  transition: opacity .15s ease, transform .15s ease, color .15s ease;
}
.recent-row:hover .r-go {
  opacity: 1;
  transform: translateX(0);
  color: var(--accent);
}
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
.done-row .r-reply.is-err { color: var(--bad); opacity: .82; }
@media (max-width: 640px) {
  .r-st { display: none; }
  .r-go { display: none; }
}
</style>
