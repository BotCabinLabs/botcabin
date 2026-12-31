<template>
  <div class="wl-stage">
    <section class="wl-window" role="dialog" aria-modal="true" aria-label="新手引导">
      <header class="wl-winbar">
        <!-- 品牌标只出现一次：第一屏由居中主视觉承担；客户端模式下系统标题栏已有图标，不再重复 -->
        <div v-if="showWinBrand" class="wl-brand">
          <img :src="markSrc" alt="" class="wl-mark" />
          <b>BotCabin</b>
        </div>
        <span v-else class="wl-brand-spacer" aria-hidden="true"></span>
        <div class="wl-pdots" role="img"
             :aria-label="'引导进度：步骤 ' + step + ' / ' + stepMeta.length + ' ' + stepMeta[step - 1].label">
          <span v-for="s in stepMeta" :key="s.n" class="wl-pdot"
                :class="{ on: step === s.n, done: step > s.n }"></span>
        </div>
        <button type="button" class="wl-skip" :disabled="!!busy"
                @click="doSkip">先跳过</button>
      </header>
      <div class="wl-progress" aria-hidden="true">
        <i :style="{ width: (step / stepMeta.length * 100) + '%' }"></i>
      </div>

      <div class="wl-content" :class="{ 'wl-content-setup': step === 2 }">
        <div v-if="loading && !summary" class="glass p-5">
          <SkeletonBlock :rows="6" />
        </div>
        <div v-else-if="loadError && !summary" class="glass p-5">
          <InlineNotice type="error" title="环境检查没有完成" :message="loadError"
                        action-text="重试" @action="load()" />
        </div>

        <template v-else>
      <!-- 1. 欢迎 -->
      <section v-if="step === 1" class="wl-card wl-welcome-card">
        <div class="wl-welcome">
          <div class="wl-hub">
            <img :src="markSrc" alt="" />
          </div>
          <h1>把 AI 应用接进同一个入口</h1>
          <p class="wl-welcome-sub">发现本机应用，确认登录，发出第一个任务。</p>
          <div class="wl-flow-mini" aria-label="三步开始使用">
            <div class="wl-flow-step">
              <span class="wl-flow-ic"><AppIcon name="search" :size="24" /></span>
              <b>发现应用</b>
            </div>
            <span class="wl-flow-line" aria-hidden="true"></span>
            <div class="wl-flow-step">
              <span class="wl-flow-ic"><AppIcon name="shield" :size="24" /></span>
              <b>登录确认</b>
            </div>
            <span class="wl-flow-line" aria-hidden="true"></span>
            <div class="wl-flow-step">
              <span class="wl-flow-ic"><AppIcon name="tasks" :size="24" /></span>
              <b>发出任务</b>
            </div>
          </div>
          <button type="button" class="wl-btn primary wl-welcome-cta" :disabled="!!busy"
                  @click="begin">
            <span>{{ busy === 'start' ? '准备中…' : '开始检查' }}</span>
            <AppIcon v-if="busy !== 'start'" name="arrow" :size="17" />
          </button>
          <p class="wl-welcome-note">约 2 分钟 · 仅本机检查 · 不自动发送任务</p>
          <!-- 匿名产品改进统计：并入第一屏，首次使用即可选择；不再另弹窗叠在引导上 -->
          <label v-if="consentRequired && consentSeen" class="wl-consent" data-testid="welcome-consent">
            <input type="checkbox" v-model="consentOpt" :disabled="!!busy" />
            <span class="wl-consent-main">
              <b>发送匿名产品改进统计</b>
              <small>只含页面访问、模型选择、任务动作等枚举事件；不含提示词、路径与账号，可随时在设置中关闭。</small>
            </span>
          </label>
        </div>
      </section>

      <!-- 2. 环境与执行体扫描 -->
      <section v-else-if="step === 2" class="wl-card wl-setup-card">
        <div class="wl-card-head">
          <div>
            <h2>环境与 AI 应用检查</h2>
            <p>只读扫描；不会启动或登录应用。</p>
          </div>
          <button type="button" class="wl-btn ghost small" :disabled="!!busy"
                  @click="rescan">{{ busy === 'scan' ? '扫描中…' : '↻ 重新扫描' }}</button>
        </div>

        <div v-if="loadError" class="wl-inline-err">
          <InlineNotice type="error" title="上次扫描没有完全成功" :message="loadError"
                        action-text="重试" @action="rescan" />
        </div>

        <div class="wl-setup-grid">
          <div class="wl-setup-main">
            <div class="wl-section-label">本机基础检查</div>
            <div class="wl-checks">
              <div v-for="c in summary.checks || []" :key="c.key" class="wl-check"
                   :class="{ bad: !c.ok }">
                <span class="wl-check-ic"><AppIcon :name="checkIcon(c.key)" :size="15" /></span>
                <span class="wl-check-main">
                  <b>{{ c.label }}</b>
                  <small>{{ c.detail || '—' }}</small>
                </span>
                <span class="wl-dot" :class="c.ok ? 'g' : 'r'">{{ c.ok ? '✓' : '!' }}</span>
              </div>
            </div>

            <!-- beta.4 M5: 默认执行体自动选第一个可用项；签到/入口收进 details，首单 ≤3 动作 -->
            <div class="wl-prep-block">
              <div class="wl-prep-title">
                <span class="wl-step-no">1</span>
                <b>默认执行体</b>
                <small>未点名时优先交给它，之后可在「执行体」页更换</small>
              </div>
              <div v-if="readyCount === 0" class="wl-empty wl-empty-compact">
                <b>还没有可用的执行体</b>
                <p>请先打开至少一个 AI 应用并登录（右侧有登录指引），再重新扫描。</p>
                <div class="wl-empty-ops">
                  <button type="button" class="wl-btn small" @click="rescan">重新扫描</button>
                  <router-link to="/help" class="wl-link">安装与登录说明 →</router-link>
                </div>
              </div>
              <div v-else class="wl-pick-grid wl-pick-grid-3">
                <button v-for="a in readyAgents" :key="a.name" type="button"
                        class="wl-pick wl-pick-compact"
                        :class="{ on: chosen === a.name }" @click="chosen = a.name">
                  <span class="wl-radio" aria-hidden="true"></span>
                  <span class="wl-app-ic" aria-hidden="true">
                    <img v-if="agentIconSrc(a.name)" :src="agentIconSrc(a.name)" alt="" />
                    <AppIcon v-else name="bot" :size="15" />
                  </span>
                  <span class="wl-pick-main">
                    <b>{{ a.label }}</b>
                    <small>{{ pickSub(a) }}</small>
                  </span>
                </button>
              </div>
              <p v-if="otherInstalledCount" class="wl-prep-note">
                另有 {{ otherInstalledCount }} 个未就绪，可稍后在「执行体」页管理
              </p>
            </div>

            <div class="wl-section-label wl-example-label">
              <span><span class="wl-step-no">2</span> 选一条示例，直接去首页发送</span>
            </div>
            <div class="wl-examples">
              <button v-for="e in examples" :key="e.label" type="button"
                      class="wl-example" :disabled="!!busy || readyCount === 0 || !chosenReady"
                      :title="e.text" @click="quickStart(e.text)">
                <span class="wl-example-ic"><AppIcon :name="e.icon" :size="18" /></span>
                <span class="wl-example-main">
                  <b>{{ e.label }}</b>
                  <span>{{ e.desc }}</span>
                </span>
                <small>{{ e.hint }}</small>
                <span class="wl-example-go" aria-hidden="true">→</span>
              </button>
            </div>
          </div>

          <aside class="wl-setup-side">
            <div class="wl-section-label wl-side-label">
              AI 应用
              <span class="wl-count">{{ readyCount }} / {{ (summary.agents || []).length }} 可用</span>
            </div>
            <div class="wl-agents">
              <article v-for="a in summary.agents || []" :key="a.name" class="wl-agent"
                       :class="['st-' + a.state, 'lg-' + (a.login_state || 'unknown')]"
                       :title="stateDesc(a)">
                <div class="wl-agent-top">
                  <span class="wl-app-ic" aria-hidden="true">
                    <img v-if="agentIconSrc(a.name)" :src="agentIconSrc(a.name)" alt="" />
                    <AppIcon v-else name="bot" :size="16" />
                  </span>
                  <div class="wl-agent-name">
                    <b>{{ a.label }}</b>
                    <small v-if="a.version">v{{ a.version }}</small>
                  </div>
                  <span class="wl-state-pill"
                        :class="['st-' + a.state, 'lg-' + (a.login_state || 'unknown')]">
                    {{ stateLabel(a) }}</span>
                  <span v-if="a.default && a.state === 'ready'" class="wl-default-tag">默认</span>
                  <div v-if="(!a.running && a.can_start) || a.state === 'disabled' || (a.kind !== 'cli' && a.installed && a.login_state !== 'confirmed' && a.login_state !== 'not_required')" class="wl-agent-ops">
                    <button v-if="!a.running && a.can_start" type="button"
                            class="wl-btn small" :disabled="!!busy"
                            @click="startAgent(a)">
                      {{ busy === ('start:' + a.name) ? '正在打开…' : '打开应用' }}</button>
                    <button v-if="a.state === 'disabled'" type="button"
                            class="wl-btn small" :disabled="!!busy"
                            @click="toggleEnabled(a)">启用路由</button>
                    <button v-if="a.kind !== 'cli' && a.installed && a.login_state !== 'confirmed' && a.login_state !== 'not_required'" type="button"
                            class="wl-btn small" :class="{ primary: a.running && a.login_state === 'required' }"
                            :disabled="!!busy" @click="openLoginGuide(a)">
                      {{ a.login_state === 'required' ? '去登录' : '登录指引' }}</button>
                  </div>
                </div>
              </article>
            </div>

            <!-- 登录指引: 不代填账号密码、不代点第三方登录页, 只告诉用户在哪里登录并确认 -->
            <section v-if="guideAgentObj" class="wl-login-box" aria-live="polite">
              <div class="wl-login-head">
                <div>
                  <b>{{ guideAgentObj.label }} 登录指引</b>
                  <span>按应用提示登录；不代填密码。</span>
                </div>
                <button type="button" class="wl-login-close"
                        aria-label="收起登录指引" @click="loginGuideAgent = ''">×</button>
              </div>
              <ol class="wl-login-steps">
                <li v-for="(s, i) in guideFor(guideAgentObj).steps" :key="i">{{ s }}</li>
              </ol>
              <p class="wl-login-note">{{ guideFor(guideAgentObj).tip }}</p>
              <div class="wl-login-ops">
                <button v-if="!guideAgentObj.running && guideAgentObj.can_start"
                        type="button" class="wl-btn small primary" :disabled="!!busy"
                        @click="startAgent(guideAgentObj)">
                  {{ busy === ('start:' + guideAgentObj.name) ? '正在打开…' : '打开应用' }}</button>
                <button v-if="guideAgentObj.state === 'disabled'" type="button"
                        class="wl-btn small" :disabled="!!busy"
                        @click="toggleEnabled(guideAgentObj)">启用路由</button>
                <button type="button" class="wl-btn small primary"
                        :disabled="!!busy || guideAgentObj.state !== 'ready'"
                        title="重新检测登录状态"
                        @click="recheckLogin(guideAgentObj)">
                  {{ busy === ('login:' + guideAgentObj.name) ? '检测中…' : '重新检测' }}</button>
                <span v-if="guideAgentObj.state !== 'ready'" class="wl-login-wait">
                  先打开应用并保持运行，再重新检测</span>
              </div>
            </section>

            <details class="wl-advanced">
              <summary>自动签到与更多设置（可选）</summary>
              <div v-if="checkinOptions.length" class="wl-checkin-list">
                <label v-for="c in checkinOptions" :key="c.agent"
                       class="wl-checkin-row" :class="{ off: !checkinChoice[c.agent] }">
                  <input type="checkbox" v-model="checkinChoice[c.agent]" :disabled="!!busy" />
                  <span class="wl-checkin-main">
                    <b>{{ c.label }}</b>
                    <small>{{ c.note }}</small>
                  </span>
                  <span class="wl-checkin-state" :class="'ci-' + checkinState(c.agent)">
                    {{ checkinHint(c) }}
                  </span>
                </label>
              </div>
              <p class="wl-advanced-note">
                执行体路由、登录态与签到统一在 <router-link to="/agents">执行体</router-link> 页管理；
                其它入口在 <router-link to="/settings">设置 → 接入向导</router-link>。
              </p>
            </details>
          </aside>
        </div>

        <div class="wl-actions">
          <button type="button" class="wl-btn ghost" :disabled="!!busy"
                  @click="goStep(1)">上一步</button>
          <button type="button" class="wl-btn primary"
                  :disabled="!!busy || readyCount === 0 || !chosenReady"
                  @click="quickStart('')">
            {{ busy === 'quick' ? '保存中…' : '直接开始使用 →' }}
          </button>
        </div>
      </section>
        </template>
      </div>

    </section>
  </div>
