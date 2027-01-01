<template>
  <div class="page">
    <PageHeader icon="sliders" eyebrow="System · 设置"
                title="设置"
                :subtitle="view === 'diag' ? '环境、依赖与近 24 小时异常的一键体检。' : '语言、启动、隐私与接入；语音设备可选。'" />

    <!-- 诊断并入设置：同一页内切换，不再单独占侧栏 -->
    <div class="view-tabs" role="tablist" aria-label="设置视图">
      <button type="button" role="tab" class="view-tab" :class="{ on: view !== 'diag' }"
              :aria-selected="view !== 'diag'" @click="setView('')">设置</button>
      <button type="button" role="tab" class="view-tab" :class="{ on: view === 'diag' }"
              :aria-selected="view === 'diag'" @click="setView('diag')">诊断</button>
    </div>

    <Diag v-if="view === 'diag'" embedded />
    <template v-else>

    <!-- ===== 界面语言 ===== -->
    <section class="panel lang-panel">
      <div class="panel-head">
        <div class="ph-l">
          <span class="panel-title">界面语言</span>
          <span class="count">{{ locale === 'en-US' ? 'English' : '简体中文' }}</span>
        </div>
        <span class="panel-link" style="cursor: default">即时生效 · 跟随系统</span>
      </div>
      <div class="panel-body lang-row">
        <button type="button" class="lang-btn" :class="{ on: locale === 'zh-CN' }"
                @click="setLocale('zh-CN')">简体中文</button>
        <button type="button" class="lang-btn" :class="{ on: locale === 'en-US' }"
                @click="setLocale('en-US')">English</button>
      </div>
    </section>

    <!-- ===== 启动选项(可选, 默认关闭): 开机自启/后台守护都由用户开关 ===== -->
    <section class="panel boot-panel">
      <div class="panel-head">
        <div class="ph-l">
          <span class="panel-title">启动选项</span>
          <span class="count">{{ autoOn ? '已开启' : '已关闭' }}</span>
        </div>
        <span class="panel-link" style="cursor: default">可选 · 随时可关</span>
      </div>
      <div class="panel-body boot-row">
        <div class="boot-text">
          <b>开机自动启动 BotCabin</b>
          <p>随 Windows 静默启动到托盘，签到与周期任务在后台跑；随时可关。</p>
        </div>
        <button type="button" class="set-switch" role="switch"
                :aria-checked="autoOn" :aria-label="'开机自动启动 BotCabin'"
                :disabled="!!ops.auto" @click="doAuto(!autoOn)">
          <span class="set-knob" aria-hidden="true"></span>
        </button>
      </div>
      <div class="panel-body boot-row">
        <div class="boot-text">
          <b>关闭窗口后驻留托盘</b>
          <p>点 × 只是缩到托盘，签到与周期任务继续在后台跑；托盘右键「退出」才完全退出。</p>
        </div>
        <button type="button" class="set-switch" role="switch"
                :aria-checked="trayOn" aria-label="关闭窗口后驻留托盘"
                :disabled="!!ops.tray" @click="doTray(!trayOn)">
          <span class="set-knob" aria-hidden="true"></span>
        </button>
      </div>
    </section>

    <!-- ===== 接入向导（默认折叠，避免设置首屏被长步骤占满） ===== -->
    <details class="panel wizard">
      <summary class="panel-head">
        <span class="ph-l">
          <span class="panel-title">接入向导</span>
          <span class="count">{{ doneSteps }}/{{ needSteps }}</span>
        </span>
        <span class="panel-link">按你的入口走，每步 1 分钟内</span>
      </summary>
      <div class="panel-body">

        <!-- 入口二选一: 产品不绑定任何硬件。默认是插排本身(控制台/MCP),
             小智语音是可选的外部入口 —— 2026-12-13 架构归位 -->
        <div class="mode-tabs">
          <button class="mode-tab" :class="{ on: mode === 'local' }"
                  @click="setMode('local')">
            <b>控制台 / MCP</b><small>默认 · 不需要额外硬件</small>
          </button>
          <button class="mode-tab" :class="{ on: mode === 'xiaozhi' }"
                  @click="setMode('xiaozhi')">
            <b>接入小智设备</b><small>可选语音入口 · 需要配对</small>
          </button>
        </div>

        <!-- ========== 分支 A: 小智语音 ========== -->
        <template v-if="mode === 'xiaozhi'">
          <div class="step" :class="{ done: st.relay_connected }">
            <div class="step-no">{{ st.relay_connected ? '✓' : '1' }}</div>
            <div class="step-body">
              <div class="step-title">启动语音服务
                <span class="step-state" :class="st.relay_connected ? 'ok' : 'todo'">
                  {{ st.relay_connected ? '已连接小智云端' : '未运行' }}</span>
              </div>
              <div class="step-desc">
                语音服务在后台常驻，负责把小智设备的语音指令转发给执行体。
                开机自启统一在页面顶部「启动选项」里单独开关。
              </div>
              <div v-if="!st.relay_connected" class="step-actions">
                <button class="btn-p" @click="doStart" :disabled="ops.start">
                  {{ ops.start ? '启动中…' : '▶ 启动语音入口' }}</button>
              </div>
            </div>
          </div>

          <div class="step" :class="{ done: paired }">
            <div class="step-no">{{ paired ? '✓' : '2' }}</div>
            <div class="step-body">
              <div class="step-title">配对小智设备
                <span class="step-state" :class="paired ? 'ok' : 'todo'">
                  {{ paired ? '已配对' : '未配对' }}</span>
              </div>
              <div id="pair-code-desc" class="step-desc">
                对小智音箱说「<b>配对</b>」→ 它会播报 6 位数字 → 填到下面。
                配对信息只保存在本机，不经过任何聊天窗口。
              </div>
              <div v-if="!paired" class="step-actions">
                <input v-model="pairCode" class="pair-input" maxlength="6"
                       aria-label="6 位配对码" aria-describedby="pair-code-desc"
                       placeholder="6 位配对码" inputmode="numeric" />
                <button class="btn-p" @click="doPair" :disabled="ops.pair || pairCode.length !== 6">
                  {{ ops.pair ? '配对中…' : '配对' }}</button>
              </div>
              <div v-if="pairMsg" class="pair-msg" :class="pairOk ? 'ok' : 'bad'">{{ pairMsg }}</div>
            </div>
          </div>
        </template>

        <!-- ========== 分支 B: 不用设备 ========== -->
        <template v-else>
          <div class="step done">
            <div class="step-no">✓</div>
            <div class="step-body">
              <div class="step-title">直接用控制台
                <span class="step-state ok">已就绪</span>
              </div>
              <div class="step-desc">
                这个控制台本身就是入口：在「首页」输入框直接发任务，进度与结果都在
                <router-link to="/tasks">任务中心</router-link>。不需要配对，也不需要额外启动服务。
              </div>
              <div class="step-actions">
                <button class="btn-p" @click="$router.push('/home')">去派发任务</button>
              </div>
            </div>
          </div>

          <div class="step" :class="{ done: !!st.endpoint || mcpCopied }">
            <div class="step-no">{{ (st.endpoint || mcpCopied) ? '✓' : '2' }}</div>
            <div class="step-body">
              <div class="step-title">接入其它入口（可选）
                <span class="step-state todo">二选一或都接</span>
              </div>
              <div class="step-desc">
                让任意 MCP 客户端（IDE 或其它 Agent）直接使用本机执行体：
              </div>
              <div class="cmd-row">
                <code class="cmd">{{ mcpCmd }}</code>
                <button class="btn-p" @click="copyMcp">{{ mcpCopied ? '已复制' : '复制' }}</button>
              </div>
              <div class="step-desc cmd-hint">
                把上面的启动命令配置到 MCP 客户端即可，可派发任务、继续追问、查看状态和停止任务。
              </div>
              <div id="ep-input-desc" class="step-desc ep-sep">
                或者填写自建后台的接入地址（以 wss:// 开头，或直接填写访问密钥）：
              </div>
              <div class="step-actions">
                <input v-model="epInput" class="ep-input" aria-describedby="ep-input-desc ep-msg"
                       placeholder="wss://… 或访问密钥" />
                <button class="btn-p" @click="doSaveEp" :disabled="ops.ep || !epInput.trim()">
                  {{ ops.ep ? '测试中…' : '保存并测试' }}</button>
              </div>
              <div v-if="epMsg" id="ep-msg" class="pair-msg" :class="epOk ? 'ok' : 'bad'" role="status">{{ epMsg }}</div>
            </div>
          </div>
        </template>

        <!-- ========== 公共步骤: 检测执行体 ========== -->
        <div class="step" :class="{ done: agentReady }">
          <div class="step-no">{{ agentReady ? '✓' : '3' }}</div>
          <div class="step-body">
            <div class="step-title">检测执行体(AI 应用)
              <span class="step-state" :class="agentReady ? 'ok' : 'todo'">
                {{ agentReady ? `已装 ${agentReady} 个` : '待检测' }}</span>
            </div>
            <div class="step-desc">
              桥直接驱动<b>你自己装的</b> AI 应用(WorkBuddy / Trae / 豆包 / 豆包工作 / QwenWork / CodeBuddy /
              DeepSeek Harness / OpenCode)，用你自己的登录账号，本桥不保存任何账号密码。
              <b>首次使用需在应用内登录一次</b>(桥不会代登录);登录后回到执行体页刷新。
              <router-link to="/agents">去执行体页查看 →</router-link>
            </div>
            <div v-if="discovered" class="step-desc">
              本机另发现 <b>{{ discovered }}</b> 个未识别的 AI 应用 →
              <router-link to="/plugins">去高级接入导入 →</router-link>
            </div>
            <div class="step-actions" v-if="!agentReady">
              <button class="btn-p" @click="$router.push('/agents')">去执行体页检测</button>
            </div>
          </div>
        </div>

        <!-- ========== 公共步骤: 发首任务 ========== -->
        <div class="step" :class="{ done: hasTasks }">
          <div class="step-no">{{ hasTasks ? '✓' : '4' }}</div>
          <div class="step-body">
            <div class="step-title">发第一个任务
              <span class="step-state todo">2 分钟</span>
            </div>
            <div class="step-desc">
              {{ mode === 'xiaozhi'
                ? '对小智说「帮我算一下 7+5」或直接在首页输入框打字下发。'
                : '在首页直接输入一句话下发，例如「用 WorkBuddy 算一下 7+5」。' }}
              执行结果会显示在 <router-link to="/tasks">任务中心</router-link>。
            </div>
            <div class="step-actions">
              <button class="btn-p" @click="$router.push('/home')">去首页发任务</button>
            </div>
          </div>
        </div>
      </div>
    </details>

    <!-- ===== 首次使用与帮助(beta.2) ===== -->
    <section class="panel first-help">
      <div class="panel-body first-help-body">
        <div>
          <b>第一次使用 / 想重新看引导</b>
          <p>重新检查本机环境与 AI 应用，或查看帮助。</p>
        </div>
        <div class="first-help-ops">
          <button class="btn-p" :disabled="ops.rerun" title="重新运行新手引导"
                  @click="doRerun">
            {{ ops.rerun ? '准备中…' : '重跑引导' }}</button>
          <router-link to="/help" class="fh-link">帮助与反馈 →</router-link>
        </div>
      </div>
    </section>

    <!-- ===== 高级状态（默认折叠） ===== -->
    <details class="panel adv">
      <summary class="panel-head">
        <span class="ph-l">
          <span class="panel-title">本机接入状态</span>
        </span>
        <span class="panel-link">只读状态 · 自检</span>
      </summary>
      <div class="panel-body">
        <div class="kv"><span>当前接入地址</span><code>{{ st.endpoint || '未配置（控制台 / MCP 入口不受影响）' }}</code></div>
        <div class="kv"><span>账号服务</span><code>{{ st.store_server || '—' }}</code></div>
        <div class="kv"><span>服务登录状态</span><span>{{ st.has_store_token ? '已保存' : '未保存' }}</span></div>
        <div class="adv-actions">
          <button class="btn-p" @click="doVerify" :disabled="ops.verify">
            {{ ops.verify ? '自检中…' : '安装自检' }}</button>
          <span v-if="verifyMsg" class="pair-msg" :class="verifyOk ? 'ok' : 'bad'">
            {{ verifyMsg }}</span>
        </div>
        <div v-if="verifyChecks.length" class="verify-list">
          <div v-for="c in verifyChecks" :key="c.name" class="verify-row">
            <span class="verify-badge" :class="c.level.toLowerCase()">{{ c.level }}</span>
            <span class="verify-name">{{ c.name }}</span>
            <span class="verify-detail">{{ c.detail }}</span>
          </div>
        </div>
      </div>
    </details>

    <!-- ===== 隐私与匿名统计: 默认仅本地；开启后只发送白名单脱敏事件 ===== -->
    <section class="panel boot-panel">
      <div class="panel-head">
        <div class="ph-l">
          <span class="panel-title">隐私与匿名统计</span>
          <span class="count">{{ ledger.total || 0 }} 条本地失败记录</span>
        </div>
        <span class="panel-link" style="cursor: default">默认关闭 · 不含任务正文</span>
      </div>
      <div class="panel-body boot-row">
        <div class="boot-text">
          <b>匿名产品改进统计（行为事件 + 失败错误码）</b>
          <p>只发送页面访问、模型选择、任务动作等枚举/分桶事件与错误码；不含提示词、路径、令牌。</p>
          <details class="more-detail">
            <summary>详情</summary>
            <p>
              默认关闭，不发送任何数据；开启后每 5 分钟批量发送到官网统计端点（不记录原始 IP），
              关闭立即停止并清空待发送队列。失败记录只含错误码/阶段/耗时区间。
            </p>
          </details>
          <p v-if="ledgerError" class="pair-msg bad">{{ ledgerError }}</p>
        </div>
        <button type="button" class="set-switch" role="switch"
                :aria-checked="ledgerUpload" aria-label="匿名产品改进统计（当前仅本地）"
                :disabled="!!ops.ledger" @click="doLedgerUpload(!ledgerUpload)">
          <span class="set-knob" aria-hidden="true"></span>
        </button>
      </div>
      <div class="panel-body adv-actions">
        <button type="button" class="btn-p"
                :disabled="!!ops.ledger || !ledgerUpload || !((ledger.pending_upload || 0) + (ledger.semantic_pending_upload || 0))"
                title="立即同步待上报的匿名统计"
                @click="doFlushLedger">
          {{ ops.ledger === 'flush' ? '同步中…' : '立即同步' }}
        </button>
        <button type="button" class="btn-p" :disabled="!!ops.ledger || !(ledger.total)"
                title="清空保存在本机的失败记录"
                @click="doClearLedger">清空记录</button>
        <span class="panel-link" style="cursor: default">
          待上报 {{ (ledger.pending_upload || 0) + (ledger.semantic_pending_upload || 0) }} 条 · 记录保存在本机 data/failure_ledger.jsonl 与 data/client_events.jsonl
        </span>
      </div>
    </section>

    <!-- ===== 出站隐私防火墙(beta.5 B5-P1/P2/P7 实验底座，默认关闭) ===== -->
    <PrivacyFirewallPanel />

    <!-- ===== 软件更新(2026-12-14 Phase 2) ===== -->
    <UpdatePanel />

    <!-- ===== 远程接入(2026-12-14): 令牌主体 / 限额 / 审计(仅本机操作) ===== -->
    <RemoteAccessPanel />
    </template>
  </div>
