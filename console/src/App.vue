<template>
  <div class="app" :class="{ client: isClient, 'is-welcome': isWelcome }">
    <aside class="side">
      <!-- 品牌区:标记 + 字标 + 新建图标 -->
      <div class="side-head">
        <router-link to="/home" class="brand">
          <span class="mark">
            <img :src="markSrc" alt="" width="28" height="28" />
          </span>
          <span class="brand-text">
            <span class="brand-name">{{ brand.name }}</span>
          </span>
        </router-link>
        <button type="button" class="side-new" @click="focusComposer"
                title="新建任务 (N)" aria-label="新建任务">
          <AppIcon name="plus" :size="15" />
        </button>
      </div>

      <!-- 分组导航: 桌面为纯文字列表，窄屏自动退化为图标栏 -->
      <nav class="nav">
        <button type="button" class="nav-item side-search-item"
                title="搜索页面、任务、执行体与模板 (Ctrl+K)"
                aria-label="打开全局搜索" @click="openPalette">
          <span class="ni-ic"><AppIcon name="search" :size="15" /></span>
          <span class="ni-tx">搜索</span>
          <span class="ni-tag side-search-kbd">Ctrl K</span>
        </button>
        <div v-for="g in groups" :key="g.label" class="nav-group">
          <div class="side-label">{{ g.label }}</div>
          <router-link
            v-for="it in g.items"
            :key="it.to"
            :to="it.to"
            class="nav-item"
            :class="{ 'is-on': active === it.to || (it.to === '/tasks' && active.startsWith('/tasks')) }"
          >
            <span class="ni-ic"><AppIcon :name="it.icon" :size="15" /></span>
            <span class="ni-tx">{{ it.text }}</span>
            <span v-if="it.to === '/tasks' && needCount" class="ni-tag ni-need">{{ needCount }}</span>
            <span v-else-if="it.tag" class="ni-tag">{{ it.tag }}</span>
          </router-link>
        </div>
      </nav>

      <!-- 底:单一状态行 + 图标工具 -->
      <div class="side-foot">
        <button v-if="activeTasks" class="top-stop side-stop" type="button"
                title="立即停止所有正在执行的任务并清空排队跟进"
                :disabled="stopAllBusy" @click="stopAllTasks">
          <AppIcon name="stop" :size="11" /> {{ stopAllBusy ? '停止中…' : `停止全部 ${activeTasks}` }}
        </button>
        <div class="foot-row">
          <i class="dot" :class="brand.loaded ? 'g' : 'r'"></i>
          <span class="foot-status">{{ brand.loaded ? '本机在线' : '离线' }}</span>
          <span v-if="brand.version" class="foot-version">v{{ brand.version }}</span>
        </div>
        <!-- 工具行：帮助/更新/主题/语言/反馈，统一收到侧栏底部，不再占主导航 -->
        <div class="side-tools">
          <router-link to="/help" class="icon-btn" title="帮助与快捷键" aria-label="帮助与反馈">
            <AppIcon name="book" :size="14" />
          </router-link>
          <button v-if="isClient" class="icon-btn" type="button" @click="checkUpdate"
                  :class="{ 'has-update': !!updateAvailable }"
                  :title="updateAvailable ? ('发现新版本 v' + updateAvailable.latest + '，点击查看') : '检查客户端更新'"
                  aria-label="检查更新">
            <AppIcon name="refresh" :size="14" />
          </button>
          <button class="icon-btn" type="button" @click="toggleTheme"
                  :title="isDark ? '切换到白亮主题' : '切换到深色主题'"
                  :aria-label="isDark ? '切换到白亮主题' : '切换到深色主题'">
            <AppIcon :name="isDark ? 'moon' : 'sun'" :size="14" />
          </button>
          <button class="icon-btn" type="button" @click="toggleLocale"
                  :title="locale === 'en-US' ? 'Switch to Chinese' : '切换到英文界面'"
                  :aria-label="locale === 'en-US' ? 'Switch to Chinese' : '切换到英文界面'">
            <AppIcon name="globe" :size="14" />
          </button>
          <button class="icon-btn" type="button" @click="openFeedback"
                  title="反馈问题或提建议（不自动上传）" aria-label="反馈">
            <AppIcon name="info" :size="14" />
          </button>
        </div>
      </div>
    </aside>

    <div class="work">

      <!-- 全局活动任务条(2026-12-17 v1): 离开聚焦线程后仍能看到当前任务进度, 点击一次回到线程 -->
      <button v-if="showActiveBar" type="button" class="active-bar"
              :title="'打开任务：' + taskTitle(barTask)"
              @click="openTaskById(barTask.task_id)">
        <span class="ab-dot" :class="barTask.status === 'paused' ? 'paused' : ''"></span>
        <span class="ab-main">
          <b>{{ taskTitle(barTask) }}</b>
          <small>{{ agentLabel(barTask.active_agent || barTask.agent) }} · {{ barTaskPhase(barTask) }}<template v-if="activeTaskList.length > 1"> · 共 {{ activeTaskList.length }} 单进行中</template></small>
        </span>
        <span class="ab-time mono">{{ barTaskElapsed(barTask) }}</span>
        <span class="ab-go">查看 →</span>
      </button>

      <main class="main">
        <div class="main-inner">
          <!-- 路由切换不做 out-in 过渡: 启动时首页→新手引导/隐藏窗口时 rAF
               可能暂停, 过渡会把旧页面卡在 opacity:0 并挡住新页面。直接渲染。 -->
          <router-view v-slot="{ Component }">
            <component :is="Component" />
          </router-view>
        </div>
      </main>
    </div>

    <FeedbackHost />
    <FeedbackModal :open="feedbackOpen" @close="feedbackOpen = false" />
    <WhatsNewModal :open="whatsNewOpen" :version="whatsNewData.version"
                   :items="whatsNewData.items" @close="closeWhatsNew" />
    <ForceUpdateModal v-if="forceUpdate" :open="!!forceUpdate" :info="forceUpdate" />
    <PrivacyConsentModal :open="consentOpen" @done="onConsentDone" />
    <CommandPalette :open="paletteOpen" @close="paletteOpen = false"
                    @action="onPaletteAction" />
  </div>