</template>

<script setup>
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import AppIcon from '../components/AppIcon.vue'
import InlineNotice from '../components/InlineNotice.vue'
import SkeletonBlock from '../components/SkeletonBlock.vue'
import { api } from '../api.js'
import { showError, toast } from '../feedback.js'
import { explainError } from '../utils/errors.js'
import { track } from '../analytics.js'
import { agentIconSrc } from '../utils/agentIcons.js'
import { overview } from '../utils/overviewStore.js'

const router = useRouter()
const markSrc = '/console/mark-128.png'
const isClient = new URLSearchParams(location.search).has('client')
// beta.4 M5: 首单压缩为 3 个动作（开始检查 → 选示例/直接开始 → 首页发送）。
// 旧的 step 3/4 仅保留内部兼容；UI 只用 1/2 两屏。
const stepMeta = [
  { n: 1, label: '欢迎' },
  { n: 2, label: '环境与第一个任务' },
]
const examples = [
  { label: '快速问答', desc: '验证链路', icon: 'bolt', hint: '128 × 4 = ?',
    text: '用执行体回答：128 乘以 4 等于几？只回答数字' },
  { label: '整理目录', desc: '列出文件', icon: 'folder', hint: '当前目录文件清单',
    text: '列出当前目录下的文件，按名称排序，只报文件名。' },
  { label: '写个小文件', desc: '生成笔记', icon: 'file', hint: '创建 notes.md',
    text: '创建一个 notes.md，写 3 条今日工作笔记，完成后报出文件路径和行数。' },
]

