<template>
  <div class="app" :class="{ client: isClient }">
    <div class="app-bg" aria-hidden="true"></div>

    <aside class="side">
      <!-- 品牌区:标记 + 字标 + 版本,一条底线收口 -->
      <router-link to="/home" class="brand">
        <span class="mark">
          <img :src="markSrc" alt="" width="32" height="32" />
        </span>
        <span class="brand-text">
          <span class="brand-name">{{ brand.name }}</span>
          <span class="brand-sub">{{ brand.name_zh || 'CONSOLE' }}</span>
        </span>
      </router-link>

      <!-- 主操作: 回首页并聚焦唯一的主输入框(2026-12-14) -->
      <div class="side-cta">
        <button type="button" class="cta" @click="focusComposer">
          <AppIcon name="plus" :size="14" />
          <span>新建任务</span>
          <span class="cta-kbd">N</span>
        </button>
      </div>

      <!-- 分组导航 -->
      <nav class="nav">
        <div v-for="g in groups" :key="g.label" class="nav-group">
          <div class="side-label">{{ g.label }}</div>
          <router-link
            v-for="it in g.items"
            :key="it.to"
            :to="it.to"
            class="nav-item"
            :class="{ 'is-on': active === it.to }"
          >
            <span class="ni-ic"><AppIcon :name="it.icon" :size="15" /></span>
            <span class="ni-tx">{{ it.text }}</span>
            <span v-if="it.to === '/tasks' && needCount" class="ni-tag ni-need">{{ needCount }}</span>
            <span v-else-if="it.tag" class="ni-tag">{{ it.tag }}</span>
          </router-link>
        </div>
      </nav>

      <!-- 底:主题切换 + 进程状态 -->
      <div class="side-foot">
        <button class="theme-toggle" @click="toggleTheme"
                :title="isDark ? '切换到白亮主题' : '切换到深色主题'">
          <AppIcon :name="isDark ? 'moon' : 'sun'" :size="14" />
          <span>{{ isDark ? '深色' : '白亮' }}</span>
        </button>
        <div class="foot-row">
          <i class="dot" :class="brand.loaded ? 'g' : 'r'"></i>
          <span>{{ brand.loaded ? '本机服务在线' : '服务状态未知' }}</span>
        </div>
        <div class="foot-meta">
          <span>127.0.0.1:8877</span>
          <i class="sep"></i>
          <span>{{ isDark ? '深色' : '白亮' }}主题</span>
        </div>
      </div>
    </aside>

    <div class="work">
      <!-- 顶部工具条:面包屑 + 时钟 + 状态 -->
      <header class="topbar">
        <div class="crumb">
          <span class="crumb-ic"><AppIcon name="bolt" :size="12" /></span>
          <span class="crumb-root">CONSOLE</span>
          <span class="crumb-sep">/</span>
          <span class="crumb-cur">{{ pageTitle }}</span>
        </div>
        <div class="top-meta">
          <span class="top-clock mono">{{ clock }}</span>
          <button v-if="needCount" class="top-need" type="button"
                  :title="needTitle" @click="goNeeds">
            <AppIcon name="alert" :size="12" /> {{ needCount }} 项需处理
          </button>
          <button v-if="isClient" class="top-update" type="button"
                  title="检查客户端更新" @click="checkUpdate">
            <AppIcon name="refresh" :size="12" /> 检查更新
          </button>
          <span class="pill" :class="brand.loaded ? 'ok' : 'bad'"><i class="live"></i>{{ brand.loaded ? 'LIVE' : 'OFFLINE' }}</span>
          <span v-if="brand.version" class="top-ver mono">v{{ brand.version }}</span>
        </div>
      </header>

      <main class="main">
        <div class="main-inner">
          <router-view v-slot="{ Component }">
            <transition name="page" mode="out-in">
              <component :is="Component" />
            </transition>
          </router-view>
        </div>
      </main>
    </div>

    <FeedbackHost />
  </div>