</template>

<script setup>
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import AppIcon from './components/AppIcon.vue'
import FeedbackHost from './components/FeedbackHost.vue'
import FeedbackModal from './components/FeedbackModal.vue'
import WhatsNewModal from './components/WhatsNewModal.vue'
import ForceUpdateModal from './components/ForceUpdateModal.vue'
import PrivacyConsentModal from './components/PrivacyConsentModal.vue'
import CommandPalette from './components/CommandPalette.vue'
import { brand, loadBrand } from './brand.js'
import { locale, toggleLocale, refreshDocumentTitle } from './i18n.js'
import { toast, showError } from './feedback.js'
import { explainError } from './utils/errors.js'
import { api } from './api.js'
import { trackPage, track } from './analytics.js'
import { agentLabel } from './utils/agents.js'
import { dur } from './utils/fmt.js'
import { phaseLabel, sortTasksCreated } from './utils/taskStatus.js'
import { maskPaths } from './utils/text.js'
import { overview } from './utils/overviewStore.js'

const route = useRoute()
const router = useRouter()
// 客户端模式(2026-12-13): 壳用 ?client=1 打开, 收紧密度、放大品牌标
const isClient = new URLSearchParams(location.search).has('client')
const markSrc = '/console/mark-128.png'
const active = computed(() => route.path)
const isWelcome = computed(() => route.path === '/welcome')
// 需要用户处理(2026-12-14): 全局轮询, 侧栏角标 + 顶栏显眼入口 + 新事项 toast
const needCount = ref(0)
const needItems = ref([])
const needDigest = ref({ needs_you: 0, working: 0, done: 0, headline: '' })
const activeTasks = ref(0)
const activeTaskList = ref([])
const stopAllBusy = ref(false)
const feedbackOpen = ref(false)
const whatsNewOpen = ref(false)
const whatsNewData = ref({ version: '', items: [] })
const consentOpen = ref(false)
const paletteOpen = ref(false)
// 更新: 后台定时检查清单; force=true 的清单会弹出不可跳过的强制更新层
const updateAvailable = ref(null)
const forceUpdate = ref(null)
function openFeedback() { feedbackOpen.value = true }
async function stopAllTasks() {
  if (stopAllBusy.value) return
  stopAllBusy.value = true
  try {
    const r = await api.stopAllTasks()
    if (r && r.ok === false) throw new Error(r.message || '停止没有生效')
    toast(r.message || '已停止全部任务', 'success')
    loadTaskStates()
    loadNeeds()
  } catch (e) {
    showError({ ...explainError(e, '停止全部任务失败'), retry: stopAllTasks })
  } finally {
    stopAllBusy.value = false
  }
}
async function closeWhatsNew() {
  whatsNewOpen.value = false
  try { await api.whatsNewSeen() } catch { /* 记录失败下次再提示 */ }
}
// 新手引导第一屏自带「匿名统计」勾选：引导期间不弹独立同意弹窗（避免叠在引导上）；
// 离开引导后若仍未记录选择，再在这里兜底询问。
let onboardingPromise = null
async function checkPrivacyConsent() {
  try { if (onboardingPromise) await onboardingPromise } catch { /* ignore */ }
  if (route.path === '/welcome' || overview.onboarding?.auto_start) return
  try {
    const r = await api.privacyConsent()
    if (route.path === '/welcome') return   // 请求期间用户进了引导: 由第一屏勾选框接手
    if (r && r.ok !== false && r.required) consentOpen.value = true
  } catch { /* 同意状态读取失败不阻塞使用；设置页仍可切换 */ }
}
watch(() => route.path, (p, prev) => {
  // 进入引导: 第一屏自带勾选, 已打开的独立弹窗收起, 不叠在引导上
  if (p === '/welcome') consentOpen.value = false
  if (prev === '/welcome' && p !== '/welcome') checkPrivacyConsent()
})
function onConsentDone() {
  consentOpen.value = false
}
async function checkOnboarding() {
  try {
    const r = await api.onboardingSummary()
    if (r && r.ok !== false) overview.onboarding = r
    if (r && r.auto_start && route.path !== '/welcome') {
      router.replace('/welcome')
      return
    }
  } catch { /* 首次引导失败不阻塞首页 */ }
  if (route.path === '/welcome') return
  try {
    const w = await api.whatsNew()
    if (w && w.show) {
      whatsNewData.value = { version: w.version || '', items: w.items || [] }
      whatsNewOpen.value = true
    }
  } catch { /* 更新要点读取失败不阻塞使用 */ }
}

