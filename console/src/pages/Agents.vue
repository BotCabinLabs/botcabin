<template>
  <div class="page">
    <PageHeader icon="bot" eyebrow="Operations · 执行体" title="执行体" subtitle="本机已注册的 AI 执行体：启停、登录态与 CDP 通道集中查看。" />

    <div class="agent-toolbar">
      <button @click="load()" class="tool-refresh">↻ 刷新</button>
      <span v-if="updated" class="tool-meta">更新于 {{ updated }}</span>
      <div class="tool-stats">
        <!-- 加载中显示「—」而不是 0: 否则首屏会让人以为一个执行体都没有 -->
        <span><b>{{ loading ? '—' : nRun }}</b> 运行</span>
        <span><b>{{ loading ? '—' : agents.length }}</b> 注册</span>
        <span v-if="!loading">默认 <b>{{ defName }}</b></span>
      </div>
    </div>

    <details class="login-tip">
      <summary>首次接入 / 登录说明</summary>
      <p>
        第一次使用：点卡片里的「启动 / 打开」把应用打开 → 在应用内登录你自己的账号
        （BotCabin 不会代为登录，也不保存账号密码）→ 回到本页刷新。
        任务失败时先看错误提示：登录墙、模型失效、额度不足都有对应指引。
      </p>
    </details>

    <!-- 首次配置发现(2026-12-14): 本机到底装没装、装在哪, 一眼看到 -->
    <details class="discovery" open>
      <summary>
        本机安装发现
        <span class="disc-count">{{ Object.keys(discovery).length }}/{{ KNOWN.length }} 已找到</span>
        <button type="button" class="disc-rescan" :disabled="discBusy"
                @click.stop.prevent="loadDiscovery">
          {{ discBusy ? '扫描中…' : '重新扫描' }}
        </button>
      </summary>
      <div class="disc-grid">
        <div v-for="[id, name] in KNOWN" :key="id" class="disc-row"
             :class="discovery[id] ? 'found' : 'missing'">
          <span class="disc-dot"></span>
          <span class="disc-name">{{ name }}</span>
          <b>{{ discovery[id] ? '已找到' : '未找到' }}</b>
          <small :title="discovery[id]?.exe || ''">
            {{ discovery[id] ? maskPaths(discovery[id].exe) : '注册表和常见目录都没找到' }}
          </small>
        </div>
      </div>
      <p class="disc-note">只读扫描注册表与常见安装目录，不会启动或登录任何客户端。</p>
    </details>

    <div v-if="loading" class="glass p-5"><SkeletonBlock :rows="6" /></div>
    <div v-else-if="error" class="glass p-5">
      <InlineNotice type="error" title="无法加载执行体" :message="error"
                    action-text="重试" @action="load" />
    </div>
    <div v-else-if="!agents.length" class="glass p-5">
      <div class="empty">
        <b>没有发现可用的执行体</b>
        <p>先安装并登录 WorkBuddy、Trae、CodeBuddy、QwenWork 或豆包，再回来刷新。</p>
        <button class="tool-refresh" @click="load()">重新扫描</button>
      </div>
    </div>
    <div v-else class="agent-grid">
      <article v-for="a in agents" :key="a.name" class="agent-card">
        <header class="agent-head">
          <span class="dot" :class="a.status?.running ? 'g' : (a.enabled ? 'y' : 'gy')"></span>
          <div class="agent-name">
            <b>{{ labelFor(a) }}</b>
            <small>{{ a.driver }}</small>
          </div>
          <span v-if="a.default" class="default-pill">默认</span>
          <label class="route-toggle">
            <input type="checkbox" :checked="a.enabled"
                   @change="doEnabled(a.name, $event.target.checked)" /> 参与路由
          </label>
        </header>

        <div class="agent-state">
          <span class="state-pill" :class="a.status?.running ? 'on' : 'off'">进程 {{ a.status?.running ? '✓' : '✗' }}</span>
          <span class="state-pill" :class="a.status?.cdp ? 'on' : 'off'">CDP {{ a.status?.cdp ? '✓' : '✗' }}</span>
          <span class="state-pill" :class="a.status?.visible ? 'on' : 'off'">可见 {{ a.status?.visible ? '✓' : '✗' }}</span>
          <span v-if="a.busy" class="busy-pill">● 执行中</span>
        </div>

        <p class="agent-desc">{{ a.description || '—' }}</p>

        <div v-if="a.latest_task" class="recent">
          <div class="recent-head"><span>最近任务</span><span>{{ relTime(a.latest_task.ts) }}</span></div>
          <div class="recent-prompt" :title="prettyText(a.latest_task.prompt)">{{ prettyText(a.latest_task.prompt) }}</div>
          <div class="recent-result">
            <span class="dot" :class="dotSm(a.latest_task.status)"></span>
            <span :title="prettyText(a.latest_task.reply)">{{ prettyText(a.latest_task.reply) || statusLabel(a.latest_task.status) }}</span>
          </div>
        </div>
        <div v-else class="recent recent-empty">
          <span>暂无任务记录</span>
          <small v-if="a.status?.running">若应用停在登录页，请先在应用内登录</small>
        </div>

        <details v-if="hasDetails(a)" class="agent-details">
          <summary>详情 · 模型 / 健康 / 本机会话</summary>
          <div v-if="a.model_prefix" class="detail-line">模型档 <b>{{ a.model_prefix }}</b></div>
          <div v-if="a.limits" class="detail-line" :title="a.limits.note || ''">
            输入上限 <b>{{ limitText(a.limits) }}</b>
          </div>
          <div v-if="(a.models || []).length" class="mini-chips">
            <span v-for="m in (a.models || []).slice(0, 6)" :key="m" class="mini-chip">{{ m }}</span>
          </div>
          <div class="mini-chips">
            <span v-if="a.health" class="mini-chip" :class="a.health.ok ? 'ok' : 'bad'">
              健康 {{ a.health.ok ? '✓' : '✗' }}{{ a.health.code ? ' · ' + a.health.code : '' }}
            </span>
            <span v-if="a.checkin" class="mini-chip" :class="a.checkin.ok ? 'ok' : 'warn'">
              今日签到 {{ a.checkin.already ? '✓ 已签' : (a.checkin.ok ? '✓' : '✗') }}
              <span v-if="a.checkin.via"> · {{ a.checkin.via }}</span>
            </span>
          </div>
          <div v-if="scanFor(a.name).sessions.length" class="session-list">
            <div class="session-head">
              本机会话 {{ scanFor(a.name).total }}
              <span v-if="scanFor(a.name).live_ids.length">{{ scanFor(a.name).live_ids.length }} 活跃</span>
            </div>
            <div v-for="s in scanFor(a.name).sessions.slice(0, 3)" :key="s.id" class="session-row">
              <span class="dot" :class="s.live ? 'g' : s.phase === 'done' ? 'gy' : 'y'"></span>
              <span class="session-title" :title="s.title">{{ s.title }}</span>
              <span class="session-time">{{ relTime(s.updated) }}</span>
            </div>
          </div>

          <!-- 产品档位(2026-12-13): 只对「驱动已实现读写」的执行体显示, 不冒充支持 -->
          <div v-if="tierCaps(a.name).read" class="tier-box">
            <div class="tier-head">
              <span>产品档位</span>
              <span class="tier-hint">{{ tierCaps(a.name).note }}</span>
            </div>
            <div class="tier-row">
              <button class="act" :disabled="tiers[a.name]?.busy"
                      @click="doReadTier(a.name)">
                {{ tiers[a.name]?.busy ? '读取中…' : '读当前档位' }}
              </button>
              <span v-if="tiers[a.name]?.err" class="tier-err">{{ tiers[a.name].err }}</span>
            </div>
            <div v-if="tiers[a.name]?.model" class="tier-cur">
              模型 <b>{{ tiers[a.name].model }}</b>
              <template v-if="tiers[a.name]?.context?.current">
                · 上下文 <b>{{ tiers[a.name].context.current }}</b>
              </template>
              <template v-if="tiers[a.name]?.thinking?.supported">
                · 思考强度 <b>{{ tiers[a.name].thinking.current }}</b>
              </template>
              <template v-else-if="tiers[a.name]?.thinking?.fixed">
                · 思考强度固定 <b>{{ tiers[a.name].thinking.fixed }}</b>
              </template>
              <template v-if="tiers[a.name]?.max?.supported">
                · Max <b>{{ tiers[a.name].max.current ? '开' : '关' }}</b>
              </template>
            </div>
            <div v-if="(tiers[a.name]?.context?.levels || []).length > 1" class="tier-line">
              <span class="tier-label">上下文</span>
              <button v-for="lv in tiers[a.name].context.levels" :key="'c' + lv"
                      class="tier-pill" :class="{ on: tiers[a.name].context.current === lv }"
                      :disabled="tiers[a.name]?.busy"
                      @click="doSetTier(a.name, 'context', lv)">{{ lv }}</button>
            </div>
            <div v-if="(tiers[a.name]?.thinking?.levels || []).length > 1" class="tier-line">
              <span class="tier-label">思考强度</span>
              <button v-for="lv in tiers[a.name].thinking.levels" :key="'t' + lv"
                      class="tier-pill" :class="{ on: tiers[a.name].thinking.current === lv }"
                      :disabled="tiers[a.name]?.busy"
                      @click="doSetTier(a.name, 'thinking', lv)">{{ lv }}</button>
            </div>
            <div v-if="tiers[a.name]?.max?.supported" class="tier-line">
              <span class="tier-label">Max</span>
              <button class="tier-pill" :class="{ on: tiers[a.name].max.current }"
                      :disabled="tiers[a.name]?.busy"
                      @click="doSetMax(a.name, !tiers[a.name].max.current)">
                {{ tiers[a.name].max.current ? '已开 · 点此关闭' : '已关 · 点此开启' }}
              </button>
            </div>
            <p class="tier-warn">高档单轮更费积分；CodeBuddy 改档位会把它设为当前模型。</p>
          </div>
        </details>

        <footer class="agent-actions">
          <button v-if="canCheckin(a.name)" @click="doCheckin(a.name)" :disabled="ops[a.name] === 'checkin'" class="act checkin">
            {{ ops[a.name] === 'checkin' ? '签到中…' : '签到' }}
          </button>
          <span v-else class="act muted" title="该执行体没有签到活动">无签到</span>
          <button @click="doStart(a.name)" :disabled="ops[a.name] === 'start'" class="act start">
            {{ ops[a.name] === 'start' ? '启动中…' : '▶ 启动 / 打开' }}
          </button>
          <button @click="doStop(a.name)" :disabled="ops[a.name] === 'stop'" class="act stop">
            {{ ops[a.name] === 'stop' ? '停止中…' : '■ 停止' }}
          </button>
        </footer>
      </article>
    </div>
  </div>