</template>

<script setup>
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import AppIcon from './components/AppIcon.vue'
import FeedbackHost from './components/FeedbackHost.vue'
import { brand, loadBrand } from './brand.js'
import { toast } from './feedback.js'
import { api } from './api.js'
import { agentLabel } from './utils/agents.js'
import { maskPaths } from './utils/text.js'

const route = useRoute()
const router = useRouter()
// 客户端模式(2026-12-13): 壳用 ?client=1 打开, 收紧密度、放大品牌标
const isClient = new URLSearchParams(location.search).has('client')
const markSrc = '/console/mark-128.png'
const active = computed(() => route.path)
const pageTitle = computed(() => route.meta.title || '概览')
// 需要用户处理(2026-12-14): 全局轮询, 侧栏角标 + 顶栏显眼入口 + 新事项 toast
const needCount = ref(0)
const needItems = ref([])
const needTitle = computed(() => needItems.value.slice(0, 3)
  .map(x => x.title || x.task_id).join('\n') || '有任务需要你处理')

// 时钟:统一在工具条里走秒,页面内不再重复
const now = ref(new Date())
let timer = null
let needTimer = null
let needSeenInit = false
let taskTimer = null
let taskSeenInit = false
const NEED_SEEN_KEY = 'bc.seenNeeds.v1'
const TASK_SEEN_KEY = 'bc.seenTasks.v1'
const pad = n => String(n).padStart(2, '0')
const clock = computed(() => {
  const d = now.value
  return `${d.getFullYear()}.${pad(d.getMonth() + 1)}.${pad(d.getDate())} ${pad(d.getHours())}:${pad(
    d.getMinutes()
  )}:${pad(d.getSeconds())}`
})
onMounted(() => {
  timer = setInterval(() => (now.value = new Date()), 1000)
  // 品牌/版本单一来源(scripts/brand.py → /api/brand); 加载成功即代表本机服务在线
  loadBrand()
  loadNeeds()
  loadTaskStates()
  needTimer = setInterval(() => {
    if (!document.hidden) loadNeeds()
  }, 5000)
  taskTimer = setInterval(() => {
    if (!document.hidden) loadTaskStates()
  }, 5000)
  window.addEventListener('keydown', onShortcut)
})
onUnmounted(() => {
  if (timer) clearInterval(timer)
  if (needTimer) clearInterval(needTimer)
  if (taskTimer) clearInterval(taskTimer)
  window.removeEventListener('keydown', onShortcut)
})