// 时钟:统一在工具条里走秒,页面内不再重复
const now = ref(new Date())
let timer = null
let updateTimer = null
let updateBootTimer = null
let needTimer = null
let needSeenInit = false
let taskTimer = null
let taskSeenInit = false
let slowTimer = null
let coreTimer = null
let coreStopped = false
let slowBusy = false
let needsBusy = false
let tasksBusy = false
const NEED_SEEN_KEY = 'bc.seenNeeds.v1'
const TASK_SEEN_KEY = 'bc.seenTasks.v1'
onMounted(() => {
  timer = setInterval(() => (now.value = new Date()), 1000)
  // 品牌/版本单一来源(scripts/brand.py → /api/brand); 加载成功即代表本机服务在线
  loadBrand()
  onboardingPromise = checkOnboarding()
  checkPrivacyConsent()
  loadNeeds()
  loadTaskStates()
  // 慢数据稍后拉取：首屏只等核心状态（tasks/attention），避免首屏请求堆积
  setTimeout(loadOverviewSlow, 1200)
  window.addEventListener('bc-open-feedback', openFeedback)
  window.addEventListener('bc-overview-refresh', refreshOverview)
  // beta.4 M4/M5: 壳层作为唯一轮询源。空闲 10s/轮（2 请求 = 12/min），
  // 有活跃任务时 4s/轮；慢数据 60s/轮（4 请求 ≈ 4/min）→ 空闲合计 ~16/min。
  const coreLoop = () => {
    if (coreStopped) return
    if (!document.hidden) { loadNeeds(); loadTaskStates() }
    coreTimer = setTimeout(coreLoop, activeTasks.value > 0 ? 4000 : 10000)
  }
  coreTimer = setTimeout(coreLoop, 10000)
  slowTimer = setInterval(() => {
    if (!document.hidden) loadOverviewSlow()
  }, 60000)
  window.addEventListener('keydown', onShortcut)
  // 客户端更新: 启动后稍后检查一次, 之后每 30 分钟后台检查;
  // 清单 "force": true 时强制更新弹窗不可关闭, 普通更新只亮顶栏入口。
  if (isClient) {
    updateBootTimer = setTimeout(checkBackgroundUpdate, 3500)
    updateTimer = setInterval(checkBackgroundUpdate, 30 * 60 * 1000)
  }
})
onUnmounted(() => {
  coreStopped = true
  if (timer) clearInterval(timer)
  if (updateTimer) clearInterval(updateTimer)
  if (updateBootTimer) clearTimeout(updateBootTimer)
  if (needTimer) clearInterval(needTimer)
  if (taskTimer) clearInterval(taskTimer)
  if (slowTimer) clearInterval(slowTimer)
  if (coreTimer) clearTimeout(coreTimer)
  window.removeEventListener('keydown', onShortcut)
  window.removeEventListener('bc-open-feedback', openFeedback)
  window.removeEventListener('bc-overview-refresh', refreshOverview)
})