</template>

<script setup>
import { ref, computed, onMounted, onUnmounted } from 'vue'
import PageHeader from '../components/PageHeader.vue'
import InlineNotice from '../components/InlineNotice.vue'
import SkeletonBlock from '../components/SkeletonBlock.vue'
import { api } from '../api.js'
import { toast, showError } from '../feedback.js'
import { explainError, serverError } from '../utils/errors.js'
import { relTime } from '../utils/fmt.js'
import { agentLabel } from '../utils/agents.js'
import { maskPaths } from '../utils/text.js'

const agents = ref([])
const loading = ref(true)
const error = ref('')
const ops = ref({})
const updated = ref('')
const scan = ref({ agents: [] })
// 产品档位(2026-12-13): 逐执行体的「能读/能切」声明 + 最近一次读数
const caps = ref({})
const tiers = ref({})
// 首次配置发现(2026-12-14): 注册表 + 常见目录扫描已安装客户端
const discovery = ref({})
const discBusy = ref(false)
const KNOWN = [
  ['workbuddy', 'WorkBuddy'],
  ['codebuddy', 'CodeBuddy CN'],
  ['trae', 'Trae CN'],
  ['doubao', '豆包'],
  ['qwenwork', '千问办公'],
]

const nRun = computed(() => agents.value.filter(a => a.status?.running).length)
const defName = computed(() => {
  const a = agents.value.find(x => x.default)
  return a ? labelFor(a) : '—'
})