const LOGIN_GUIDES = {
  workbuddy: {
    steps: [
      '在 WorkBuddy 窗口里找到登录入口（通常在右上角头像或左下角账号区）。',
      '按界面提示用手机号/微信/邮箱完成登录；需要扫码时用手机扫一扫。',
      '登录后确认能看到可以输入任务的主界面（不是登录页或欢迎弹窗）。',
    ],
    tip: '如果应用里弹出更新/引导/权限提示，先按应用提示处理完再回来确认。',
  },
  codebuddy: {
    steps: [
      '在 CodeBuddy 窗口里找到登录入口（通常在左下角账号区或右上角头像）。',
      '按界面提示完成登录（手机号/微信/邮箱或扫码），不要关闭出现授权提示的窗口。',
      '登录后确认 IDE 主界面已加载、可以正常打开项目/对话。',
    ],
    tip: '首次打开 IDE 可能还会让你选择主题/导入设置，按默认继续即可。',
  },
  trae: {
    steps: [
      '在 Trae CN 窗口里点击登录入口（通常在右上角或左下角头像）。',
      '按界面提示完成登录（手机号/邮箱或扫码）。',
      '登录后确认能看到 IDE / SOLO 对话界面，而不是登录页。',
    ],
    tip: '如果提示需要更新或重启客户端，先完成更新再回到这里检测。',
  },
  qwenwork: {
    steps: [
      '打开千问办公客户端，在登录页按提示扫码或用手机号登录。',
      '登录后等待主界面加载完成，确认能看到可以输入任务/对话的区域。',
      '如果客户端停在更新提示或公告弹窗，先按界面提示处理完。',
    ],
    tip: '千问办公通过桌面界面操作；登录后请保持窗口打开，不要最小化到无法操作。',
  },
  doubao: {
    steps: [
      '打开豆包桌面客户端，点击登录并按界面提示完成登录（手机号/扫码等方式）。',
      '登录后切换到「工作」页面，确认能看到可以输入任务的输入框。',
      '如果有弹窗/更新提示，先按应用提示处理完再回来确认。',
    ],
    tip: '豆包「工作」页和「对话」页功能不同；任务会发到工作页。',
  },
}

const loading = ref(true)
const loadError = ref('')
const summary = ref(null)
const step = ref(1)
const busy = ref('')
const chosen = ref('')
const loginGuideAgent = ref('')
const checkinChoice = reactive({})

// 顶栏品牌：客户端模式（系统标题栏已有图标）或第一屏（居中主视觉已有大标）时不重复显示
const showWinBrand = computed(() => !isClient && step.value !== 1)

// 匿名产品改进统计（可选）：首次引导第一屏勾选；仅当后端尚未记录选择时显示。
// 默认不勾（opt-in 必须是用户的明确动作），勾选框本身就是提醒。
const consentRequired = ref(false)
const consentSeen = ref(false)
const consentOpt = ref(false)
async function loadConsent() {
  try {
    const r = await api.privacyConsent()
    consentRequired.value = !!(r && r.ok !== false && r.required)
  } catch { consentRequired.value = false }
}
watch([step, consentRequired], ([s, req]) => {
  if (s === 1 && req) consentSeen.value = true
}, { immediate: true })
async function saveConsent() {
  if (!consentRequired.value || !consentSeen.value) return
  try {
    await api.privacyConsentSet(consentOpt.value ? 'accept' : 'decline')
    consentRequired.value = false
  } catch { /* 保存失败不阻塞引导；离开引导后壳层会兜底询问 */ }
}

const agents = computed(() => summary.value?.agents || [])
const readyCount = computed(() => agents.value.filter(a => a.usable).length)
const readyAgents = computed(() => agents.value.filter(a => a.usable))
const otherInstalledCount = computed(() =>
  agents.value.filter(a => a.installed && !a.usable).length)
const checkinOptions = computed(() => summary.value?.checkin || [])
const chosenReady = computed(() =>
  agents.value.some(a => a.name === chosen.value && a.usable))
const pickable = computed(() => agents.value.filter(a => a.installed || a.enabled))

function agentByName(name) {
  return agents.value.find(a => a.name === name) || null
}
function checkinState(name) {
  const a = agentByName(name)
  if (!a || !a.installed) return 'missing'
  if (a.login_state === 'required') return 'required'
  if (a.login_state === 'confirmed') return 'logged'
  return 'unknown'
}
function checkinHint(c) {
  const a = agentByName(c.agent)
  if (!a || !a.installed) return '未检测到安装'
  if (a.login_state === 'required') return '未登录 · 登录后生效'
  if (a.login_state === 'confirmed') {
    return a.running ? '已登录 · 在线' : '已登录 · 到点自动打开'
  }
  return a.running ? '在线 · 待确认' : '已安装 · 待确认'
}
const guideAgentObj = computed(() =>
  agents.value.find(a => a.name === loginGuideAgent.value) || null)
function guideFor(a) {
  return LOGIN_GUIDES[a?.name] || {
    steps: [
      '打开应用，在应用内按提示完成账号登录。',
      '确认已经进入可以输入任务的主界面。',
      '回到这里点「我已登录，重新检测」。',
    ],
    tip: 'BotCabin 不会代填账号密码，也不会保存你的登录信息。',
  }
}

function stateLabel(a) {
  if (a.kind === 'cli') {
    if (a.state === 'disabled') return '已停用'
    if (a.state === 'missing') return '未安装'
    return '在线 · 后台运行'
  }
  if (a.state === 'ready') {
    if (a.login_state === 'required') return '在线 · 未登录'
    if (a.login_state === 'confirmed') return '在线 · 已登录'
    return '在线 · 待确认'
  }
  if (a.state === 'stopped') {
    if (a.login_state === 'confirmed') return '离线 · 已登录'
    if (a.login_state === 'required') return '离线 · 未登录'
    return '离线 · 未打开'
  }
  return { missing: '未安装', disabled: '已停用' }[a.state] || a.state
}
function stateDesc(a) {
  if (a.kind === 'cli') {
    if (a.state === 'disabled') return '已安装，但路由已停用；到执行体页打开「参与路由」后可用。'
    return '后台按需运行，不需要打开窗口，也不需要单独确认登录。'
  }
  if (a.state === 'missing') return '没有在这台电脑上检测到安装，装好后重新扫描。'
  if (a.state === 'stopped') {
    if (a.login_state === 'confirmed') return '已安装但还没打开；打开后即可使用，已检测到登录信息。'
    if (a.login_state === 'required') return '已安装但还没打开，也没有检测到有效登录。'
    return a.can_start ? '已安装但还没打开；发送任务时会自动帮你打开。' : '请手动打开应用后重新扫描。'
  }
  if (a.state === 'disabled') return '路由已停用；打开「参与路由」后即可接收任务。'
  if (a.login_state === 'required') return '还没登录；请按登录指引在应用内完成登录。'
  if (a.login_state === 'confirmed') return '应用已打开并连接，已检测到登录信息，可以接任务。'
  return '应用已打开并连接，暂未确认登录状态。'
}
function pickSub(a) {
  if (a.kind === 'cli') return '在线 · 后台运行'
  if (a.running && a.login_state === 'confirmed') return '在线 · 已登录'
  if (a.running) return '在线 · 待确认'
  return a.login_state === 'confirmed' ? '在线 · 已登录' : '在线 · 可接任务'
}
function checkIcon(key) {
  return { service: 'pulse', data_dir: 'folder', version: 'bolt' }[key] || 'check'
}