// 客户端模式的更新入口: 这里只做快速检查; 发现新版本时转到设置页的
// 更新面板走「下载 → 校验 → 安装并重启」(2026-12-14 Phase 2)。
async function checkUpdate() {
  try {
    const r = await fetch('/api/update/check')
    if (!r.ok) throw new Error('HTTP ' + r.status)
    const j = await r.json()
    if (j.has_update) {
      toast(j.message || '发现新版本，正在打开更新面板', 'info', 4000)
      router.push('/settings')
    } else {
      toast(j.message || '已是最新版本')
    }
  } catch {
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
  try {
    const r = await api.attention()
    needItems.value = r.tasks || []
    needCount.value = (r.tasks || []).length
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
}

function goNeeds() {
  const first = needItems.value[0]
  router.push({ path: '/tasks', query: {
    tab: 'action', ...(first && first.task_id ? { open: first.task_id } : {})
  } })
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
  router.push({ path: '/tasks', query: { open: id } })
}

// 任务完成/失败提醒(2026-12-14): 首页派发后不管在哪个页面都能收到; 首次加载
// 只记基线不弹, 避免刷新页面把历史完成全弹一遍。需处理仍走 loadNeeds。
async function loadTaskStates() {
  try {
    const r = await api.tasks()
    const list = r.tasks || []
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
      for (const t of fresh.slice(0, 3)) {
        const ok = t.status === 'done'
        toast(`${agentLabel(t.active_agent || t.agent)} ${ok ? '完成任务' : '任务失败'}：${taskTitle(t)}`,
              ok ? 'success' : 'error', ok ? 8000 : 12000,
              { label: '查看', onClick: () => openTaskById(t.task_id) })
      }
    }
    taskSeenInit = true
  } catch { /* 保留上一次状态 */ }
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

// N = 新建任务; 输入框/弹窗内不抢占按键
function onShortcut(e) {
  if (e.defaultPrevented || e.metaKey || e.ctrlKey || e.altKey) return
  if (String(e.key).toLowerCase() !== 'n') return
  const el = e.target
  const tag = el && el.tagName
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || (el && el.isContentEditable)) return
  if (document.querySelector('.fb-dialog')) return
  e.preventDefault()
  focusComposer()
}

// 路由切换回到顶部,避免沿用上一页的滚动位置
watch(() => route.fullPath, async () => {
  await nextTick()
  const main = document.querySelector('.main')
  if (main) main.scrollTop = 0
})

// 主题: localStorage 持久化, 默认跟随系统; html[data-theme] 驱动令牌翻转
const isDark = ref(document.documentElement.dataset.theme !== 'light')
function toggleTheme() {
  isDark.value = !isDark.value
  document.documentElement.dataset.theme = isDark.value ? 'dark' : 'light'
  try { localStorage.setItem('xzb-theme', isDark.value ? 'dark' : 'light') } catch {}
}

// 分组导航:标签用英文微大写,与 T3 客户端的分区语义一致
const groups = [
  {
    label: 'Overview',
    items: [
      { to: '/home', icon: 'home', text: '首页' },
      { to: '/tasks', icon: 'tasks', text: '任务中心' },
      { to: '/decisions', icon: 'branch', text: '决策记忆' }
    ]
  },
  {
    label: 'Operations',
    items: [
      { to: '/agents', icon: 'bot', text: '执行体' },
      { to: '/usage', icon: 'chart', text: '会话与用量' },
      { to: '/plugins', icon: 'grid', text: '插件中心' }
    ]
  },
  {
    label: 'System',
    items: [
      { to: '/settings', icon: 'sliders', text: '设置' },
      { to: '/diag', icon: 'bolt', text: '诊断' }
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

/* 极淡的蓝图网格:只在顶部 55% 可见,给纯黑底一点工艺感,不抢内容 */
.app-bg {
  position: fixed;
  inset: 0;
  z-index: 0;
  pointer-events: none;
  background-image: linear-gradient(90deg, rgb(var(--ink) / 0.011) 1px, transparent 1px),
    linear-gradient(rgb(var(--ink) / 0.011) 1px, transparent 1px);
  background-size: 44px 44px;
  -webkit-mask-image: radial-gradient(62% 38% at 62% 0%, #000 0%, transparent 100%);
  mask-image: radial-gradient(62% 38% at 62% 0%, #000 0%, transparent 100%);
}

/* ---------------- 侧栏 ---------------- */
.side {
  position: relative;
  z-index: 2;
  display: flex;
  flex-direction: column;
  min-height: 0;
  background: var(--bg);
  border-right: 1px solid var(--border);
}

.brand {
  display: flex;
  align-items: center;
  gap: 9px;
  height: 52px;
  flex: none;
  padding: 0 12px;
  border-bottom: 1px solid var(--border);
  transition: background var(--t);
}
.brand:hover {
  background: var(--bg-hover);
}
.mark {
  width: 32px;
  height: 32px;
  flex: none;
  display: grid;
  place-items: center;
}
.mark img {
  width: 32px;
  height: 32px;
  border-radius: 9px;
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
.brand-sub {
  font-family: var(--mono);
  font-size: 8.5px;
  letter-spacing: 0.16em;
  color: var(--fg-faint);
}
/* 主操作按钮 */
.side-cta {
  padding: 10px 10px 6px;
  flex: none;
}
.cta {
  display: flex;
  align-items: center;
  gap: 8px;
  height: 34px;
  padding: 0 10px;
  border: 1px solid var(--border);
  border-radius: 9px;
  background: var(--bg-elev);
  color: var(--fg-muted);
  font-size: 12.5px;
  font-weight: 550;
  transition: background var(--t), border-color var(--t), color var(--t);
}
.cta svg {
  color: var(--accent);
}
.cta:hover {
  background: var(--bg-hover);
  border-color: var(--border-strong);
  color: var(--fg);
}
.cta-kbd {
  margin-left: auto;
  font-family: var(--mono);
  font-size: 9px;
  color: var(--fg-faint);
  border: 1px solid var(--border);
  border-radius: 3px;
  padding: 0 3px;
  line-height: 13px;
}

/* 导航 */
.nav {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  overflow-x: hidden;
  padding: 4px 8px 12px;
}
.nav-group + .nav-group {
  margin-top: 12px;
}
.side-label {
  padding: 8px 6px 5px;
  font-family: var(--mono);
  font-size: 9px;
  font-weight: 500;
  letter-spacing: 0.16em;
  text-transform: uppercase;
  color: var(--fg-faint);
}
.nav-item {
  position: relative;
  display: flex;
  align-items: center;
  gap: 9px;
  height: 30px;
  padding: 0 7px;
  border-radius: 6px;
  color: var(--fg-muted);
  font-size: 12.5px;
  letter-spacing: -0.005em;
  transition: background var(--t), color var(--t);
}
.nav-item + .nav-item {
  margin-top: 1px;
}
.nav-item:hover {
  background: var(--bg-hover);
  color: var(--fg);
}
.ni-ic {
  width: 15px;
  height: 15px;
  flex: none;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  color: var(--fg-faint);
  transition: color var(--t);
}
.nav-item:hover .ni-ic {
  color: var(--fg-dim);
}
.ni-tx {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.ni-tag {
  margin-left: auto;
  font-family: var(--mono);
  font-size: 9px;
  color: var(--fg-faint);
}

/* 活跃态:淡底 + 2px 发光条 */
.nav-item.is-on {
  background: rgb(var(--ink) / 0.055);
  color: var(--fg);
  font-weight: 500;
}
.nav-item.is-on .ni-ic {
  color: var(--accent);
}
.nav-item.is-on::before {
  content: "";
  position: absolute;
  left: -8px;
  top: 7px;
  bottom: 7px;
  width: 2px;
  border-radius: 0 2px 2px 0;
  background: var(--accent);
  box-shadow: 0 0 12px var(--accent), 0 0 3px var(--accent);
}

/* 底部状态 */
.side-foot {
  flex: none;
  padding: 10px 12px 12px;
  border-top: 1px solid var(--border);
}
.theme-toggle {
  display: flex;
  align-items: center;
  gap: 7px;
  width: 100%;
  height: 28px;
  padding: 0 9px;
  margin-bottom: 8px;
  border: 1px solid var(--border);
  border-radius: 7px;
  background: var(--bg-elev);
  font-size: 11.5px;
  color: var(--fg-muted);
  transition: background var(--t), border-color var(--t), color var(--t);
}
.theme-toggle:hover {
  background: var(--bg-hover);
  border-color: var(--border-strong);
  color: var(--fg);
}
.tt-ic {
  font-size: 12px;
  color: var(--accent);
}
.foot-row {
  display: flex;
  align-items: center;
  gap: 7px;
  font-size: 11.5px;
  color: var(--fg-muted);
}
.foot-meta {
  display: flex;
  align-items: center;
  gap: 7px;
  margin-top: 5px;
  font-family: var(--mono);
  font-size: 9px;
  letter-spacing: 0.03em;
  color: var(--fg-faint);
}

/* ---------------- 右侧工作区 ---------------- */
.work {
  position: relative;
  z-index: 1;
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
}

.topbar {
  flex: none;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  height: 40px;
  padding: 0 18px;
  border-bottom: 1px solid var(--border);
  background: color-mix(in srgb, var(--bg) 82%, transparent);
  -webkit-backdrop-filter: blur(12px);
  backdrop-filter: blur(12px);
}
.crumb {
  display: flex;
  align-items: center;
  gap: 7px;
  min-width: 0;
  font-family: var(--mono);
  font-size: 9.5px;
  letter-spacing: 0.1em;
  text-transform: uppercase;
}
.crumb .crumb-ic {
  display: inline-flex;
  color: var(--accent);
  opacity: 0.9;
}
.crumb-root {
  color: var(--fg-faint);
}
.crumb-sep {
  color: rgb(var(--ink) / 0.22);
}
.crumb-cur {
  color: var(--fg-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.top-meta {
  display: flex;
  align-items: center;
  gap: 10px;
  flex: none;
}
.top-clock {
  font-size: 10px;
  letter-spacing: 0.04em;
  color: var(--fg-faint);
}

.main {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  overflow-x: hidden;
}
.main-inner {
  max-width: 1520px;
  margin: 0 auto;
  padding: 16px 20px 40px;
}

/* ---------------- 窄屏 ---------------- */
@media (max-width: 1000px) {
  .app {
    grid-template-columns: 60px minmax(0, 1fr);
  }
  .brand {
    justify-content: center;
    padding: 0;
  }
  .brand-text,
  .side-cta,
  .side-label,
  .ni-tx,
  .ni-tag,
  .foot-row span,
  .foot-meta {
    display: none;
  }
  .nav {
    padding: 8px 6px;
  }
  .nav-item {
    justify-content: center;
    padding: 0;
  }
  .nav-item.is-on::before {
    left: -6px;
  }
  .side-foot {
    display: none;
  }
  .main-inner {
    padding: 14px 12px 32px;
  }
  .top-clock {
    display: none;
  }
}

/* ---------------- 客户端模式(2026-12-13) ----------------
   壳用 ?client=1 打开: 品牌标放大、侧栏收窄、页面留白收紧,
   更像桌面应用而不是后台网页 */
.app.client { grid-template-columns: 210px minmax(0, 1fr); }
.app.client .mark,
.app.client .mark img {
  width: 42px;
  height: 42px;
}
.app.client .mark img {
  border-radius: 12px;
  box-shadow: 0 0 0 4px var(--accent-fill);
}
.app.client .brand-name { font-size: 15px; }
.app.client .brand-sub { color: var(--accent); }
.app.client .side-cta { padding: 8px 10px 4px; }
.app.client .main-inner { padding: 12px 16px 28px; }
.top-update {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 24px;
  padding: 0 9px;
  border: 1px solid var(--accent-line);
  border-radius: 99px;
  background: var(--accent-fill);
  color: var(--accent);
  font: inherit;
  font-size: 10.5px;
  cursor: pointer;
}
.top-update:hover { border-color: var(--accent); }
/* 需要用户处理: 顶栏常显入口(琥珀色), 不依赖用户主动点任务中心 */
.top-need {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 24px;
  padding: 0 10px;
  border: 1px solid oklch(76% 0.15 75 / 0.45);
  border-radius: 99px;
  background: oklch(76% 0.15 75 / 0.12);
  color: var(--warn);
  font: inherit;
  font-size: 10.5px;
  font-weight: 550;
  cursor: pointer;
  animation: needPulse 2.4s ease-in-out infinite;
}
.top-need:hover {
  border-color: var(--warn);
  background: oklch(76% 0.15 75 / 0.2);
}
@keyframes needPulse {
  0%, 100% { box-shadow: 0 0 0 0 transparent; }
  50% { box-shadow: 0 0 0 3px oklch(76% 0.15 75 / 0.12); }
}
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