function labelFor(a) {
  return agentLabel(a.name)
}

// 只有这三家提供签到活动; codebuddy/qwenwork 等没有签到通道
function canCheckin(name) {
  return ['workbuddy', 'doubao', 'trae'].includes(name)
}

function checkinFailureText(res) {
  const code = (res && res.ui_fallback && res.ui_fallback.code) || (res && res.code)
  if (code === 710010702) {
    return '豆包服务端拒绝了这次自动签到（710010702 系统错误）。本机接口查询和真实鼠标点击都被拒。' +
      '历史记录看，同一天反复重试没有成功过，所以今天不用再试；' +
      '请在豆包左下角点「立即签到」手动完成，签完后这里的核查会显示已签。'
  }
  return (res && (res.err || res.note)) || '签到没有完成，请稍后重试。'
}

function scanFor(name) {
  return (scan.value.agents || []).find(a => a.agent === name.toLowerCase())
    || { sessions: [], total: 0, live_ids: [] }
}

function hasDetails(a) {
  return Boolean(a.model_prefix || (a.models || []).length || a.health || a.checkin
    || a.limits || scanFor(a.name).sessions.length)
}

// 输入上限(2026-12-13 实测): hard_cap=超过即被输入框静默截断; at_least=写到这个数
// 仍未截断(真实上限更高或未知); unknown=没测过
function limitText(l) {
  const n = Number(l.input_chars || 0).toLocaleString('en-US')
  if (l.input_chars_kind === 'hard_cap') return `${n} 字（硬上限，超出会被静默截断）`
  if (l.input_chars_kind === 'at_least') return `≥ ${n} 字（未探到顶）`
  return '未测'
}