async function load(silent = false) {
  if (!silent) loading.value = true
  loadError.value = ''
  try {
    const r = await api.onboardingSummary()
    if (r && r.ok === false) throw new Error(r.message || '扫描失败')
    summary.value = r
    for (const c of (r.checkin || [])) {
      if (c && c.agent && !(c.agent in checkinChoice)) {
        // beta.4 M5 review: 未安装/未登录/已停用的应用不默认开启自动签到
        const ag = (r.agents || []).find(x => x && x.name === c.agent)
        const canCheck = !!(ag && ag.installed && ag.state !== 'disabled'
          && ag.login_state !== 'required')
        checkinChoice[c.agent] = c.enabled !== false && canCheck
      }
    }
    const readyList = (r.agents || []).filter(a => a.usable)
    if (!readyList.some(a => a.name === chosen.value)) {
      chosen.value = (readyList[0] && readyList[0].name)
        || r.default_agent || r.recommended_agent || ''
    }
  } catch (e) {
    loadError.value = explainError(e, '环境检查失败').message
    if (!silent) summary.value = null
  } finally {
    if (!silent) loading.value = false
  }
}

onMounted(async () => {
  loadConsent()
  await load()
  if (summary.value && summary.value.state?.status === 'in_progress') {
    const s = Number(summary.value.state.step || 1)
    step.value = s >= 2 ? 2 : 1
  }
})

async function runAction(payload, retry) {
  try {
    const r = await api.onboardingUpdate(payload)
    if (r && r.ok === false) throw new Error(r.message || '操作没有生效')
    return r
  } catch (e) {
    showError({ ...explainError(e, '引导操作失败'), retry })
    return null
  }
}

async function begin() {
  if (busy.value) return
  busy.value = 'start'
  await saveConsent()
  const r = await runAction({ action: 'start', step: 2 }, begin)
  track('task_action', { action: 'onboarding_start', result: r ? 'ok' : 'failed' })
  if (r) {
    step.value = 2
    await load(true)
  }
  busy.value = ''
}

async function goStep(n) {
  if (busy.value) return
  busy.value = 'step'
  const r = await runAction({ action: 'step', step: n }, () => goStep(n))
  if (r) step.value = n
  busy.value = ''
  if (r && n === 2) await load(true)
}

async function rescan() {
  if (busy.value) return
  busy.value = 'scan'
  await load(true)
  busy.value = ''
  if (!loadError.value) toast('扫描完成', 'success')
}

function openLoginGuide(a) {
  if (!a || a.kind === 'cli') return
  loginGuideAgent.value = a.name
}

async function startAndGuide(a) {
  openLoginGuide(a)
  await startAgent(a)
}

async function startAgent(a) {
  if (busy.value) return
  busy.value = 'start:' + a.name
  try {
    const r = await api.agentStart(a.name)
    if (r && r.ok === false) throw new Error(r.message || '应用没有启动')
    await load(true)
    const fresh = (summary.value?.agents || []).find(x => x.name === a.name)
    if (fresh && fresh.login_state === 'confirmed') {
      toast(`${a.label} 已打开 · 已登录`, 'success')
    } else if (fresh && fresh.login_state === 'required') {
      loginGuideAgent.value = a.name
      toast(`${a.label} 已打开，请按登录引导完成登录`, 'info', 5000)
    } else {
      toast(`${a.label} 已打开`, 'success')
    }
  } catch (e) {
    showError({ ...explainError(e, '打开应用失败'), retry: () => startAgent(a) })
  } finally {
    busy.value = ''
  }
}

async function recheckLogin(a) {
  if (busy.value || !a || a.state !== 'ready') return
  busy.value = 'login:' + a.name
  try {
    await load(true)
    const fresh = (summary.value?.agents || []).find(x => x.name === a.name)
    if (fresh && fresh.login_state === 'confirmed') {
      toast(`${a.label} 已登录，可直接使用`, 'success')
      loginGuideAgent.value = ''
    } else if (fresh && fresh.login_state === 'required') {
      toast('仍检测到未登录状态，请先在应用内完成登录', 'info')
    } else {
      toast('暂未检测到登录状态，请确认应用窗口已登录完成', 'info')
    }
  } catch (e) {
    showError({ ...explainError(e, '重新检测登录失败'), retry: () => recheckLogin(a) })
  } finally {
    busy.value = ''
  }
}

async function toggleEnabled(a, ev) {
  if (busy.value) return
  const enabled = ev && ev.target ? !!ev.target.checked : !a.enabled
  busy.value = 'toggle:' + a.name
  try {
    const r = await api.agentEnabled(a.name, enabled)
    if (r && r.ok === false) throw new Error(r.message || '设置没有生效')
    await load(true)
  } catch (e) {
    showError({ ...explainError(e, '更新路由开关失败'),
      retry: () => toggleEnabled(a, null) })
  } finally {
    busy.value = ''
  }
}

// beta.4 M5: 一次 POST 合并默认执行体 + 签到偏好 + 完成引导；带 draft 时去首页聚焦发送。
async function quickStart(draft) {
  if (busy.value) return
  if (readyCount.value === 0 || !chosenReady.value) return
  busy.value = 'quick'
  try {
    const prefs = {}
    for (const c of checkinOptions.value) {
      prefs[c.agent] = !!checkinChoice[c.agent]
    }
    const r = await runAction({
      action: 'quick_start',
      agent: chosen.value,
      checkin_prefs: prefs,
      entry: 'console'
    }, () => quickStart(draft))
    track('task_action', { action: 'onboarding_complete', result: r ? 'ok' : 'failed' })
    if (!r) return
    await saveConsent()
    // 引导已完成：立即刷新共享 overview，避免首页仍显示旧准备清单
    overview.onboarding = {
      ...(overview.onboarding || {}),
      show_checklist: false,
      state: r.state || { ...(overview.onboarding?.state || {}), status: 'done' }
    }
    if (draft) router.push({ path: '/home', query: { draft } })
    else router.push('/home')
  } finally {
    busy.value = ''
  }
}

async function doSkip() {
  if (busy.value) return
  busy.value = 'skip'
  await saveConsent()
  try {
    await api.onboardingUpdate({ action: 'skip' })
  } catch { /* 跳过不应被网络错误阻塞 */ }
  track('task_action', { action: 'onboarding_skip', result: 'ok' })
  busy.value = ''
  router.replace('/home')
}
</script>