function refreshOverview() {
  loadNeeds()
  loadTaskStates()
  loadOverviewSlow()
}

// 慢数据（执行体/巡检/用量/决策）由壳层统一拉一次，Home 等页面只读 overview。
async function loadOverviewSlow() {
  if (slowBusy) return
  slowBusy = true
  try {
    const [a, w, u, dc, st] = await Promise.allSettled([
      api.agentsOverview(), api.watchdog(), api.usage(1), api.decisions(20, 7),
      api.statsBrief(1)
    ])
    const val = (res) => (res.status === 'fulfilled' && res.value
      && res.value.ok !== false ? res.value : null)
    const av = val(a), wv = val(w), uv = val(u), dcv = val(dc), stv = val(st)
    if (av) {
      overview.agents = av.agents || []
      overview.online = true
    }
    if (wv) overview.attention = (wv.attention || [])
    if (uv) overview.usage = uv || {}
    if (stv) overview.stats = stv || {}
    if (dcv) {
      const by = (dcv.stats || {}).by_decision || {}
      overview.decisions = {
        auto: by.auto || 0, learned: by.learned || 0,
        user: by.user || 0, deferred: by.deferred || 0,
        prefs: (dcv.prefs || []).length
      }
    }
  } finally { slowBusy = false }
}

async function fetchUpdateCheck() {
  const r = await fetch('/api/update/check')
  if (!r.ok) throw new Error('HTTP ' + r.status)
  return r.json()
}

function applyUpdateInfo(j) {
  if (!j || j.ok === false) return
  if (j.has_update && j.force) {
    forceUpdate.value = j
    updateAvailable.value = null
  } else if (j.has_update) {
    updateAvailable.value = j
  } else {
    updateAvailable.value = null
  }
}

async function checkBackgroundUpdate() {
  if (!isClient) return
  try { applyUpdateInfo(await fetchUpdateCheck()) } catch { /* 后台检查失败不打扰 */ }
}

// 客户端模式的更新入口: 这里只做快速检查; 普通更新跳设置页走
// 「下载 → 校验 → 安装并重启」, 强制更新直接打开不可跳过的更新层。
async function checkUpdate() {
  try {
    const j = await fetchUpdateCheck()
    applyUpdateInfo(j)
    track('update_check', { phase: 'check', result: j && j.ok === false ? 'failed' : 'ok' })
    if (j.has_update && j.force) return
    if (j.has_update) {
      toast(j.message || '发现新版本，正在打开更新面板', 'info', 4000)
      router.push('/settings')
    } else {
      toast(j.message || '已是最新版本')
    }
  } catch {
    track('update_check', { phase: 'check', result: 'failed' })
    toast('更新检查没有完成，请稍后在「设置 → 软件更新」里重试', 'info', 4000)
  }
}

function readSeenNeeds() {
  try { return JSON.parse(localStorage.getItem(NEED_SEEN_KEY) || '[]') } catch { return [] }
}
function writeSeenNeeds(ids) {
  try { localStorage.setItem(NEED_SEEN_KEY, JSON.stringify(ids.slice(0, 200))) } catch { /* 隐私模式 */ }
}