// ---- 产品档位(2026-12-13) ----
// 只有驱动实机验证过读写才显示可操作; 读不到的写「—」, 不猜测。
function tierCaps(name) {
  return (caps.value[name.toLowerCase()] || {}).tier_controls
    || { read: false, switch: {}, note: '' }
}

async function loadCaps() {
  try {
    const r = await fetch('/api/capabilities')
    if (!r.ok) return
    const j = await r.json()
    caps.value = j.agents || {}
  } catch { /* 能力表读不到就不显示档位区 */ }
}

async function tierCall(name, payload) {
  const key = name.toLowerCase()
  tiers.value[key] = { ...(tiers.value[key] || {}), busy: true, err: '' }
  try {
    const j = await api.agentTiers(key, payload)
    if (!j || !j.ok) throw new Error(serverError(j) || '档位操作失败')
    return j.result || {}
  } catch (e) {
    const msg = explainError(e)
    tiers.value[key] = { ...(tiers.value[key] || {}), busy: false, err: msg }
    toast(msg, 'error')
    return null
  }
}

function adoptTierResult(name, res) {
  const key = name.toLowerCase()
  if (!res) return
  const prev = tiers.value[key] || {}
  tiers.value[key] = {
    ...prev,
    busy: false,
    err: '',
    model: res.model || prev.model,
    context: res.context || prev.context,
    thinking: res.thinking || prev.thinking,
    max: res.max || prev.max,
  }
}