<style scoped>
/* 首次引导:全屏舞台 + 居中浮窗,不再嵌在侧栏页面里 */
.wl-stage {
  height: 100vh;
  min-height: 0;
  padding: 12px 24px 32px;
  display: flex;
  align-items: center;
  justify-content: center;
  overflow: hidden;
}
.wl-window {
  width: min(1120px, 100%);
  height: min(760px, calc(100vh - 48px));
  min-height: 0;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  border: 1px solid var(--border-strong);
  border-radius: 18px;
  background: var(--bg-elev);
  box-shadow: 0 34px 90px -34px rgb(var(--shade) / 0.8),
    0 1px 0 rgb(var(--ink) / 0.05) inset;
}
.wl-winbar {
  flex: none;
  display: grid;
  grid-template-columns: auto minmax(0, 1fr) auto;
  align-items: center;
  gap: 18px;
  height: 54px;
  padding: 0 18px;
  border-bottom: 1px solid var(--border);
  background: var(--bg-card);
}
.wl-brand {
  display: flex;
  align-items: center;
  gap: 9px;
  min-width: 0;
}
.wl-mark {
  width: 28px;
  height: 28px;
  border-radius: 8px;
  border: 1px solid var(--border);
  background: var(--bg-elev);
  flex: none;
}
.wl-brand b {
  font-size: 13px;
  font-weight: 650;
  color: var(--fg);
}
.wl-pdots {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
}
.wl-pdot {
  width: 7px;
  height: 7px;
  border-radius: 999px;
  background: var(--border-strong);
  transition: width 0.2s var(--ease), background 0.2s var(--ease);
}
.wl-pdot.done { background: var(--accent-line); }
.wl-pdot.on { width: 22px; background: var(--accent); }
.wl-skip {
  justify-self: end;
  border: 1px solid transparent;
  background: transparent;
  color: var(--fg-dim);
  font-size: 12px;
  padding: 6px 10px;
  border-radius: 8px;
  cursor: pointer;
  white-space: nowrap;
}
.wl-skip:hover:not(:disabled) { color: var(--fg); border-color: var(--border); }
.wl-skip:disabled { opacity: 0.45; cursor: default; }
.wl-progress {
  flex: none;
  height: 2px;
  background: var(--border-faint);
}
.wl-progress i {
  display: block;
  height: 100%;
  background: var(--accent);
  transition: width 0.25s var(--ease);
}
.wl-content {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 18px 24px 0;
  scrollbar-gutter: stable;
  display: flex;
  flex-direction: column;
}
.wl-card { flex: 1 0 auto; padding: 0; display: flex; flex-direction: column; }
.wl-content.wl-content-setup { overflow: hidden; }
.wl-setup-card { flex: 1 1 0; min-height: 0; height: 100%; }
.wl-setup-grid {
  flex: 1 1 auto;
  min-height: 0;
  display: grid;
  grid-template-columns: minmax(0, 1.04fr) minmax(0, 0.96fr);
  gap: 20px;
  overflow: hidden;
  padding-bottom: 10px;
}
.wl-setup-main, .wl-setup-side {
  min-height: 0;
  overflow-y: auto;
  padding-right: 2px;
  padding-bottom: 2px;
  scrollbar-gutter: stable;
}
.wl-setup-main { display: flex; flex-direction: column; }
.wl-setup-main .wl-section-label:first-child,
.wl-setup-side .wl-section-label:first-child { margin-top: 2px; }
.wl-example-label { justify-content: flex-start; gap: 6px; margin-top: 2px; }
.wl-example-label .wl-step-no { width: 17px; height: 17px; }
.wl-side-label { margin-top: 0; }
.wl-card-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
  margin-bottom: 14px;
}
.wl-card h2 {
  margin: 0 0 4px;
  font-size: 17px;
  font-weight: 650;
  color: var(--fg);
}
.wl-card-head p { margin: 0; font-size: 12px; color: var(--fg-dim); }
.wl-welcome-card {
  flex: 1;
  display: flex;
  align-items: center;
  justify-content: center;
}
.wl-welcome {
  width: 100%;
  max-width: 560px;
  padding: 6px 0 4px;
  text-align: center;
}
.wl-hub {
  width: 72px;
  height: 72px;
  margin: 0 auto 16px;
  display: grid;
  place-items: center;
  border: 1px solid var(--accent-line);
  border-radius: 20px;
  background: var(--accent-fill);
}
.wl-hub img {
  width: 44px;
  height: 44px;
  border-radius: 12px;
  display: block;
}
.wl-welcome h1 {
  margin: 0 0 6px;
  font-size: 25px;
  font-weight: 650;
  letter-spacing: -0.02em;
  color: var(--fg);
}
.wl-welcome-sub {
  margin: 0 0 22px;
  font-size: 12.5px;
  color: var(--fg-dim);
}
.wl-flow-mini {
  display: flex;
  align-items: center;
  justify-content: center;
  margin: 0 auto 24px;
}
.wl-flow-step {
  width: 96px;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 7px;
}
.wl-flow-ic {
  width: 52px;
  height: 52px;
  display: grid;
  place-items: center;
  border: 1px solid var(--border);
  border-radius: 15px;
  background: var(--bg-card);
  color: var(--accent);
}
.wl-flow-step b {
  font-size: 11.5px;
  font-weight: 550;
  color: var(--fg-muted);
}
.wl-flow-line {
  width: 26px;
  height: 1px;
  margin-bottom: 21px;
  background: var(--border-strong);
}
.wl-btn.wl-welcome-cta {
  min-width: 240px;
  height: 48px;
  padding: 0 34px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  border-radius: 12px;
  font-size: 14px;
  font-weight: 650;
  letter-spacing: 0.01em;
  box-shadow: 0 14px 30px -14px var(--accent);
  transition: background var(--t), transform var(--t), box-shadow var(--t);
}
.wl-btn.wl-welcome-cta:hover:not(:disabled) {
  transform: translateY(-1px);
  box-shadow: 0 18px 34px -14px var(--accent);
}
.wl-btn.wl-welcome-cta:active:not(:disabled) { transform: translateY(0); }
.wl-welcome-note {
  margin: 11px 0 0;
  font-size: 10.5px;
  letter-spacing: 0.01em;
  color: var(--fg-faint);
}
.wl-tip {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  margin: 0 0 11px;
  padding: 0;
  border: 0;
  background: transparent;
  font-size: 11px;
  line-height: 1.55;
  color: var(--fg-dim);
}
.wl-tip-ic {
  flex: none;
  margin-top: 1px;
  color: var(--accent);
}
.wl-tip b {
  margin-right: 4px;
  color: var(--fg-muted);
  font-weight: 600;
}
.wl-section-label {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin: 16px 0 8px;
  font-size: 11px;
  font-weight: 600;
  color: var(--fg-muted);
}
.wl-count { font-weight: 400; color: var(--fg-faint); }
.wl-checks {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 8px;
}
.wl-check {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  padding: 8px 9px;
  border: 1px solid var(--border-faint);
  border-radius: 10px;
  background: var(--bg-elev);
}
.wl-check.bad { border-color: color-mix(in srgb, var(--bad) 35%, transparent); }
.wl-check-ic {
  width: 26px;
  height: 26px;
  flex: none;
  display: grid;
  place-items: center;
  border: 1px solid var(--border-faint);
  border-radius: 8px;
  background: var(--bg-card);
  color: var(--accent);
}
.wl-check-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 1px;
}
.wl-check-main b {
  font-size: 11.5px;
  font-weight: 550;
  color: var(--fg);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.wl-check-main small {
  font-size: 10px;
  color: var(--fg-faint);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.wl-dot {
  width: 18px;
  height: 18px;
  border-radius: 50%;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 10px;
  flex: none;
}
.wl-dot.g { background: var(--ok-soft); color: var(--ok); }
.wl-dot.r { background: var(--bad-soft); color: var(--bad); }
.wl-agents {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.wl-agent {
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--bg-elev);
  padding: 6px 9px;
  display: flex;
  flex-direction: column;
  gap: 0;
  min-height: 40px;
  justify-content: center;
}
.wl-agent.st-ready { border-color: color-mix(in srgb, var(--ok) 38%, transparent); }
.wl-agent.st-ready.lg-required {
  border-color: color-mix(in srgb, var(--warn) 45%, transparent);
  background: color-mix(in srgb, var(--warn) 5%, var(--bg-elev));
}
.wl-agent.st-missing { opacity: 0.78; }
.wl-agent-top { display: flex; align-items: center; gap: 7px; min-width: 0; }
.wl-setup-side .wl-app-ic { width: 24px; height: 24px; border-radius: 7px; }
.wl-app-ic {
  width: 30px;
  height: 30px;
  flex: none;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: var(--accent);
  overflow: visible;
}
.wl-app-ic img {
  width: 100%;
  height: 100%;
  object-fit: contain;
  display: block;
}
.wl-agent-name { flex: 1; min-width: 54px; display: flex; align-items: baseline; gap: 5px; overflow: hidden; }
.wl-agent-name b { font-size: 12px; color: var(--fg); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.wl-agent-name small { font-size: 9.5px; color: var(--fg-faint); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; max-width: 88px; }
.wl-state-pill {
  flex: none;
  font-size: 9.5px;
  padding: 1px 6px;
  border-radius: 999px;
  border: 1px solid var(--border);
  color: var(--fg-dim);
  white-space: nowrap;
}
.wl-state-pill.st-ready { color: var(--ok); border-color: color-mix(in srgb, var(--ok) 35%, transparent); }
.wl-state-pill.st-ready.lg-required { color: var(--warn); border-color: color-mix(in srgb, var(--warn) 40%, transparent); }
.wl-state-pill.st-stopped { color: var(--warn); border-color: color-mix(in srgb, var(--warn) 35%, transparent); }
.wl-agent-desc { margin: 0; font-size: 11px; line-height: 1.5; color: var(--fg-dim); }
.wl-agent-ops { display: flex; align-items: center; gap: 4px; min-height: 0; flex-wrap: nowrap; flex: none; margin-left: auto; }
.wl-agent-ops .wl-btn.small { padding: 3px 7px; font-size: 10px; border-radius: 6px; white-space: nowrap; }
.wl-ready-hint, .wl-missing-hint { font-size: 10.5px; color: var(--fg-faint); }
.wl-ready-hint.warn { color: var(--warn); }
.wl-default-tag {
  font-size: 9.5px; color: var(--accent); border: 1px solid var(--accent-line);
  border-radius: 999px; padding: 0 5px; margin-left: 0; white-space: nowrap; flex: none;
}
.wl-note { font-size: 11px; color: var(--fg-dim); margin: 10px 0 0; }
.wl-note a, .wl-link { color: var(--accent); text-decoration: none; }
.wl-login-box {
  margin-top: 12px;
  padding: 12px 13px;
  border: 1px solid var(--accent-line);
  border-radius: 11px;
  background: var(--accent-fill);
}
.wl-login-head {
  display: flex;
  justify-content: space-between;
  gap: 10px;
  align-items: flex-start;
}
.wl-login-head b { display: block; font-size: 13px; color: var(--fg); margin-bottom: 3px; }
.wl-login-head span { display: block; font-size: 11px; line-height: 1.65; color: var(--fg-dim); }
.wl-login-close {
  flex: none;
  border: 0;
  background: transparent;
  color: var(--fg-dim);
  font-size: 17px;
  line-height: 1;
  cursor: pointer;
  padding: 2px 5px;
  border-radius: 6px;
}
.wl-login-close:hover { color: var(--fg); background: var(--bg-hover); }
.wl-login-steps {
  margin: 10px 0 7px;
  padding-left: 19px;
  color: var(--fg-muted);
  font-size: 12px;
  line-height: 1.8;
}
.wl-login-steps li { margin-bottom: 2px; }
.wl-login-note { margin: 0 0 9px; font-size: 11px; line-height: 1.65; color: var(--fg-dim); }
.wl-login-ops { display: flex; align-items: center; gap: 7px; flex-wrap: wrap; }
.wl-login-wait { font-size: 10.5px; color: var(--warn); }
.wl-inline-err { margin-bottom: 10px; }
.wl-actions {
  position: sticky;
  bottom: 0;
  z-index: 4;
  display: flex;
  justify-content: flex-end;
  align-items: center;
  gap: 8px;
  margin: auto -24px 0;
  padding: 13px 24px 15px;
  border-top: 1px solid var(--border-faint);
  background: var(--bg-elev);
  box-shadow: 0 -16px 24px -22px rgb(var(--shade) / 0.55);
}
.wl-actions-hint {
  margin-right: auto;
  font-size: 11px;
  color: var(--fg-faint);
}
.wl-prep { gap: 0; }
.wl-prep-block { margin-top: 16px; margin-bottom: 12px; }
.wl-setup-main .wl-pick-grid.wl-pick-grid-3 { gap: 6px; }
.wl-setup-main .wl-pick.wl-pick-compact { padding: 6px 8px; gap: 6px; border-radius: 9px; }
.wl-setup-main .wl-pick.wl-pick-compact .wl-app-ic { width: 20px; height: 20px; border-radius: 6px; }
.wl-setup-main .wl-pick-main b { font-size: 11.5px; }
.wl-setup-main .wl-pick-main small { font-size: 9.5px; }
.wl-prep-title {
  display: flex;
  align-items: baseline;
  gap: 6px;
  margin-bottom: 7px;
  min-width: 0;
}
.wl-prep-title b { font-size: 12.5px; color: var(--fg); font-weight: 600; white-space: nowrap; }
.wl-prep-title small {
  font-size: 10.5px;
  color: var(--fg-faint);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.wl-step-no {
  flex: none;
  width: 17px;
  height: 17px;
  display: inline-grid;
  place-items: center;
  border-radius: 50%;
  background: var(--accent-fill);
  border: 1px solid var(--accent-line);
  color: var(--accent);
  font-size: 10px;
  font-weight: 650;
  align-self: center;
}
.wl-pick-grid.wl-pick-grid-3 { grid-template-columns: repeat(3, minmax(0, 1fr)); }
.wl-pick.wl-pick-compact { padding: 8px 10px; gap: 8px; }
.wl-pick.wl-pick-compact .wl-pick-main small { font-size: 10px; }
.wl-prep-note { margin: 6px 0 0; font-size: 10.5px; color: var(--fg-faint); line-height: 1.5; }
.wl-empty-compact { padding: 10px 12px; }
.wl-empty-compact p { margin: 4px 0 8px; font-size: 11.5px; }
.wl-checkin-list {
  display: grid;
  gap: 0;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--bg-elev);
  overflow: hidden;
}
.wl-checkin-row {
  display: flex;
  align-items: center;
  gap: 9px;
  padding: 8px 11px;
  cursor: pointer;
  transition: background var(--t), opacity var(--t);
}
.wl-checkin-row + .wl-checkin-row { border-top: 1px solid var(--border-faint); }
.wl-checkin-row:hover { background: var(--bg-hover); }
.wl-checkin-row.off { opacity: 0.62; }
.wl-checkin-row input {
  width: 15px;
  height: 15px;
  flex: none;
  accent-color: var(--accent);
  cursor: pointer;
}
.wl-checkin-row .wl-app-ic { width: 26px; height: 26px; border-radius: 7px; }
.wl-checkin-main { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 1px; }
.wl-checkin-main b { font-size: 12.5px; color: var(--fg); font-weight: 600; }
.wl-checkin-main small {
  font-size: 10.5px;
  color: var(--fg-dim);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.wl-checkin-state {
  flex: none;
  font-size: 10px;
  padding: 2px 7px;
  border-radius: 999px;
  border: 1px solid var(--border);
  color: var(--fg-dim);
  background: var(--bg-card);
  white-space: nowrap;
}
.wl-checkin-state.ci-logged {
  color: var(--ok);
  border-color: color-mix(in srgb, var(--ok) 35%, transparent);
  background: color-mix(in srgb, var(--ok) 9%, transparent);
}
.wl-checkin-state.ci-required { color: var(--warn); border-color: color-mix(in srgb, var(--warn) 35%, transparent); }
.wl-checkin-state.ci-missing { color: var(--fg-faint); }
.wl-checkin-rules {
  margin: 8px 0 0;
  padding: 8px 11px 8px 26px;
  border-radius: 9px;
  background: var(--bg-card);
  border: 1px solid var(--border-faint);
  font-size: 10.5px;
  line-height: 1.65;
  color: var(--fg-dim);
}
.wl-checkin-rules li { margin: 0; }
.wl-checkin-rules b { color: var(--fg-muted); font-weight: 600; }
.wl-advanced {
  margin-top: 10px;
  border: 1px solid var(--border-faint);
  border-radius: 10px;
  padding: 7px 10px;
  background: var(--bg-elev);
  font-size: 11px;
  color: var(--fg-dim);
}
.wl-advanced summary { cursor: pointer; color: var(--fg-muted); }
.wl-advanced[open] summary { margin-bottom: 8px; }
.wl-advanced .wl-section-label { margin: 6px 0 6px; }
.wl-advanced-note { margin: 9px 0 2px; font-size: 11px; line-height: 1.6; }
.wl-advanced-note a { color: var(--accent); }
.wl-btn {
  padding: 8px 16px;
  border-radius: 9px;
  border: 1px solid var(--border-strong);
  background: var(--bg-elev);
  color: var(--fg);
  font-size: 12px;
  cursor: pointer;
  text-decoration: none;
  transition: background var(--t), border-color var(--t), color var(--t), transform var(--t);
}
.wl-btn:hover:not(:disabled) { border-color: var(--accent); color: var(--accent); background: var(--bg-hover); }
.wl-btn:disabled { opacity: 0.42; cursor: default; }
.wl-btn.primary {
  background: var(--accent);
  border-color: var(--accent);
  color: var(--on-accent);
  font-weight: 650;
  box-shadow: 0 8px 18px -12px var(--accent);
}
.wl-btn.primary:hover:not(:disabled) {
  background: var(--accent-hover);
  border-color: var(--accent-hover);
  color: var(--on-accent);
}
.wl-btn.ghost { background: transparent; border-color: var(--border); color: var(--fg-dim); }
.wl-btn.small { padding: 5px 10px; font-size: 11.5px; }
.wl-actions .wl-btn.primary {
  min-height: 38px;
  padding: 9px 20px;
  font-size: 13px;
}
.wl-empty {
  padding: 14px;
  border: 1px dashed var(--border-strong);
  border-radius: 11px;
  background: var(--bg-elev);
}
.wl-empty b { color: var(--fg); font-size: 13px; }
.wl-empty p { margin: 6px 0 10px; color: var(--fg-dim); font-size: 12px; line-height: 1.7; }
.wl-empty-ops { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
.wl-pick-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; }
.wl-pick {
  display: flex; align-items: center; gap: 9px;
  padding: 10px 11px;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--bg-elev);
  color: var(--fg);
  text-align: left;
  cursor: pointer;
  transition: border-color var(--t), background var(--t);
}
.wl-pick:hover:not(:disabled) { border-color: var(--accent); background: var(--accent-fill); }
.wl-pick.on { border-color: var(--accent); background: var(--accent-soft); }
.wl-pick.off { opacity: 0.55; cursor: default; }
.wl-radio {
  width: 14px; height: 14px; border-radius: 50%; flex: none;
  border: 1.5px solid var(--border-strong);
  display: inline-block;
  position: relative;
}
.wl-pick.on .wl-radio { border-color: var(--accent); }
.wl-pick.on .wl-radio::after {
  content: ''; position: absolute; inset: 2px; border-radius: 50%;
  background: var(--accent);
}
.wl-pick-main { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 2px; }
.wl-pick-main b { font-size: 12.5px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.wl-pick-main small { font-size: 10.5px; color: var(--fg-faint); }
.wl-manage {
  display: grid;
  gap: 6px;
  border: 1px solid var(--border-faint);
  border-radius: 10px;
  padding: 8px 10px;
  background: var(--bg-elev);
}
.wl-manage-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 4px 0;
  font-size: 12px;
}
.wl-manage-name { display: flex; align-items: baseline; gap: 7px; }
.wl-manage-name b { color: var(--fg); }
.wl-manage-name small { font-size: 10.5px; color: var(--fg-faint); }
.wl-manage-name small.st-ready { color: var(--ok); }
.wl-switch-wrap { display: inline-flex; align-items: center; gap: 5px; color: var(--fg-dim); font-size: 11px; }
.wl-switch-wrap input { accent-color: var(--accent); }
.wl-optional {
  margin-top: 12px;
  border: 1px solid var(--border-faint);
  border-radius: 10px;
  padding: 8px 11px;
  background: var(--bg-elev);
  font-size: 11.5px;
  color: var(--fg-dim);
}
.wl-optional summary { cursor: pointer; color: var(--fg-muted); }
.wl-optional p { margin: 8px 0 2px; line-height: 1.7; }
.wl-optional a { color: var(--accent); }
.wl-foot-hint { margin: 8px 0 0; font-size: 11px; color: var(--fg-faint); text-align: right; }
.wl-ready-banner {
  display: flex; align-items: center; gap: 8px;
  padding: 9px 11px; border-radius: 10px;
  background: var(--bg-elev); border: 1px solid var(--border-faint);
  font-size: 12px; color: var(--fg-muted);
}
.wl-ready-banner b { color: var(--fg); }
.wl-examples { display: grid; gap: 6px; }
.wl-example {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr) auto auto;
  align-items: center;
  gap: 10px;
  padding: 7px 9px;
  border: 1px solid var(--border);
  border-radius: 9px;
  background: var(--bg-elev);
  color: var(--fg);
  text-align: left;
  cursor: pointer;
}
.wl-example {
  transition: border-color var(--t), background var(--t), transform var(--t);
}
.wl-example:hover:not(:disabled) {
  border-color: var(--accent);
  background: var(--accent-fill);
  transform: translateY(-1px);
}
.wl-example-ic {
  width: 28px;
  height: 28px;
  display: grid;
  place-items: center;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--bg-card);
  color: var(--accent);
}
.wl-example-main {
  display: flex;
  flex-direction: column;
  gap: 1px;
  min-width: 0;
}
.wl-example-main b { font-size: 12.5px; color: var(--fg); font-weight: 600; }
.wl-example-main span { font-size: 10.5px; color: var(--fg-dim); }
.wl-example small {
  font-size: 10.5px;
  color: var(--fg-faint);
  font-family: var(--mono);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  max-width: 220px;
}
.wl-example-go { color: var(--accent); font-size: 15px; font-weight: 600; }
.wl-example:hover:not(:disabled) .wl-example-go { color: var(--accent); }
.wl-more-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 8px;
  margin-top: 12px;
}
.wl-more-item {
  display: flex;
  align-items: flex-start;
  gap: 7px;
  padding: 8px 9px;
  border: 1px solid var(--border-faint);
  border-radius: 9px;
  background: var(--bg-elev);
  font-size: 10.5px;
  line-height: 1.5;
  color: var(--fg-dim);
}
.wl-more-item .ico { flex: none; margin-top: 2px; color: var(--accent); }
.wl-more-item b { display: block; color: var(--fg); font-size: 11px; font-weight: 550; }
.wl-pick .wl-app-ic { width: 24px; height: 24px; border-radius: 7px; }
.wl-ready-banner + .wl-tip { margin-top: 10px; }
@media (max-width: 900px) {
  .wl-winbar { gap: 10px; padding: 0 12px; }
  .wl-content { padding: 14px 16px 0; }
  .wl-actions { margin-left: -16px; margin-right: -16px; padding: 12px 16px 14px; }
  .wl-checks, .wl-more-grid { grid-template-columns: 1fr; }
  .wl-content.wl-content-setup { overflow-y: auto; }
  .wl-setup-card { height: auto; flex: 0 0 auto; }
  .wl-setup-grid { display: flex; flex-direction: column; overflow: visible; gap: 14px; }
  .wl-setup-main, .wl-setup-side { overflow: visible; }
  .wl-setup-side { padding-top: 2px; }
}
@media (max-width: 720px) {
  .wl-agents, .wl-pick-grid, .wl-pick-grid.wl-pick-grid-3 { grid-template-columns: 1fr; }
  .wl-prep-title small { display: none; }
  .wl-checkin-main small { white-space: normal; }
  .wl-example { grid-template-columns: auto minmax(0, 1fr) auto; }
  .wl-example small { display: none; }
  .wl-welcome h1 { font-size: 22px; }
  .wl-flow-step { width: auto; }
  .wl-flow-line { width: 14px; }
  .wl-btn.wl-welcome-cta { width: auto; max-width: none; min-width: 180px; }
}

