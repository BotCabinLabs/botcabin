<template>
  <div class="page">
    <PageHeader icon="sliders" eyebrow="System · 设置"
                title="设置"
                subtitle="默认直接用控制台 / MCP 入口；需要语音时再接入小智设备（可选）。" />

    <!-- ===== 接入向导 ===== -->
    <section class="panel wizard">
      <div class="panel-head">
        <div class="ph-l">
          <span class="panel-title">接入向导</span>
          <span class="count">{{ doneSteps }}/{{ needSteps }}</span>
        </div>
        <span class="panel-link" style="cursor: default">按你的入口走，每步 1 分钟内</span>
      </div>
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
              <div class="step-title">启动语音守护
                <span class="step-state" :class="st.relay_connected ? 'ok' : 'todo'">
                  {{ st.relay_connected ? '已连接小智云端' : '未运行' }}</span>
              </div>
              <div class="step-desc">守护是常驻后台，负责把小智设备的语音指令转发给执行体。</div>
              <div v-if="!st.relay_connected" class="step-actions">
                <button class="btn-p" @click="doStart" :disabled="ops.start">
                  {{ ops.start ? '启动中…' : '▶ 启动语音入口' }}</button>
                <label class="mini-check">
                  <input type="checkbox" :checked="autoOn" @change="doAuto($event.target.checked)" />
                  同时设为开机自启
                </label>
              </div>
              <div v-else class="step-actions">
                <label class="mini-check">
                  <input type="checkbox" :checked="autoOn" @change="doAuto($event.target.checked)" />
                  开机自启
                </label>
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
              <div class="step-desc">
                对小智音箱说「<b>配对</b>」→ 它会播报 6 位数字 → 填到下面。
                令牌只存本机，不经过任何聊天窗口。
              </div>
              <div v-if="!paired" class="step-actions">
                <input v-model="pairCode" class="pair-input" maxlength="6"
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
                这个网页本身就是入口：在「首页」输入框选执行体发任务，进度与结果都在
                <router-link to="/tasks">任务中心</router-link>。无需配对、无需启动守护。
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
                让任意 MCP 客户端（IDE / 其它 Agent）直接调动本机执行体：
              </div>
              <div class="cmd-row">
                <code class="cmd">{{ mcpCmd }}</code>
                <button class="btn-p" @click="copyMcp">{{ mcpCopied ? '已复制' : '复制' }}</button>
              </div>
              <div class="step-desc cmd-hint">
                作为 stdio MCP server 配进客户端即可，tools: agent_deliver /
                agent_follow_up / agent_status / agent_stop / agent_list。
              </div>
              <div class="step-desc ep-sep">
                或者填一个 MCP 接入点（wss://… 或纯 token；有自己的后台/局域网
                xiaozhi-esp32-server 时用 ws://IP:端口）：
              </div>
              <div class="step-actions">
                <input v-model="epInput" class="ep-input"
                       placeholder="wss://… 或 ws://192.168.x.x:8890 或纯 token" />
                <button class="btn-p" @click="doSaveEp" :disabled="ops.ep || !epInput.trim()">
                  {{ ops.ep ? '测试中…' : '保存并测试' }}</button>
              </div>
              <div v-if="epMsg" class="pair-msg" :class="epOk ? 'ok' : 'bad'">{{ epMsg }}</div>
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
              桥直接驱动<b>你自己装的</b> AI 应用(WorkBuddy / Trae / 豆包 / QwenWork / CodeBuddy),
              用你自己的登录账号,本桥不保存任何账号密码。
              <b>首次使用需在应用内登录一次</b>(桥不会代登录);登录后回到执行体页刷新。
              <router-link to="/agents">去执行体页查看 →</router-link>
            </div>
            <div v-if="discovered" class="step-desc">
              本机另发现 <b>{{ discovered }}</b> 个已安装、可一键接入的 AI 应用 →
              <router-link to="/plugins">去插件中心导入 →</router-link>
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
                ? '对小智说「帮我算一下 7+5」或直接在任务中心打字下发。'
                : '在任务中心直接打字下发，例如「用 WorkBuddy 算一下 7+5」。' }}
              执行结果会显示在 <router-link to="/tasks">任务中心</router-link>。
            </div>
            <div class="step-actions">
              <button class="btn-p" @click="$router.push('/tasks')">去任务中心</button>
            </div>
          </div>
        </div>
      </div>
    </section>

    <!-- ===== 高级状态 ===== -->
    <section class="panel adv">
      <div class="panel-head">
        <div class="ph-l">
          <span class="panel-title">接入点详情</span>
        </div>
        <span class="panel-link" style="cursor: default">/api/status</span>
      </div>
      <div class="panel-body">
        <div class="kv"><span>接入端点</span><code>{{ st.endpoint || '未配置(控制台/MCP 入口不受影响)' }}</code></div>
        <div class="kv"><span>商店服务</span><code>{{ st.store_server || '—' }}</code></div>
        <div class="kv"><span>商店令牌</span><span>{{ st.has_store_token ? '已保存' : '未保存' }}</span></div>
        <div class="kv"><span>开机自启</span><span>{{ autoOn ? '已开启' : '未开启' }}</span></div>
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
    </section>

    <!-- ===== 软件更新(2026-12-14 Phase 2) ===== -->
    <UpdatePanel />

    <!-- ===== 远程接入(2026-12-14): 令牌主体 / 限额 / 审计(仅本机操作) ===== -->
    <RemoteAccessPanel />
  </div>