async function doReadTier(name) {
  const res = await tierCall(name, { action: 'read' })
  adoptTierResult(name, res)
  if (res) toast(`${labelFor({ name })} 档位已读取`)
}

async function doSetTier(name, kind, level) {
  const res = await tierCall(name, { action: kind, level })
  adoptTierResult(name, res)
  if (!res) return
  const rec = res[kind] || {}
  if (rec.changed) toast(`${kind === 'context' ? '上下文' : '思考强度'}已切到 ${level}`)
  else if (rec.err) toast(rec.err, 'error')
}

async function doSetMax(name, on) {
  const res = await tierCall(name, { action: 'max', on })
  adoptTierResult(name, res)
  if (!res) return
  const rec = res.max || {}
  if (rec.changed) toast(`Max 已${on ? '开启' : '关闭'}`)
  else if (rec.err) toast(rec.err, 'error')
}

function prettyText(s) {
  return maskPaths(s).replace(/\s+/g, ' ').trim()
}

async function loadDiscovery() {
  discBusy.value = true
  try {
    const r = await api.discovery()
    discovery.value = r.agents || {}
  } catch {
    discovery.value = {}
  } finally {
    discBusy.value = false
  }
}

let pollTimer = null
onMounted(() => {
  load()
  loadScan()
  loadCaps()
  loadDiscovery()
  pollTimer = setInterval(() => {
    if (!document.hidden) {
      load(true)
      loadScan()
    }
  }, 10000)
})
onUnmounted(() => { if (pollTimer) clearInterval(pollTimer) })

async function loadScan() {
  try {
    const r = await fetch('/api/agents-scan?n=6')
    if (r.ok) scan.value = await r.json()
  } catch { /* 扫描失败不影响主视图 */ }
}

async function load(silent = false) {
  if (!silent) {
    loading.value = true
    error.value = ''
  }
  try {
    const r = await api.agentsOverview()
    agents.value = (r.agents || []).sort((a, b) =>
      (b.default ? 1 : 0) - (a.default ? 1 : 0) || a.name.localeCompare(b.name))
    updated.value = new Date().toLocaleTimeString('zh-CN',
      { hour: '2-digit', minute: '2-digit', second: '2-digit' })
    error.value = ''
  } catch (e) {
    if (!silent) error.value = explainError(e, '无法加载执行体').message
  } finally {
    if (!silent) loading.value = false
  }
}

async function doStart(name) {
  ops.value[name] = 'start'
  try {
    const r = await api.agentStart(name)
    if (r && r.ok === false) {
      showError({
        ...serverError('启动失败 · ' + labelFor({ name }),
          r.message || '执行体没有启动', JSON.stringify(r, null, 2)),
        retry: () => doStart(name),
      })
    } else {
      toast(`${labelFor({ name })} 启动：${r.message || r.state || '已启动'}`, 'success')
    }
  } catch (e) {
    showError({
      ...explainError(e, '启动失败 · ' + labelFor({ name })),
      retry: () => doStart(name),
    })
  } finally {
    ops.value[name] = ''
    setTimeout(() => load(true), 1500)
  }
}

async function doStop(name) {
  ops.value[name] = 'stop'
  try {
    const r = await api.agentStop(name)
    if (r && r.ok === false) {
      showError({
        ...serverError('停止失败 · ' + labelFor({ name }),
          r.message || '执行体没有停止', JSON.stringify(r, null, 2)),
        retry: () => doStop(name),
      })
    } else {
      toast(`${labelFor({ name })} 停止：${r.message || (r.stopped ? '已停止' : '当前无运行回合')}`,
        r.stopped ? 'success' : 'info')
    }
  } catch (e) {
    showError({
      ...explainError(e, '停止失败 · ' + labelFor({ name })),
      retry: () => doStop(name),
    })
  } finally {
    ops.value[name] = ''
    setTimeout(() => load(true), 1500)
  }
}