/* ---- 2026-12-28 统一极简：全页工作台（去掉居中浮窗/重投影/发光） ---- */
.wl-stage { padding: 0; align-items: stretch; justify-content: flex-start; background: var(--bg); }
.wl-window {
  width: 100%; max-width: none; height: 100vh;
  border: 0; border-radius: 0; background: var(--bg); box-shadow: none;
}
.wl-winbar { height: 48px; padding: 0 28px; background: transparent; border-bottom: 1px solid var(--border-faint); }
.wl-mark { border: 0; background: transparent; }
.wl-content { padding: 24px 32px 0; }
.wl-card { width: 100%; max-width: 1160px; margin: 0 auto; }
.wl-setup-card { max-width: 1160px; width: 100%; margin: 0 auto; }
.wl-card h2 { font-size: 20px; font-weight: 600; }
.wl-welcome-card { align-items: flex-start; justify-content: flex-start; }
.wl-welcome { max-width: 600px; margin: 28px 0 0; padding: 0; text-align: left; }
.wl-hub { width: 44px; height: 44px; margin: 0 0 14px; border: 0; border-radius: 0; background: transparent; }
.wl-hub img { width: 40px; height: 40px; border-radius: 10px; }
.wl-welcome h1 { margin-bottom: 8px; font-size: 28px; font-weight: 600; }
.wl-welcome-sub { margin-bottom: 20px; font-size: 13px; }
.wl-flow-mini { justify-content: flex-start; margin: 0 0 24px; }
.wl-flow-step { width: auto; min-width: 84px; align-items: flex-start; gap: 6px; }
.wl-flow-ic { width: 34px; height: 34px; border: 1px solid var(--border-faint); border-radius: 8px; background: transparent; color: var(--fg-dim); }
.wl-flow-step b { font-size: 11.5px; font-weight: 400; color: var(--fg-dim); }
.wl-flow-line { width: 22px; margin-bottom: 18px; background: var(--border-faint); }
.wl-window .wl-btn { height: 32px; padding: 0 12px; border-radius: 7px; font-size: 12px; font-weight: 500; }
.wl-window .wl-btn.primary { background: var(--accent); border-color: var(--accent); color: var(--on-accent); }
.wl-window .wl-btn.ghost { border-color: transparent; background: transparent; color: var(--fg-dim); }
.wl-window .wl-btn.ghost:hover:not(:disabled) { background: var(--bg-hover); color: var(--fg); }
.wl-btn.wl-welcome-cta { min-width: 180px; height: 40px; padding: 0 18px; border-radius: 8px; box-shadow: none; font-size: 13px; }
.wl-btn.wl-welcome-cta:hover:not(:disabled) { transform: none; box-shadow: none; background: var(--accent-hover); }
.wl-check { background: transparent; border-color: var(--border-faint); border-radius: 8px; padding: 8px 10px; }
.wl-check-ic { width: 20px; height: 20px; border: 0; background: transparent; color: var(--fg-dim); }
.wl-pick { background: transparent; border-radius: 8px; }
.wl-pick.on { border-color: var(--accent-line); background: var(--accent-fill); box-shadow: none; }
.wl-agent { background: transparent; border-color: var(--border-faint); border-radius: 8px; }
.wl-example { background: transparent; border-color: var(--border-faint); border-radius: 8px; box-shadow: none; }
.wl-example:hover:not(:disabled) { background: var(--bg-hover); border-color: var(--border); }
.wl-example-ic { border: 0; background: transparent; color: var(--fg-dim); }
.wl-actions { background: var(--bg); border-top-color: var(--border-faint); box-shadow: none; }
.wl-more-item { background: transparent; border-color: var(--border-faint); border-radius: 8px; }
@media (max-width: 900px) {
  .wl-winbar { padding: 0 16px; }
  .wl-content { padding: 16px 16px 0; }
  .wl-actions { margin-left: -16px; margin-right: -16px; padding: 12px 16px 14px; }
}
@media (max-width: 720px) {
  .wl-stage { padding: 0; }
  .wl-window { height: 100vh; border-radius: 0; }
  .wl-content { padding: 14px 14px 0; }
  .wl-welcome { margin: 12px 0 0; }
  .wl-btn.wl-welcome-cta { max-width: none; }
}