// 需要用户处理: 5s 轮询 /api/attention; 新事项 toast, 侧栏角标 + 顶栏入口常显
async function loadNeeds() {
  if (needsBusy) return
  needsBusy = true
  try {
    const r = await api.attention()
    if (r && r.ok === false) throw new Error(r.message || '加载待处理事项失败')
    needItems.value = r.tasks || []
    const dg = r.digest || {}
    needDigest.value = {
      needs_you: Number.isFinite(dg.needs_you) ? dg.needs_you : (r.tasks || []).length,
      working: Number.isFinite(dg.working) ? dg.working : 0,
      done: Number.isFinite(dg.done) ? dg.done : 0,
      headline: dg.headline || '',
      top: Array.isArray(dg.top) ? dg.top : []
    }
    needCount.value = needDigest.value.needs_you
    overview.needs = r.tasks || []
    overview.digest = needDigest.value
    const seen = readSeenNeeds()
    const fresh = (r.tasks || []).filter(t => t.task_id && !seen.includes(t.task_id))
    if (needSeenInit && fresh.length) {
      const first = fresh[0]
      toast(`有 ${fresh.length} 个任务需要你处理：${first.title || first.task_id}`,
            'info', 8000)
    }
    const ids = [...new Set([...(r.tasks || []).map(t => t.task_id), ...seen])]
    writeSeenNeeds(ids)
    needSeenInit = true
  } catch { /* 保留上一次计数 */ }
  finally { needsBusy = false }
}

function goNeeds() {
  router.push('/needs')
  // 旧任务中心 tab 直达仍可用：{ path: '/tasks', query: { tab: 'action' } }
}

function readTaskSeen() {
  try { return JSON.parse(localStorage.getItem(TASK_SEEN_KEY) || '{}') } catch { return {} }
}
function writeTaskSeen(map) {
  try { localStorage.setItem(TASK_SEEN_KEY, JSON.stringify(map)) } catch { /* 隐私模式 */ }
}
function taskTitle(t) {
  const s = maskPaths(String(t.prompt || t.task_id || '')).replace(/\s+/g, ' ').trim()
  return s.slice(0, 48) || t.task_id
}
function openTaskById(id) {
  if (id) router.push(`/tasks/${id}`)
  else router.push('/tasks')
}
const isTaskFocus = computed(() => /^\/tasks\/[^/]+/.test(route.path))
const barTask = computed(() => activeTaskList.value[0] || null)
const showActiveBar = computed(() => !!(barTask.value && !isTaskFocus.value && !isWelcome.value))
function barTaskPhase(t) {
  return phaseLabel(t, '处理中')
}
function barTaskElapsed(t) {
  const start = Number(t.created_ts || t.ts || 0)
  if (!start) return ''
  return dur(Math.max(0, now.value.getTime() / 1000 - start))
}

// 任务完成/失败提醒(2026-12-14): 首页派发后不管在哪个页面都能收到; 首次加载
// 只记基线不弹, 避免刷新页面把历史完成全弹一遍。需处理仍走 loadNeeds。
async function loadTaskStates() {
  if (tasksBusy) return
  tasksBusy = true
  try {
    const r = await api.tasks({ summary: 1 })
    if (r && r.ok === false) throw new Error(r.message || '加载任务失败')
    const list = r.tasks || []
    overview.tasks = list
    overview.tasksReady = true
    activeTasks.value = list.filter(t => t && ['queued', 'dispatching', 'running']
      .includes(t.status)).length
    activeTaskList.value = sortTasksCreated(
      list.filter(t => t && ['queued', 'dispatching', 'running', 'awaiting_input', 'paused']
        .includes(t.status)))
    const seen = readTaskSeen()
    const next = { ...seen }
    const fresh = []
    for (const t of list) {
      if (!t || !t.task_id) continue
      const prev = seen[t.task_id]
      if (prev && prev !== t.status && ['done', 'failed'].includes(t.status)
          && ['queued', 'dispatching', 'running', 'awaiting_input'].includes(prev)) {
        fresh.push(t)
      }
      next[t.task_id] = t.status
    }
    const keys = Object.keys(next)
    if (keys.length > 300) {
      const keep = {}
      for (const k of keys.slice(-300)) keep[k] = next[k]
      writeTaskSeen(keep)
    } else {
      writeTaskSeen(next)
    }
    if (taskSeenInit) {
      // beta.4 M5: 成功默认静默；只提醒失败任务（需处理/复核/阻塞走 loadNeeds）。
      for (const t of fresh.filter(x => x.status === 'failed').slice(0, 3)) {
        toast(`${agentLabel(t.active_agent || t.agent)} 任务失败：${taskTitle(t)}`,
              'error', 12000,
              { label: '查看处理', onClick: () => openTaskById(t.task_id) })
      }
    }
    taskSeenInit = true
  } catch { /* 保留上一次状态 */ }
  finally { tasksBusy = false }
}