</template>

<script setup>
// v3(2026-12-05): 双入口向导 —— 小智语音只是入口之一; 无设备用户走
// 控制台/MCP/手动接入点, 不再被"需要设备"挡住。
import { ref, computed, onMounted, onUnmounted } from 'vue'
import PageHeader from '../components/PageHeader.vue'
import UpdatePanel from '../components/UpdatePanel.vue'
import RemoteAccessPanel from '../components/RemoteAccessPanel.vue'
import { api } from '../api.js'
import { toast, showError } from '../feedback.js'
import { explainError, serverError } from '../utils/errors.js'

const st = ref({})
// 2026-12-13 架构归位: 插排本身(控制台/MCP)才是默认心智, 小智是**可选入口**。
// 以前默认 'xiaozhi' 且"已配对就自动落到小智", 让用户以为产品是小智配套工具。
const mode = ref('local')
const modeTouched = ref(false)
const pairCode = ref('')
const pairMsg = ref('')
const pairOk = ref(false)
const autoOn = ref(false)
const agentReady = ref(0)
const discovered = ref(0)
const hasTasks = ref(false)
const mcpCopied = ref(false)
const epInput = ref('')
const epMsg = ref('')
const epOk = ref(false)
const verifyMsg = ref('')
const verifyOk = ref(false)
const verifyChecks = ref([])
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
    const d = await api.agentsOverview()
    const arr = Array.isArray(d.agents) ? d.agents : Object.values(d.agents || {})
    // status 是对象: 只有 running/cdp/usable 为真才算"检测到可用执行体"
    agentReady.value = arr.filter(a => {
      const s = a && a.status
      return !!s && typeof s === 'object'
        && !!(s.running || s.cdp || s.usable)
    }).length
  } catch { /* 忽略 */ }
  try {
    // 轻量: 会话台账有记录即说明发过任务(不必拉全量任务列表)
    const s = await api.sessions({ limit: 1 })
    hasTasks.value = (s.sessions || []).length > 0
  } catch { /* 忽略 */ }
  try {
    // 首次运行发现: 本机已安装、尚未接入的 AI 应用数(扫描缓存在服务端)
    const p = await api.plugins()
    discovered.value = (p.available || []).length
  } catch { /* 忽略 */ }
  // 开机自启真实状态(安装器默认已开; 设置页如实显示)
  const a = st.value.autostart || {}
  autoOn.value = !!(a.console || a.relay)
  // 首次加载: 只认用户自己存过的选择; 没存过一律落在「控制台 / MCP」。
  // 不因为"已配对小智"就默认到小智分支 —— 已配对的用户想用语音, 点一下切过去即可。
  if (!modeTouched.value) {
    let saved = ''
    try { saved = localStorage.getItem('xzb-entry-mode') || '' } catch {}
    mode.value = saved === 'xiaozhi' ? 'xiaozhi' : 'local'
  }
}

async function doStart() {
  ops.value.start = true
  try {
    const r = await api.startDaemon()
    if (r && r.ok === false) {
      showError({
        ...serverError('启动失败', r.message || '守护没有启动', JSON.stringify(r, null, 2)),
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

async function doAuto(enabled) {
  const previous = autoOn.value
  autoOn.value = enabled
  try {
    const r = await api.autostart(enabled)
    if (r && r.ok === false) {
      autoOn.value = previous
      showError({
        ...serverError('自启设置失败', r.message || '设置没有生效', JSON.stringify(r, null, 2)),
        retry: () => doAuto(enabled),
      })
    } else {
      toast(r.message || (enabled ? '已设为开机自启' : '已关闭自启'), 'success')
    }
  } catch (e) {
    autoOn.value = previous
    showError({
      ...explainError(e, '自启设置失败'),
      retry: () => doAuto(enabled),
    })
  }
}

async function doPair() {
  ops.value.pair = true
  pairMsg.value = '核销配对码中…'
  try {
    const r = await api.pair(pairCode.value)
    pairOk.value = !!r.ok
    pairMsg.value = r.ok
      ? '✓ 配对成功!守护已按隧道模式连接小智语音入口,对设备说话试试。'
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
  timer = setInterval(() => { if (!document.hidden) load() }, 8000)
})
onUnmounted(() => { if (timer) clearInterval(timer) })
</script>

<style scoped>
.wizard,
.adv {
  max-width: 780px;
}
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
</style>