/* ---- 第一屏：居中主视觉，占满宽度；匿名统计勾选随 CTA 一起 ---- */
.wl-welcome-card { align-items: center; justify-content: center; }
.wl-welcome { max-width: 640px; margin: 0 auto; padding: 0 0 5vh; text-align: center; }
.wl-hub { width: auto; height: auto; margin: 0 auto 18px; }
.wl-hub img { width: 60px; height: 60px; border-radius: 16px; }
.wl-flow-mini { justify-content: center; }
.wl-flow-step { align-items: center; }
.wl-brand-spacer { min-width: 1px; }
.wl-consent {
  display: inline-flex; align-items: flex-start; gap: 10px;
  max-width: 480px; margin: 28px auto 0; padding: 10px 14px;
  text-align: left; border: 1px solid var(--border-faint); border-radius: 10px;
  cursor: pointer; background: transparent;
}
.wl-consent:hover { border-color: var(--border); }
.wl-consent input { margin: 3px 0 0; accent-color: var(--accent); flex: none; }
.wl-consent-main b { display: block; font-size: 12.5px; font-weight: 600; color: var(--fg); }
.wl-consent-main small { display: block; margin-top: 3px; font-size: 11.5px; line-height: 1.55; color: var(--fg-dim); }
@media (max-width: 720px) {
  .wl-welcome { text-align: left; margin: 12px 0 0; padding: 0; }
  .wl-hub { margin: 0 0 14px; }
  .wl-hub img { width: 44px; height: 44px; border-radius: 12px; }
  .wl-flow-mini { justify-content: flex-start; }
  .wl-flow-step { align-items: flex-start; }
  .wl-consent { margin: 18px 0 0; max-width: 100%; }
}
</style>