// 新建 = 回首页并聚焦唯一主输入框(2026-12-14)
function focusComposer() {
  const fire = () => window.dispatchEvent(new CustomEvent('bc-focus-composer'))
  if (route.path === '/home') {
    fire()
  } else {
    router.push('/home')
    setTimeout(fire, 120)
  }
}

// N = 新建任务; ? = 打开帮助页的输入语法与快捷键; 输入框/弹窗内不抢占按键
function focusHelpKeys() {
  if (route.path === '/help') {
    window.dispatchEvent(new CustomEvent('bc-focus-keys'))
  } else {
    router.push({ path: '/help', query: { section: 'keys' } })
  }
}
function onShortcut(e) {
  if (route.path === '/welcome') return
  if (e.isComposing) return
  const key = String(e.key || '')
  const mod = e.ctrlKey || e.metaKey
  // Ctrl/Cmd+K = 全局搜索与命令（从输入框内也可打开；弹窗打开时不叠加）
  if (mod && !e.altKey && !e.shiftKey && (key.toLowerCase() === 'k' || e.code === 'KeyK')) {
    const blockers = '.pc-backdrop, .fu-mask, .plan-mask, .pipe-mask, .tpl-mask, .fb-dialog, .fm-dialog, .wn-dialog'
    if (document.querySelector(blockers)) return
    e.preventDefault()
    paletteOpen.value = !paletteOpen.value
    return
  }
  if (paletteOpen.value) return
  if (e.defaultPrevented || mod || e.altKey) return
  if (key !== '?' && key.toLowerCase() !== 'n') return
  const el = e.target
  const tag = el && el.tagName
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || (el && el.isContentEditable)) return
  if (document.querySelector('.fb-dialog') || document.querySelector('.fm-dialog')
      || document.querySelector('.wn-dialog')) return
  e.preventDefault()
  if (key === '?') {
    focusHelpKeys()
    return
  }
  focusComposer()
}

function openPalette() {
  if (route.path === '/welcome') return
  paletteOpen.value = true
}
function onPaletteAction(id) {
  if (id === 'new-task') focusComposer()
  else if (id === 'toggle-theme') toggleTheme()
  else if (id === 'toggle-language') toggleLocale()
  else if (id === 'feedback') openFeedback()
}

// 路由切换回到顶部,避免沿用上一页的滚动位置
watch(() => route.fullPath, async () => {
  paletteOpen.value = false
  trackPage(route.fullPath)
  await nextTick()
  const main = document.querySelector('.main')
  if (main) main.scrollTop = 0
  refreshDocumentTitle(document.title)
}, { immediate: true })
watch(locale, async () => {
  await nextTick()
  refreshDocumentTitle(document.title)
})

// 主题: localStorage 持久化, 默认跟随系统; html[data-theme] 驱动令牌翻转
const isDark = ref(document.documentElement.dataset.theme !== 'light')
function toggleTheme() {
  isDark.value = !isDark.value
  document.documentElement.dataset.theme = isDark.value ? 'dark' : 'light'
  try { localStorage.setItem('xzb-theme', isDark.value ? 'dark' : 'light') } catch {}
}

// 分组导航(2026-12-17 信息架构整理, 参考 Magpie 的「使用/模型/观测/扩展」分层):
// 一条主线: 使用(发任务/任务/决策) → 执行体(发现/配置/能力/用量) → 系统。
// 插件不再单列导航: 已支持 Agent 统一在执行体页管理; 高级模板导入收进执行体页入口。
const groups = [
  {
    label: '使用',
    items: [
      { to: '/home', icon: 'home', text: '首页' },
      // 需要你 = 任务中心内的「需要你」标签（/needs 重定向到 /tasks?tab=action）
      { to: '/tasks', icon: 'tasks', text: '任务中心' },
      // 模板库 = 自动化页内视图（/templates 重定向到 /automations?view=templates）
      { to: '/automations', icon: 'clock', text: '自动化' },
      // 决策记忆 = 记忆页内视图（/decisions 重定向到 /memory?view=decisions）
      { to: '/memory', icon: 'spark', text: '记忆' }
    ]
  },
  {
    label: '执行体',
    items: [
      { to: '/agents', icon: 'bot', text: '执行体' },
      { to: '/usage', icon: 'chart', text: '用量' }
    ]
  },
  {
    label: '系统',
    items: [
      // 诊断 = 设置页内视图（/diag 重定向到 /settings?view=diag）；帮助在侧栏底部工具行
      { to: '/settings', icon: 'sliders', text: '设置' }
    ]
  }
]
</script>