</template>

<script setup>
// v3(2026-12-05): 双入口向导 —— 小智语音只是入口之一; 无设备用户走
// 控制台/MCP/手动接入点, 不再被"需要设备"挡住。
import { ref, computed, onMounted, onUnmounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import PageHeader from '../components/PageHeader.vue'
import UpdatePanel from '../components/UpdatePanel.vue'
import RemoteAccessPanel from '../components/RemoteAccessPanel.vue'
import PrivacyFirewallPanel from '../components/PrivacyFirewallPanel.vue'
import Diag from './Diag.vue'
import { api } from '../api.js'
import { locale, setLocale } from '../i18n.js'
import { agentPhase } from '../utils/agentStatus.js'
import { overview } from '../utils/overviewStore.js'
import { toast, showError, confirmAction } from '../feedback.js'
import { explainError, serverError } from '../utils/errors.js'

const router = useRouter()
const route = useRoute()
// 页内视图：'' = 设置，'diag' = 诊断（/diag 重定向到这里）
const view = computed(() => (String(route.query.view || '') === 'diag' ? 'diag' : ''))
function setView(v) {
  router.replace({ path: '/settings', query: v ? { view: v } : {} })
}
const st = ref({})
// 2026-12-13 架构归位: 插排本身(控制台/MCP)才是默认心智, 小智是**可选入口**。
// 以前默认 'xiaozhi' 且"已配对就自动落到小智", 让用户以为产品是小智配套工具。
const mode = ref('local')
const modeTouched = ref(false)
const pairCode = ref('')
const pairMsg = ref('')
const pairOk = ref(false)
const autoOn = ref(false)
// 关窗驻留托盘：桌面壳点 × 时读 data/shell_prefs.json（默认开启）
const trayOn = ref(true)
async function loadShellPrefs() {
  try {
    const r = await api.shellPrefs()
    if (r && r.ok !== false && r.prefs && typeof r.prefs.close_to_tray === 'boolean') {
      trayOn.value = r.prefs.close_to_tray
    }
  } catch { /* 读取失败保持默认，不影响其它设置 */ }
}
async function doTray(enabled) {
  if (ops.value.tray) return
  const previous = trayOn.value
  trayOn.value = enabled
  ops.value = { ...ops.value, tray: true }
  try {
    const r = await api.shellPrefsSet({ close_to_tray: enabled })
    if (r && r.ok === false) throw new Error(r.message || '设置没有生效')
    if (r && r.prefs && typeof r.prefs.close_to_tray === 'boolean') trayOn.value = r.prefs.close_to_tray
    toast(enabled ? '关窗后将驻留托盘' : '关窗后将直接退出', 'success')
  } catch (e) {
    trayOn.value = previous
    showError({ ...explainError(e, '驻留托盘设置失败'), retry: () => doTray(enabled) })
  } finally {
    const next = { ...ops.value }
    delete next.tray
    ops.value = next
  }
}
// beta.4 G3: 执行体/任务状态复用壳层唯一概览源，设置页不再自拉重接口
const agentReady = computed(() =>
  (overview.agents || []).filter(a => agentPhase(a) === 'ready').length)
const discovered = ref(0)
const hasTasks = computed(() => (overview.tasks || []).length > 0)
const mcpCopied = ref(false)
const epInput = ref('')
const epMsg = ref('')
const epOk = ref(false)
const verifyMsg = ref('')
const verifyOk = ref(false)
const verifyChecks = ref([])
const ledger = ref({})
const ledgerUpload = ref(false)
const ledgerError = ref('')
const ops = ref({})
let timer = null

const paired = computed(() => !!(st.value.has_config && st.value.endpoint))
const mcpCmd = computed(() =>
  st.value.mcp_server ? `python "${st.value.mcp_server}"` : 'python scripts/mcp_server.py')

const needSteps = computed(() => (mode.value === 'xiaozhi' ? 4 : 3))
const doneSteps = computed(() => {
  const agents = agentReady.value ? 1 : 0
  const task = hasTasks.value ? 1 : 0
  if (mode.value === 'xiaozhi') {
    return (st.value.relay_connected ? 1 : 0) + (paired.value ? 1 : 0) + agents + task
  }
  return 1 + agents + task
})

function setMode(m) {
  mode.value = m
  modeTouched.value = true
  try { localStorage.setItem('xzb-entry-mode', m) } catch {}
}

async function load() {
  try {
    st.value = await api.status()
  } catch { /* 保留旧值 */ }
  try {
    // 首次运行发现: 本机已安装、尚未接入的 AI 应用数(扫描缓存在服务端)
    const p = await api.plugins()
    discovered.value = (p.available || []).length
  } catch { /* 忽略 */ }
  // 开机自启真实状态(HKCU Run 键; 默认关闭, 由用户在「启动选项」开关)
  const a = st.value.autostart || {}
  autoOn.value = !!(a.console || a.relay)
  loadLedger()
  // 首次加载: 只认用户自己存过的选择; 没存过一律落在「控制台 / MCP」。
  // 不因为"已配对小智"就默认到小智分支 —— 已配对的用户想用语音, 点一下切过去即可。
  if (!modeTouched.value) {
    let saved = ''
    try { saved = localStorage.getItem('xzb-entry-mode') || '' } catch {}
    mode.value = saved === 'xiaozhi' ? 'xiaozhi' : 'local'
  }
}

// 周期刷新只拉轻量状态（daemon/autostart）；重数据由 App 唯一概览轮询或用户操作触发
async function refreshStatus() {
  try {
    st.value = await api.status()
    const a = st.value.autostart || {}
    autoOn.value = !!(a.console || a.relay)
  } catch { /* 保留旧值 */ }
}

async function doStart() {
  ops.value.start = true
  try {
    const r = await api.startDaemon()
    if (r && r.ok === false) {
      showError({
        ...serverError('启动失败', r.message || '语音服务没有启动', JSON.stringify(r, null, 2)),
        retry: () => doStart(),
      })
    } else {
      toast(r.message || '已启动', 'success')
    }
  } catch (e) {
    showError({
      ...explainError(e, '启动失败'),
      retry: () => doStart(),
    })
  } finally {
    ops.value.start = false
    setTimeout(() => load(), 2000)
  }
}

async function doRerun() {
  if (ops.value.rerun) return
  ops.value.rerun = true
  try {
    const r = await api.onboardingUpdate({ action: 'reset' })
    if (r && r.ok === false) throw new Error(r.message || '无法重置引导')
    router.push('/welcome')
  } catch (e) {
    showError({ ...explainError(e, '重新运行引导失败'), retry: doRerun })
  } finally {
    ops.value.rerun = false
  }
}

async function loadLedger() {
  try {
    const r = await api.failureLedger()
    const s = (r && r.summary) || {}
    ledger.value = s
    ledgerUpload.value = !!s.upload_enabled
    ledgerError.value = ''
  } catch (e) {
    ledgerError.value = explainError(e, '失败统计读取失败').message
  }
}

async function doLedgerUpload(enabled) {
  if (ops.value.ledger) return
  const previous = ledgerUpload.value
  ledgerUpload.value = enabled
  ops.value = { ...ops.value, ledger: true }
  try {
    const r = await api.failureLedgerPrefs(enabled)
    if (r && r.ok === false) throw new Error(r.message || '偏好没有保存')
    ledgerUpload.value = !!(r && r.anonymous_upload)
    toast(enabled
      ? '已开启匿名产品改进统计：仅发送白名单脱敏事件'
      : '已关闭匿名产品改进统计，待发送队列已清空', 'success')
    await loadLedger()
  } catch (e) {
    ledgerUpload.value = previous
    showError({
      ...explainError(e, '保存失败统计偏好失败'),
      retry: () => doLedgerUpload(enabled),
    })
  } finally {
    ops.value = { ...ops.value, ledger: false }
  }
}

async function doFlushLedger() {
  if (ops.value.ledger) return
  ops.value = { ...ops.value, ledger: 'flush' }
  try {
    const r = await api.failureLedgerFlush()
    if (r && r.ok === false) {
      showError({
        ...serverError('匿名失败统计同步失败',
                       (r.result && r.result.error) || r.message || '同步没有成功',
                       JSON.stringify(r, null, 2)),
        retry: () => doFlushLedger(),
      })
    } else {
      const sent = (r && r.result && r.result.sent) || 0
      toast(`已发送 ${sent} 条匿名统计事件`, 'success')
    }
    await loadLedger()
  } catch (e) {
    showError({ ...explainError(e, '匿名失败统计同步失败'),
                retry: () => doFlushLedger() })
  } finally {
    ops.value = { ...ops.value, ledger: false }
  }
}

async function doClearLedger() {
  if (ops.value.ledger) return
  const yes = await confirmAction({
    title: '清空本地失败记录',
    message: '删除本机保存的失败统计记录（只影响 BotCabin，不影响任何 AI 应用的数据）。',
    confirmLabel: '清空',
  })
  if (!yes) return
  ops.value = { ...ops.value, ledger: true }
  try {
    const r = await api.failureLedgerClear()
    if (r && r.ok === false) throw new Error(r.message || '清空没有生效')
    toast('本地失败记录已清空', 'success')
    await loadLedger()
  } catch (e) {
    showError({ ...explainError(e, '清空失败记录失败'),
                retry: () => doClearLedger() })
  } finally {
    ops.value = { ...ops.value, ledger: false }
  }
}

async function doAuto(enabled) {
  if (ops.value.auto) return
  const previous = autoOn.value
  autoOn.value = enabled
  ops.value = { ...ops.value, auto: true }
  try {
    const r = await api.autostart(enabled)
    if (r && r.ok === false) {
      autoOn.value = previous
      showError({
        ...serverError('自启设置失败', r.message || '设置没有生效', JSON.stringify(r, null, 2)),
        retry: () => doAuto(enabled),
      })
    } else {
      if (r && typeof r.enabled === 'boolean') autoOn.value = r.enabled
      toast(r?.message || (enabled ? '已设为开机自启' : '已关闭自启'), 'success')
    }
  } catch (e) {
    autoOn.value = previous
    showError({
      ...explainError(e, '自启设置失败'),
      retry: () => doAuto(enabled),
    })
  } finally {
    const next = { ...ops.value }
    delete next.auto
    ops.value = next
  }
}

async function doPair() {
  ops.value.pair = true
  pairMsg.value = '核销配对码中…'
  try {
    const r = await api.pair(pairCode.value)
    pairOk.value = !!r.ok
    pairMsg.value = r.ok
      ? '✓ 配对成功！语音服务已连接，对小智设备说话试试。'
      : '✗ ' + (r.message || '核销失败')
    if (r.ok) {
      pairCode.value = ''
      setTimeout(load, 1500)
    }
  } catch (e) {
    pairOk.value = false
    pairMsg.value = '✗ ' + explainError(e, '配对失败').message
  }
  ops.value.pair = false
}

async function copyMcp() {
  try {
    await navigator.clipboard.writeText(mcpCmd.value)
    mcpCopied.value = true
    toast('已复制 MCP 启动命令', 'success')
  } catch {
    mcpCopied.value = false
    toast('复制失败，请手动选中命令复制', 'warn', 5000)
  }
}

async function doSaveEp() {
  ops.value.ep = true
  epMsg.value = '保存并测试握手…'
  try {
    const r = await api.saveEndpoint(epInput.value.trim())
    epOk.value = !!r.ok
    epMsg.value = r.ok
      ? '✓ 接入点有效:' + (r.endpoint || '') + (r.relay_hint ? ' ' + r.relay_hint : '')
      : '✗ ' + (r.message || '测试未通过') + (r.relay_hint ? ' ' + r.relay_hint : '')
    if (r.ok) setTimeout(load, 1200)
  } catch (e) {
    epOk.value = false
    epMsg.value = '✗ ' + explainError(e, '接入点保存失败').message
  }
  ops.value.ep = false
}

async function doVerify() {
  ops.value.verify = true
  verifyMsg.value = '自检中…'
  try {
    const r = await api.installVerify()
    if (r && r.ok) {
      const s = r.summary || {}
      verifyOk.value = !s.fail
      verifyMsg.value = `PASS ${s.pass} / WARN ${s.warn} / FAIL ${s.fail}`
    } else {
      verifyOk.value = false
      verifyMsg.value = (r && r.message) || '自检失败'
    }
    verifyChecks.value = (r && r.checks) || []
  } catch (e) {
    verifyOk.value = false
    verifyMsg.value = explainError(e, '自检失败').message
    verifyChecks.value = []
  }
  ops.value.verify = false
}

onMounted(() => {
  try { epInput.value = '' } catch {}
  load()
  loadShellPrefs()
  timer = setInterval(() => { if (!document.hidden) refreshStatus() }, 60000)
})
onUnmounted(() => { if (timer) clearInterval(timer) })
</script>

<style scoped>
.wizard,
.adv,
.first-help {
  max-width: 780px;
}
.view-tabs { display: inline-flex; align-self: flex-start; gap: 2px; padding: 3px; margin-bottom: 12px; border: 1px solid var(--border-faint); border-radius: 10px; background: var(--bg-elev); }
.view-tab { border: 0; background: transparent; color: var(--fg-muted); font-size: 12.5px; padding: 5px 14px; border-radius: 8px; cursor: pointer; }
.view-tab:hover { color: var(--fg); background: var(--bg-hover); }
.view-tab.on { background: var(--bg-active); color: var(--fg); font-weight: 600; }
.more-detail { margin-top: 4px; }
.more-detail summary { cursor: pointer; font-size: 11.5px; color: var(--fg-dim); }
.more-detail[open] summary { margin-bottom: 4px; }
.more-detail p { margin: 0; font-size: 11.5px; line-height: 1.6; color: var(--fg-dim); }
.lang-panel { max-width: 780px; margin-bottom: 12px; }
.lang-row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.lang-btn {
  height: 30px;
  padding: 0 12px;
  border: 1px solid var(--border-faint);
  border-radius: 7px;
  background: transparent;
  color: var(--fg-muted);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
}
.lang-btn:hover { border-color: var(--border-strong); color: var(--fg); }
.lang-btn.on { border-color: var(--accent-line); background: var(--accent-soft); color: var(--accent); font-weight: 600; }
.first-help { margin-bottom: 14px; }
.first-help-body {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 14px;
  flex-wrap: wrap;
}
.first-help-body b { font-size: 12.5px; color: var(--fg); }
.first-help-body p { margin: 4px 0 0; font-size: 11.5px; color: var(--fg-dim); }
.first-help-ops { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
.fh-link { color: var(--accent); font-size: 11.5px; text-decoration: none; }
.fh-link:hover { text-decoration: underline; }
.kv {
  display: flex;
  align-items: baseline;
  gap: 10px;
  padding: 6px 0;
  font-size: 11.5px;
  border-bottom: 1px solid var(--border-faint);
}
.kv:last-of-type {
  border-bottom: 0;
}
.kv > span:first-child {
  flex: none;
  width: 72px;
  color: var(--fg-dim);
}
.kv > span:not(:first-child) {
  color: var(--fg-muted);
}
.kv code {
  font-family: var(--mono);
  font-size: 10.5px;
  color: var(--fg-muted);
  word-break: break-all;
}
.mode-tabs {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px;
  margin-bottom: 6px;
}
.mode-tab {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 3px;
  padding: 11px 14px;
  border-radius: 10px;
  border: 1px solid var(--border);
  background: var(--bg-elev);
  color: var(--fg-dim);
  cursor: pointer;
  text-align: left;
}
.mode-tab b {
  font-size: 13px;
  color: var(--fg);
  font-weight: 600;
}
.mode-tab small {
  font-size: 10.5px;
  color: var(--fg-faint);
}
.mode-tab.on {
  border-color: var(--border-strong);
  background: var(--bg-hover);
  box-shadow: inset 0 0 0 1px rgb(var(--ink) / 0.06);
}
.mode-tab.on small {
  color: var(--fg-dim);
}
.step {
  display: flex;
  gap: 14px;
  padding: 14px 0;
  border-bottom: 1px solid var(--border-faint);
}
.step:last-child {
  border-bottom: 0;
}
.step-no {
  flex: none;
  width: 28px;
  height: 28px;
  border-radius: 50%;
  border: 1px solid var(--border);
  display: flex;
  align-items: center;
  justify-content: center;
  font-family: var(--mono);
  font-size: 13px;
  color: var(--fg-muted);
}
.step.done .step-no {
  background: var(--ok-soft);
  border-color: var(--border);
  color: var(--ok);
}
.step-body {
  flex: 1;
  min-width: 0;
}
.step-title {
  font-size: 13.5px;
  color: var(--fg);
  display: flex;
  align-items: center;
  gap: 8px;
}
.step-state {
  font-size: 10px;
  font-family: var(--mono);
  padding: 1px 7px;
  border-radius: 99px;
  border: 1px solid var(--border-faint);
}
.step-state.ok {
  color: var(--ok);
  border-color: var(--border);
  background: var(--ok-soft);
}
.step-state.todo {
  color: var(--warn);
  border-color: var(--border);
}
.step-desc {
  margin-top: 5px;
  font-size: 11.5px;
  line-height: 1.7;
  color: var(--fg-dim);
}
.step-desc a {
  color: var(--fg);
  text-decoration: none;
}
.step-actions {
  margin-top: 9px;
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}
.btn-p {
  padding: 6px 14px;
  border-radius: 8px;
  font-size: 12px;
  background: var(--bg-elev);
  color: var(--fg);
  border: 1px solid var(--border-strong);
  cursor: pointer;
}
.btn-p:hover {
  background: var(--bg-hover);
}
.btn-p:disabled {
  opacity: 0.4;
  cursor: default;
}
.mini-check {
  display: flex;
  align-items: center;
  gap: 5px;
  font-size: 11px;
  color: var(--fg-dim);
  cursor: pointer;
}
.pair-input {
  width: 140px;
  padding: 6px 10px;
  border-radius: 8px;
  border: 1px solid var(--border);
  background: var(--bg-elev);
  color: var(--fg);
  font-family: var(--mono);
  font-size: 14px;
  letter-spacing: 3px;
  outline: none;
}
.pair-input:focus {
  border-color: var(--border-strong);
}
.ep-input {
  flex: 1;
  min-width: 260px;
  padding: 6px 10px;
  border-radius: 8px;
  border: 1px solid var(--border);
  background: var(--bg-elev);
  color: var(--fg);
  font-family: var(--mono);
  font-size: 11.5px;
  outline: none;
}
.ep-input:focus {
  border-color: var(--border-strong);
}
.cmd-row {
  margin-top: 8px;
  display: flex;
  align-items: center;
  gap: 10px;
}
.cmd {
  flex: 1;
  min-width: 0;
  padding: 7px 10px;
  border-radius: 8px;
  background: rgb(var(--ink) / 0.05);
  border: 1px solid var(--border-faint);
  font-family: var(--mono);
  font-size: 11px;
  color: var(--fg);
  overflow-x: auto;
  white-space: nowrap;
}
.cmd-hint {
  color: var(--fg-faint);
}
.ep-sep {
  margin-top: 12px;
}
.pair-msg {
  margin-top: 8px;
  font-size: 11.5px;
  line-height: 1.6;
}
.pair-msg.ok { color: var(--ok); }
.pair-msg.bad { color: var(--bad); }
.adv-actions {
  margin-top: 10px;
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.adv-actions .btn-p { white-space: nowrap; }
.adv-actions .panel-link {
  flex: 1 1 100%;
  line-height: 1.6;
  white-space: normal;
}
.verify-list {
  margin-top: 10px;
  border-top: 1px solid var(--border-faint);
  padding-top: 8px;
  display: flex;
  flex-direction: column;
  gap: 5px;
}
.verify-row {
  display: flex;
  align-items: baseline;
  gap: 8px;
  font-size: 11px;
  color: var(--fg-dim);
}
.verify-badge {
  flex: none;
  font-family: var(--mono);
  font-size: 9px;
  padding: 1px 6px;
  border-radius: 4px;
  border: 1px solid var(--border-faint);
}
.verify-badge.pass { color: var(--ok); border-color: var(--border); }
.verify-badge.warn { color: var(--warn); border-color: var(--border); }
.verify-badge.fail { color: var(--bad); border-color: var(--border); }
.verify-name { flex: none; color: var(--fg); }
.verify-detail {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-family: var(--mono);
  font-size: 10px;
  color: var(--fg-faint);
}
.boot-panel { max-width: 780px; }
.boot-row {
  display: flex;
  align-items: center;
  gap: 18px;
}
.boot-text { flex: 1; min-width: 0; }
.boot-text b { font-size: 12.5px; color: var(--fg); }
.boot-text p {
  margin: 5px 0 0;
  font-size: 11.5px;
  line-height: 1.65;
  color: var(--fg-dim);
}
.set-switch {
  position: relative;
  flex: none;
  width: 44px;
  height: 24px;
  border-radius: 99px;
  border: 1px solid var(--border-strong);
  background: var(--bg-elev);
  cursor: pointer;
  padding: 0;
  transition: var(--t);
}
.set-switch .set-knob {
  position: absolute;
  top: 2px;
  left: 2px;
  width: 18px;
  height: 18px;
  border-radius: 50%;
  background: var(--fg-dim);
  transition: transform .18s ease, background .18s ease;
}
.set-switch[aria-checked="true"] {
  background: var(--accent-fill);
  border-color: var(--accent-line);
}
.set-switch[aria-checked="true"] .set-knob {
  transform: translateX(20px);
  background: var(--accent);
}
.set-switch:disabled { opacity: .5; cursor: default; }
.wizard > summary, .adv > summary { cursor: pointer; list-style: none; }
.wizard > summary::-webkit-details-marker, .adv > summary::-webkit-details-marker { display: none; }
.wizard > summary .panel-link::after, .adv > summary .panel-link::after { content: " ▸"; }
.wizard[open] > summary .panel-link::after, .adv[open] > summary .panel-link::after { content: " ▾"; }
</style>