async function doCheckin(name) {
  ops.value[name] = 'checkin'
  try {
    const d = await api.checkin(name)
    if (d && d.ok === false) {
      throw new Error(d.message || '签到请求失败')
    }
    const res = (d && d.result) || {}
    if (res.ok) {
      const bits = []
      if (res.already) bits.push('已签')
      if (res.reward) bits.push(`+${res.reward}`)
      if (res.credit) bits.push(`+${res.credit}`)
      if (res.streak) bits.push(`连${res.streak}`)
      toast(`${labelFor({ name })} 签到：${bits.join(' ') || res.note || '完成'}`, 'success')
    } else {
      showError({
        title: '签到失败 · ' + labelFor({ name }),
        message: checkinFailureText(res),
        details: JSON.stringify(res, null, 2),
        retry: () => doCheckin(name),
      })
    }
  } catch (e) {
    showError({
      ...explainError(e, '签到失败 · ' + labelFor({ name })),
      retry: () => doCheckin(name),
    })
  } finally {
    ops.value[name] = ''
    setTimeout(() => load(true), 2000)
  }
}

async function doEnabled(name, enabled) {
  try {
    const r = await api.agentEnabled(name, enabled)
    if (r && r.ok === false) {
      showError({
        ...serverError('路由设置失败 · ' + labelFor({ name }),
          r.message || '设置没有生效', JSON.stringify(r, null, 2)),
        retry: () => doEnabled(name, enabled),
      })
    } else {
      toast(`${labelFor({ name })} 路由：${r.message || (enabled ? '已参与路由' : '已停用路由')}`,
        'success')
    }
  } catch (e) {
    showError({
      ...explainError(e, '路由设置失败 · ' + labelFor({ name })),
      retry: () => doEnabled(name, enabled),
    })
  } finally {
    setTimeout(() => load(true), 800)
  }
}

function dotSm(s) {
  if (s === 'done') return 'g'
  if (s === 'failed') return 'r'
  return 'y'
}

function statusLabel(s) {
  return {
    confirm: '待确认', pending: '排队中', dispatching: '派发中',
    running: '执行中', awaiting_input: '等待指令', paused: '已暂停',
    done: '完成', failed: '失败', cancelled: '已取消'
  }[s] || s
}
</script>

<style scoped>
.agent-toolbar {
  display: flex;
  align-items: center;
  gap: 12px;
  margin: -6px 0 12px;
}
.tool-refresh {
  padding: 5px 9px;
  border: 1px solid var(--border);
  border-radius: 7px;
  color: var(--fg-muted);
  font-size: 12px;
  transition: var(--t);
}
.tool-refresh:hover { color: var(--fg); border-color: var(--border-strong); }
.tool-meta { color: var(--fg-faint); font-size: 11px; }
.tool-stats {
  margin-left: auto;
  display: flex;
  gap: 18px;
  color: var(--fg-dim);
  font-size: 11.5px;
}
.tool-stats b { color: var(--fg); font-weight: 600; }

.login-tip {
  margin: 0 0 16px;
  padding: 9px 12px;
  border: 1px solid var(--border-faint);
  border-radius: 8px;
  background: rgb(var(--ink) / 0.025);
  color: var(--fg-dim);
  font-size: 11.5px;
  line-height: 1.7;
}
.login-tip summary { cursor: pointer; color: var(--fg-muted); }
.login-tip p { margin: 7px 0 0; }