<style scoped>
.app {
  display: grid;
  grid-template-columns: var(--side-w) minmax(0, 1fr);
  height: 100vh;
  background: var(--bg);
  isolation: isolate;
}

/* 首次引导:全屏浮窗模式,隐藏控制台侧栏/顶栏,由 Welcome 自己占满舞台 */
.app.is-welcome {
  grid-template-columns: minmax(0, 1fr);
  overflow: hidden;
}
.app.is-welcome .side {
  display: none;
}
.app.is-welcome .work {
  grid-column: 1 / -1;
  height: 100vh;
}
.app.is-welcome .main {
  overflow: hidden;
}
.app.is-welcome .main-inner {
  max-width: none;
  height: 100%;
  padding: 0;
}

/* ---------------- 侧栏 ---------------- */
.side {
  position: relative;
  z-index: 2;
  display: flex;
  flex-direction: column;
  min-height: 0;
  background: var(--bg-elev);
  border-right: 1px solid var(--border-faint);
}

.side-head {
  display: flex;
  align-items: center;
  gap: 4px;
  height: 48px;
  flex: none;
  padding: 0 8px 0 10px;
  border-bottom: 1px solid var(--border-faint);
}
.brand {
  display: flex;
  align-items: center;
  gap: 8px;
  flex: 1;
  min-width: 0;
  height: 36px;
  padding: 0 4px;
  border-radius: 8px;
  transition: background var(--t);
}
.brand:hover { background: var(--bg-hover); }
.mark {
  width: 28px;
  height: 28px;
  flex: none;
  display: grid;
  place-items: center;
}
.mark img {
  width: 28px;
  height: 28px;
  border-radius: 8px;
  display: block;
}
.brand-text {
  display: flex;
  align-items: baseline;
  gap: 6px;
  min-width: 0;
}
.brand-name {
  font-size: 13px;
  font-weight: 600;
  letter-spacing: -0.01em;
  color: var(--fg);
  white-space: nowrap;
}
.side-new {
  flex: none;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  padding: 0;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--fg-faint);
  cursor: pointer;
  transition: background var(--t), color var(--t);
}
.side-new:hover { background: var(--bg-hover); color: var(--fg); }

/* 导航 */
.nav {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  overflow-x: hidden;
  padding: 2px 8px 12px;
}
.nav-group + .nav-group { margin-top: 8px; }
.side-label {
  padding: 10px 8px 4px;
  font-size: 10.5px;
  letter-spacing: 0.02em;
  color: var(--fg-faint);
}
.nav-item {
  position: relative;
  display: flex;
  align-items: center;
  gap: 8px;
  height: 32px;
  padding: 0 10px;
  border-radius: 8px;
  color: var(--fg-muted);
  font-size: 13px;
  letter-spacing: -0.005em;
  transition: background var(--t), color var(--t);
}
.nav-item + .nav-item { margin-top: 1px; }
.nav-item:hover { background: var(--bg-hover); color: var(--fg); }
.ni-ic { display: none; }
.ni-tx {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.ni-tag {
  margin-left: auto;
  font-size: 10px;
  color: var(--fg-faint);
}
.nav-item.is-on {
  background: var(--bg-card);
  color: var(--fg);
  font-weight: 500;
  box-shadow: inset 0 0 0 1px var(--border-faint);
}
.side-search-item {
  width: 100%;
  margin: 2px 0 4px;
  border: 0;
  background: transparent;
  font-family: inherit;
  text-align: left;
  cursor: pointer;
}
.side-search-kbd {
  padding: 0 4px;
  border: 1px solid var(--border-faint);
  border-radius: 4px;
  font-family: var(--mono);
  font-size: 9px;
  line-height: 1.5;
}

/* 底部状态: 一行 + 图标按钮 */
.side-foot {
  flex: none;
  padding: 8px 10px 10px;
  border-top: 1px solid var(--border-faint);
}
.foot-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px 7px;
  font-size: 11px;
  color: var(--fg-dim);
}
.foot-status {
  flex: 1 1 auto;
  min-width: 44px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.foot-version {
  font-family: var(--mono);
  font-size: 9px;
  color: var(--fg-faint);
  white-space: nowrap;
}
.foot-actions { display: flex; align-items: center; gap: 2px; flex: none; margin-left: auto; }
.side-tools { display: flex; align-items: center; justify-content: space-between; gap: 2px; margin-top: 4px; padding-top: 6px; border-top: 1px dashed var(--border-faint); }
.side-tools .icon-btn { text-decoration: none; }
.icon-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 26px;
  height: 26px;
  padding: 0;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--fg-faint);
  cursor: pointer;
  transition: background var(--t), color var(--t);
}
.icon-btn:hover { background: var(--bg-hover); color: var(--fg); }
.icon-btn.has-update { color: var(--accent); }