/* 首次配置发现 */
.discovery {
  margin: 0 0 16px;
  padding: 9px 12px;
  border: 1px solid var(--border-faint);
  border-radius: 8px;
  background: rgb(var(--ink) / 0.025);
  color: var(--fg-dim);
  font-size: 11.5px;
}
.discovery summary {
  display: flex;
  align-items: center;
  gap: 8px;
  cursor: pointer;
  color: var(--fg-muted);
}
.disc-count { font-size: 10px; color: var(--fg-faint); }
.disc-rescan {
  margin-left: auto;
  padding: 3px 9px;
  border: 1px solid var(--border);
  border-radius: 99px;
  background: var(--bg-elev);
  color: var(--fg-muted);
  font: inherit;
  font-size: 10px;
  cursor: pointer;
}
.disc-rescan:hover:not(:disabled) { border-color: var(--border-strong); color: var(--fg); }
.disc-rescan:disabled { opacity: .5; cursor: default; }
.disc-grid {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 6px;
  margin-top: 9px;
}
.disc-row {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
  padding: 6px 8px;
  border: 1px solid var(--border-faint);
  border-radius: 7px;
  background: var(--bg-card);
}
.disc-row b { font-size: 10px; font-weight: 550; }
.disc-row.found b { color: var(--ok); }
.disc-row.missing b { color: var(--fg-faint); }
.disc-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--fg-faint);
}
.disc-row.found .disc-dot { background: var(--ok); }
.disc-name { font-size: 10.5px; color: var(--fg-muted); }
.disc-row small {
  font-size: 9px;
  color: var(--fg-faint);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.disc-note { margin: 7px 0 0; font-size: 10px; color: var(--fg-faint); }
@media (max-width: 900px) {
  .disc-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}

.agent-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(320px, 1fr));
  gap: 14px;
}
.agent-card {
  display: flex;
  flex-direction: column;
  min-height: 300px;
  padding: 17px 18px 14px;
  border: 1px solid var(--border);
  border-radius: 13px;
  background: var(--bg-card);
  box-shadow: var(--shadow-panel);
}
.agent-head { display: flex; align-items: center; gap: 9px; }
.agent-name { display: flex; align-items: baseline; gap: 7px; min-width: 0; }
.agent-name b { font-size: 13.5px; font-weight: 600; color: var(--fg); }
.agent-name small { color: var(--fg-faint); font: 10px var(--mono); }
.default-pill {
  padding: 2px 6px;
  border: 1px solid var(--accent-line);
  border-radius: 4px;
  color: var(--accent);
  background: var(--accent-fill);
  font-size: 9.5px;
}
.route-toggle {
  margin-left: auto;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  color: var(--fg-dim);
  font-size: 10.5px;
  cursor: pointer;
}
.route-toggle input { accent-color: var(--accent); }
.agent-state { display: flex; flex-wrap: wrap; gap: 5px; margin-top: 11px; }
.state-pill {
  padding: 2px 6px;
  border: 1px solid var(--border-faint);
  border-radius: 4px;
  color: var(--fg-faint);
  font: 10px var(--mono);
}
.state-pill.on { color: var(--ok); border-color: color-mix(in srgb, var(--ok) 28%, transparent); background: var(--ok-soft); }
.state-pill.off { color: var(--fg-faint); }
.busy-pill { color: var(--accent); font-size: 10.5px; }
.agent-desc {
  margin: 10px 0 0;
  min-height: 34px;
  color: var(--fg-muted);
  font-size: 11.5px;
  line-height: 1.55;
}
.recent {
  margin-top: 11px;
  padding: 9px 10px;
  border: 1px solid var(--border-faint);
  border-radius: 8px;
  background: rgb(var(--ink) / 0.025);
}
.recent-head { display: flex; color: var(--fg-faint); font-size: 10px; }
.recent-head span:last-child { margin-left: auto; }
.recent-prompt {
  margin-top: 4px;
  overflow: hidden;
  color: var(--fg-muted);
  font-size: 11.5px;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.recent-result { display: flex; align-items: center; gap: 5px; margin-top: 4px; min-width: 0; color: var(--fg-dim); font-size: 10.5px; }
.recent-result span:last-child { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.recent-empty { display: flex; align-items: baseline; gap: 8px; color: var(--fg-faint); font-size: 11px; }
.recent-empty small { color: var(--fg-faint); font-size: 10px; }
.agent-details { margin-top: 9px; color: var(--fg-dim); font-size: 10.5px; }
.agent-details summary { cursor: pointer; color: var(--fg-faint); }
.agent-details summary:hover { color: var(--fg-muted); }
.detail-line { margin-top: 7px; }
.detail-line b { color: var(--fg-muted); font-weight: 500; }
.mini-chips { display: flex; flex-wrap: wrap; gap: 4px; margin-top: 6px; }
.mini-chip {
  padding: 2px 5px;
  border: 1px solid var(--border-faint);
  border-radius: 4px;
  color: var(--fg-faint);
  font-size: 9.5px;
}
.mini-chip.ok { color: var(--ok); border-color: color-mix(in srgb, var(--ok) 25%, transparent); }
.mini-chip.bad { color: var(--bad); border-color: color-mix(in srgb, var(--bad) 25%, transparent); }
.mini-chip.warn { color: var(--warn); border-color: color-mix(in srgb, var(--warn) 25%, transparent); }

/* 产品档位(2026-12-13): 只在驱动实机验证过读写时出现 */
.tier-box {
  margin-top: 10px;
  padding-top: 9px;
  border-top: 1px dashed var(--line);
}
.tier-head {
  display: flex;
  align-items: baseline;
  gap: 8px;
  font-size: 12px;
  color: var(--fg-muted);
}
.tier-hint { font-size: 11px; color: var(--fg-dim); }
.tier-row { display: flex; align-items: center; gap: 8px; margin-top: 6px; }
.tier-cur { margin-top: 6px; font-size: 12px; color: var(--fg-muted); }
.tier-cur b { color: var(--fg); font-weight: 600; }
.tier-line {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px;
  margin-top: 6px;
}
.tier-label { font-size: 11px; color: var(--fg-dim); min-width: 48px; }
.tier-pill {
  font: inherit;
  font-size: 11px;
  padding: 2px 8px;
  border-radius: 999px;
  border: 1px solid var(--line);
  background: transparent;
  color: var(--fg-muted);
  cursor: pointer;
}
.tier-pill.on {
  border-color: color-mix(in srgb, var(--accent) 55%, transparent);
  color: var(--accent);
  background: color-mix(in srgb, var(--accent) 10%, transparent);
}
.tier-pill:disabled { opacity: .55; cursor: default; }
.tier-err { font-size: 11px; color: var(--bad); }
.tier-warn { margin: 7px 0 0; font-size: 11px; color: var(--fg-dim); }
.session-list { margin-top: 8px; padding-top: 7px; border-top: 1px solid var(--border-faint); }
.session-head { color: var(--fg-faint); font-size: 10px; }
.session-head span { margin-left: 6px; color: var(--ok); }
.session-row { display: flex; align-items: center; gap: 5px; margin-top: 5px; min-width: 0; }
.session-title { overflow: hidden; color: var(--fg-muted); text-overflow: ellipsis; white-space: nowrap; }
.session-time { margin-left: auto; color: var(--fg-faint); white-space: nowrap; }
.agent-actions { display: flex; gap: 6px; margin-top: auto; padding-top: 13px; border-top: 1px solid var(--border-faint); }
.act {
  padding: 5px 8px;
  border: 1px solid var(--border-faint);
  border-radius: 6px;
  font-size: 10.5px;
  transition: var(--t);
}
.act:hover { border-color: var(--border-strong); }
.act.checkin { color: var(--accent); background: var(--accent-fill); }
.act.start { color: var(--ok); background: var(--ok-soft); }
.act.stop { margin-left: auto; color: var(--bad); background: var(--bad-soft); }
.act.muted {
  color: var(--fg-faint);
  background: transparent;
  border-style: dashed;
  cursor: default;
}
.act.muted:hover { border-color: var(--border-faint); }
</style>