/* ---------------- 右侧工作区 ---------------- */
.work {
  position: relative;
  z-index: 1;
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
}

/* 全局活动任务条: 轻量一条, 不抢主内容; 点击回任务聚焦线程 */
.active-bar {
  flex: none;
  display: flex;
  align-items: center;
  gap: 9px;
  width: 100%;
  padding: 8px 24px;
  border: 0;
  border-bottom: 1px solid var(--border);
  background: var(--bg-elev);
  color: var(--fg);
  text-align: left;
  cursor: pointer;
  transition: background var(--t), border-color var(--t);
}
.active-bar:hover { background: var(--bg-hover); }
.ab-dot {
  width: 7px; height: 7px; border-radius: 50%; flex: none;
  background: var(--accent); animation: abpulse 1.2s ease-in-out infinite;
}
.ab-dot.paused { background: var(--warn); animation: none; }
@keyframes abpulse { 50% { opacity: .35; } }
.ab-main { flex: 1; min-width: 0; display: flex; align-items: baseline; gap: 8px; overflow: hidden; }
.ab-main b { font-size: 12px; font-weight: 600; color: var(--fg); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.ab-main small { font-size: 10.5px; color: var(--fg-dim); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.ab-time { flex: none; font-size: 10.5px; color: var(--fg-muted); }
.ab-go { flex: none; font-size: 11px; color: var(--accent); font-weight: 600; white-space: nowrap; }

.main {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  overflow-x: hidden;
}
.main-inner {
  max-width: 1440px;
  margin: 0 auto;
  padding: 24px 24px 48px;
}

/* ---------------- 窄屏 ---------------- */
@media (max-width: 1000px) {
  .app {
    grid-template-columns: 56px minmax(0, 1fr);
  }
  .side-head {
    justify-content: center;
    padding: 0;
  }
  .brand {
    flex: none;
    justify-content: center;
    padding: 0;
  }
  .brand-text,
  .side-new,
  .side-label,
  .ni-tx,
  .ni-tag {
    display: none;
  }
  .ni-ic {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    color: var(--fg-faint);
  }
  .nav { padding: 8px 6px; }
  .nav-item { justify-content: center; padding: 0; }
  .side-foot { display: none; }
  .main-inner { padding: 16px 12px 32px; }
}

/* ---------------- 客户端模式(2026-12-13) ----------------
   壳用 ?client=1 打开: 品牌标放大、侧栏收窄、页面留白收紧,
   更像桌面应用而不是后台网页 */
.app.client { grid-template-columns: 200px minmax(0, 1fr); }
.app.client .main-inner { padding: 20px 20px 40px; }
/* 全局急停: 只在有活动任务时出现在侧栏底部 */
.top-stop {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  width: 100%;
  height: 26px;
  margin-bottom: 6px;
  padding: 0 8px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--bad);
  font: inherit;
  font-size: 11px;
  font-weight: 500;
  cursor: pointer;
}
.top-stop:hover:not(:disabled) { background: var(--bad-soft); }
.top-stop:disabled { opacity: .55; cursor: default; }
.ni-tag.ni-need {
  min-width: 16px;
  height: 16px;
  padding: 0 4px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border-radius: 99px;
  background: var(--warn);
  color: var(--bg);
  font-weight: 650;
}
</style>
