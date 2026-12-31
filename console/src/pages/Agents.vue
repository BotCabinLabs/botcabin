<template>
  <div class="page">
    <PageHeader icon="bot" eyebrow="Agents · 执行体" title="执行体"
                subtitle="本机 AI 执行体统一管理：在线状态、打开/停止、登录、每日签到、模型与参与路由。" />

    <div class="agent-toolbar">
      <button @click="load()" class="tool-refresh">↻ 刷新</button>
      <span v-if="updated" class="tool-meta">更新于 {{ updated }}</span>
      <div class="tool-stats">
        <!-- 加载中显示「—」而不是 0: 否则首屏会让人以为一个执行体都没有 -->
        <span><b>{{ loading ? '—' : nReady }}</b> 可用</span>
        <span><b>{{ loading ? '—' : agents.length }}</b> 注册</span>
        <span v-if="!loading">默认 <b>{{ defName }}</b></span>
      </div>
    </div>

    <details class="login-tip">
      <summary>第一次使用 / 登录说明</summary>
      <p>
        第一次使用：点卡片里的「启动」把应用打开 → 在应用内登录你自己的账号
        （BotCabin 不会代为登录，也不保存账号密码）→ 回到本页刷新。
        任务失败时先看错误提示：需要登录、模型暂不可用、额度不足都有对应指引。
      </p>
    </details>

    <!-- 本机 Agent 发现与支持表(2026-12-17 合并): 执行体页唯一的发现入口 -->
    <details class="discovery">
      <summary>
        本机 Agent 支持表
        <span class="disc-count">
          {{ catalog ? (catalog.supported_n || 0) + ' 已支持 · ' + (catalog.watchlist_n || 0) + ' 待适配' : '扫描中…' }}
        </span>
        <button type="button" class="disc-rescan" :disabled="catBusy"
                title="从官网更新支持列表，只更新识别信息，不下载或执行任何代码"
                @click.stop.prevent="loadCatalog(true)">
          {{ catBusy ? '刷新中…' : '刷新支持表' }}
        </button>
      </summary>
      <div v-if="catalog && (catalog.installed || []).length" class="disc-grid">
        <div v-for="a in catalog.installed" :key="a.id" class="disc-row"
             :class="a.status === 'supported' ? 'found' : 'missing'"
             :title="a.status === 'supported' ? '点击定位下方执行体卡片' : ''"
             @click="scrollToAgentCard(a)">
          <span class="disc-dot"></span>
          <span class="disc-name">{{ a.name }}</span>
          <b>{{ a.status === 'supported' ? '已支持' : '待适配' }}</b>
          <small>{{ agentCatalogStateText(a) }}</small>
        </div>
      </div>
      <div v-else-if="catalog" class="wl-note">未在本机发现支持列表里的 AI 应用。</div>
      <p class="disc-note">
        只读检查本机常见安装位置和启动入口，不会启动任何应用；刷新支持表只更新识别信息，不下载代码。
        <span v-if="catalog?.unknown_candidates?.length">另有 {{ catalog.unknown_candidates.length }} 个未识别的 AI 应用。</span>
        <router-link to="/plugins" class="cat-adv-link"
                     title="扫描/导入未识别的 AI 应用（高级）">扫描/导入未识别应用 →</router-link>
      </p>
    </details>

    <div v-if="loading" class="glass p-5"><SkeletonBlock :rows="6" /></div>
    <div v-else-if="error" class="glass p-5">
      <InlineNotice type="error" title="无法加载执行体" :message="error"
                    action-text="重试" @action="load" />
    </div>
    <div v-else-if="!agents.length" class="glass p-5">
      <div class="empty">
        <b>没有发现可用的执行体</b>
        <p>先安装任一支持的执行体（WorkBuddy、CodeBuddy、Trae、千问办公、豆包、豆包工作、DeepSeek Harness 或 OpenCode），再回来刷新。</p>
        <button class="tool-refresh" @click="load()">重新扫描</button>
      </div>
    </div>
    <div v-else class="agent-grid">
      <article v-for="a in agents" :key="a.name" class="agent-card"
               :id="'agent-card-' + a.name" :data-agent="a.name">
        <header class="agent-head">
          <img v-if="agentIconSrc(a.name)" class="agent-ic" :src="agentIconSrc(a.name)" alt="" />
          <span class="dot" :class="agentPhase(a) === 'ready' ? 'g' : (a.enabled ? 'y' : 'gy')"></span>
          <div class="agent-name">
            <b>{{ labelFor(a) }}</b>
            <small>{{ agentKindText(a) }}</small>
          </div>
          <span v-if="a.default" class="default-pill">默认</span>
          <label class="route-toggle">
            <input type="checkbox" :checked="a.enabled"
                   :aria-describedby="'state-hint-' + a.name"
                   @change="doEnabled(a.name, $event.target.checked)" /> 参与路由
          </label>
        </header>

        <div class="agent-state">
          <span class="state-pill" :class="agentPhaseClass(a)" :title="agentStatusHint(a)">
            {{ agentStatusText(a) }}
          </span>
          <span :id="'state-hint-' + a.name" class="state-hint">{{ agentStatusHint(a) }}</span>
          <span v-if="a.busy" class="busy-pill">● 执行中</span>
        </div>

        <div v-if="canCheckin(a.name)" class="checkin-row"
             :class="{ done: isCheckinDone(a) }">
          <span class="checkin-badge">
            <i class="checkin-dot"></i>{{ checkinStatusText(a) }}
          </span>
          <small v-if="a.checkin && a.checkin.ts">
            {{ relTime(a.checkin.ts) }} 更新
          </small>
          <small v-else>今天还没有签到记录</small>
          <button v-if="!isCheckinDone(a)" type="button" class="checkin-manual"
                  :disabled="ops[a.name] === 'manual'"
                  title="如果你已在应用内完成今日签到，点这里同步状态（只记录状态，不伪造奖励）"
                  @click="doManualCheckin(a)">
            {{ ops[a.name] === 'manual' ? '记录中…' : '我已手动签到' }}
          </button>
        </div>
        <p v-if="canCheckin(a.name) && !isCheckinDone(a) && checkinReasonText(a)"
           class="checkin-reason" :title="checkinReasonText(a)">{{ checkinReasonText(a) }}</p>

        <label v-if="canCheckin(a.name)" class="auto-checkin-row"
               :title="'每天约 10:31 由 BotCabin 自动签到；未打开且已登录时会最小化唤醒客户端；不点击登录/授权弹窗'">
          <input type="checkbox" :checked="checkinPrefs[a.name] !== false"
                 :disabled="ops[a.name] === 'prefs'"
                 @change="doAutoCheckin(a, $event)" />
          <span>每日自动签到</span>
          <small>{{ checkinPrefs[a.name] === false ? '已关闭' : '约 10:31 自动执行；未打开时会最小化唤起' }}</small>
        </label>

        <p class="agent-desc">{{ agentFriendlyDescription(a) }}</p>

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
          <summary>更多信息 · 模型 {{ (a.models || []).length }} / 状态 / 最近会话</summary>
          <div v-if="a.version" class="detail-line">
            版本 <b>{{ a.version }}</b>
            <span v-if="a.compat && !['tested', 'missing'].includes(a.compat.state)"
                  class="mini-chip bad" :title="a.compat.note || '未在实测基线内'">
              {{ a.compat.state === 'unknown' ? '版本未知' : '版本待验证' }}
            </span>
          </div>
          <div v-if="a.compat && a.compat.note && !['tested'].includes(a.compat.state)"
               class="detail-line" style="opacity:.75">{{ a.compat.note }}</div>
          <div v-if="a.model_prefix" class="detail-line">模型档 <b>{{ a.model_prefix }}</b></div>
          <div v-if="a.limits" class="detail-line">
            输入长度 <b>{{ limitText(a.limits) }}</b>
          </div>
          <div v-if="(a.models || []).length" class="mini-chips">
            <span v-for="m in (a.models || []).slice(0, 6)" :key="m" class="mini-chip">{{ m }}</span>
            <span v-if="(a.models || []).length > 6" class="mini-chip">
              +{{ (a.models || []).length - 6 }}
            </span>
          </div>
          <div class="mini-chips">
            <span v-if="a.health" class="mini-chip" :class="a.health.ok ? 'ok' : 'bad'">
              最近状态 {{ a.health.ok ? '✓ 正常' : '需要检查' }}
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
              <span :id="'tier-hint-' + a.name" class="tier-hint">{{ tierCaps(a.name).note }}</span>
            </div>
            <div class="tier-row">
              <button class="act" :disabled="tiers[a.name]?.busy"
                      :aria-describedby="'tier-hint-' + a.name"
                      @click="doReadTier(a.name)">
                {{ tiers[a.name]?.busy ? '读取中…' : '读取档位' }}
              </button>
              <span v-if="tiers[a.name]?.err" class="tier-err" role="alert">{{ tiers[a.name].err }}</span>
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
          <span v-if="a.default" class="act muted" title="当前默认执行体">默认执行体</span>
          <button v-else @click="doDefault(a)" :disabled="ops[a.name] === 'default'"
                  class="act default" title="未指定执行体时默认交给它（会同时启用路由）">
            {{ ops[a.name] === 'default' ? '设置中…' : '设为默认' }}
          </button>
          <button v-if="canCheckin(a.name)" @click="doCheckin(a.name)"
                  :disabled="ops[a.name] === 'checkin' || isCheckinDone(a)"
                  class="act checkin"
                  :title="isCheckinDone(a) ? '今天已经签到过了' : '立即签到并查看今日奖励'">
            {{ ops[a.name] === 'checkin' ? '签到中…' : isCheckinDone(a) ? '今日已签 ✓' : '签到' }}
          </button>
          <span v-else class="act muted" :title="creditNote(a)">{{ creditBadge(a) }}</span>
          <template v-if="isGuiAgent(a)">
            <button @click="doStart(a.name)" :disabled="ops[a.name] === 'start' || !a.installed"
                    class="act start" :title="a.installed ? '启动或打开应用' : '未检测到安装'">
              {{ ops[a.name] === 'start' ? '启动中…' : '▶ 启动' }}
            </button>
            <button v-if="a.running" @click="doStop(a.name)" :disabled="ops[a.name] === 'stop'"
                    class="act stop" title="停止当前执行回合">
              {{ ops[a.name] === 'stop' ? '停止中…' : '■ 停止' }}
            </button>
          </template>
          <span v-else class="act muted" title="无需打开或停止窗口，发送任务时后台按需运行">后台按需运行</span>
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
import { toast, showError, confirmAction } from '../feedback.js'
import { explainError, serverError } from '../utils/errors.js'
import { relTime } from '../utils/fmt.js'
import { agentLabel } from '../utils/agents.js'
import {
  agentPhase, agentPhaseClass, agentStatusText, agentStatusHint,
  agentKindText, agentFriendlyDescription, agentCatalogStateText,
  isGuiAgent
} from '../utils/agentStatus.js'
import { agentIconSrc } from '../utils/agentIcons.js'
import { statusLabel } from '../utils/taskStatus.js'
import { maskPaths } from '../utils/text.js'
import { track, modelFamily } from '../analytics.js'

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
// 本机 Agent 支持表(2026-12-17: 从高级接入合并到执行体页唯一入口)
const catalog = ref(null)
const catBusy = ref(false)
// 每日自动签到开关(引导第 3 步与执行体页共用同一份 recurring 预设)
const checkinPrefs = ref({})

const nReady = computed(() => agents.value.filter(a => agentPhase(a) === 'ready').length)
const defName = computed(() => {
  const a = agents.value.find(x => x.default)
  return a ? labelFor(a) : '—'
})

function labelFor(a) {
  return agentLabel(a.name)
}

// 支持签到活动的四家; codebuddy/qwenwork 等没有签到通道
function canCheckin(name) {
  return ['workbuddy', 'doubao', 'doubaowork', 'trae'].includes(name)
}
function creditProfile(a) {
  return (a && a.credit_profile) || {}
}
function creditBadge(a) {
  return creditProfile(a).badge || '无签到'
}
function creditNote(a) {
  return creditProfile(a).note || '该执行体没有签到活动'
}
function isCheckinDone(a) {
  const c = a && a.checkin
  return !!(c && (c.ok || c.already))
}
function checkinStatusText(a) {
  const c = (a && a.checkin) || null
  if (!isCheckinDone(a)) {
    return c && c.ok === false ? '今日未签到 · 可再试一次' : '今日未签到'
  }
  const bits = ['今日已签']
  const raw = c.reward !== undefined ? c.reward : c.credit
  const reward = Number(raw)
  if (Number.isFinite(reward) && reward > 0) {
    bits.push('+' + reward + ' 积分')
  } else {
    const streak = Number(c.streak)
    if (Number.isFinite(streak) && streak > 0) bits.push('连续 ' + streak + ' 天')
  }
  return bits.join(' · ')
}

function checkinFailureText(res) {
  const code = (res && res.ui_fallback && res.ui_fallback.code) || (res && res.code)
  const errText = String((res && (res.err || res.error)) || '')
  if (code === 710010702 || /710010702|not_checked_all_queries|get_fail_all_queries/.test(errText)) {
    return '豆包/豆包工作服务端拒绝了这次自动签到（710010702 系统错误）。本机接口查询和真实鼠标点击都被拒。' +
      '历史记录看，同一天反复重试很少成功，建议稍后再试；' +
      '也可以在应用左下角点「立即签到」手动完成，签完后这里的核查会显示已签。'
  }
  if (/running_not_ready/.test(errText)) {
    return '应用正在运行，但没有开启调试连接（BotCabin 默认不会自动结束应用）。请完全退出后重新打开，或点「签到」确认重启并签到；如果你已经在应用内手动签到，请点「我已手动签到」。'
  }
  return (res && (res.err || res.error || res.note)) || '签到没有完成，请稍后重试。'
}

function checkinReasonText(a) {
  const c = (a && a.checkin) || null
  if (!c || c.ok || c.already) return ''
  const raw = [c.error, c.err, c.code].filter(x => x !== undefined && x !== null).join(' ')
  if (/710010702|not_checked_all_queries|get_fail_all_queries/.test(raw)) {
    return '自动签到未完成：豆包/豆包工作服务端拒绝了后台请求（710010702 系统错误，常见于后台签名过期或风控）。' +
      '请在应用内点「立即签到」手动完成，然后点「我已手动签到」同步状态；' +
      '也可到「自动化」页开启「前台点击」兜底或稍后重试。'
  }
  if (/running_not_ready|not_running_quiet/.test(raw)) {
    return '自动签到未完成：应用正在运行，但没有开启调试连接，BotCabin 不会自动结束进程。' +
      '请手动打开应用签到后点「我已手动签到」；或点「签到」确认重启应用后自动签到。' +
      '也可到「自动化」页开启「自动重启 / 前台点击」后由 BotCabin 自动完成。'
  }
  if (/login_required|login_unknown/.test(raw)) {
    return '自动签到未完成：未确认应用已登录。请先在应用内登录，再回来重新签到。'
  }
  if (/server_code_|server_error|code_/.test(raw)) {
    return '自动签到未完成：客户端返回了服务端错误。可以在应用内手动签到后点「我已手动签到」，或稍后重试。'
  }
  const detail = String(c.error || c.err || '').trim()
  return (detail
    ? '自动签到未完成：' + detail.slice(0, 80) + '。'
    : '自动签到未完成（重试已用尽或需要手动处理）。') +
    '可在应用内手动签到后点「我已手动签到」。'
}

function scanFor(name) {
  return (scan.value.agents || []).find(a => a.agent === name.toLowerCase())
    || { sessions: [], total: 0, live_ids: [] }
}

function hasDetails(a) {
  return Boolean(a.model_prefix || (a.models || []).length || a.health || a.checkin
    || a.limits || a.version || scanFor(a.name).sessions.length)
}

// 输入上限(2026-12-13 实测): hard_cap=超过即被输入框静默截断; at_least=写到这个数
// 仍未截断(真实上限更高或未知); unknown=没测过
function limitText(l) {
  const n = Number(l.input_chars || 0).toLocaleString('en-US')
  if (l.input_chars_kind === 'hard_cap') return `最多约 ${n} 字（超出会被截断）`
  if (l.input_chars_kind === 'at_least') return `至少 ${n} 字（实际可能更长）`
  return '尚未测试'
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

const LEVEL_MAP = {
  '低': 'low', '中': 'medium', '高': 'high', '超高': 'xhigh',
  '极高': 'xhigh', '极致': 'max', '轻': 'low', 'ultra': 'max',
  'x-high': 'xhigh', 'xhigh': 'xhigh', 'max': 'max',
  'high': 'high', 'medium': 'medium', 'low': 'low',
  'off': 'off', 'auto': 'auto',
}
function normTierLevel(v) {
  const k = String(v || 'auto').trim().toLowerCase()
  return LEVEL_MAP[k] || 'auto'
}

async function doSetTier(name, kind, level) {
  const res = await tierCall(name, { action: kind, level })
  adoptTierResult(name, res)
  if (kind === 'thinking') {
    const rec = (res && res.thinking) || {}
    const ok = !!(res && !rec.err)
    track('thinking_level_change', {
      agent: name,
      model_family: modelFamily((res && res.model) || (tiers.value[name.toLowerCase()] && tiers.value[name.toLowerCase()].model) || ''),
      level: normTierLevel(level),
      result: ok ? 'ok' : 'failed',
    })
  }
  if (!res) return
  const rec = res[kind] || {}
  if (rec.changed) toast(`${kind === 'context' ? '上下文' : '思考强度'}已切到 ${level}`)
  else if (rec.err) toast(rec.err, 'error')
}

async function doSetMax(name, on) {
  const res = await tierCall(name, { action: 'max', on })
  adoptTierResult(name, res)
  const rec = (res && res.max) || {}
  const ok = !!(res && !rec.err)
  track('thinking_level_change', {
    agent: name,
    model_family: modelFamily((res && res.model) || (tiers.value[name.toLowerCase()] && tiers.value[name.toLowerCase()].model) || ''),
    level: on ? 'max' : 'auto',
    result: ok ? 'ok' : 'failed',
  })
  if (!res) return
  if (rec.changed) toast(`Max 已${on ? '开启' : '关闭'}`)
  else if (rec.err) toast(rec.err, 'error')
}

function prettyText(s) {
  return maskPaths(s).replace(/\s+/g, ' ').trim()
}

async function loadCheckinPrefs() {
  try {
    const r = await api.checkinPrefs()
    if (r && r.ok !== false) {
      const next = {}
      for (const c of (r.items || [])) next[c.agent] = c.enabled !== false
      checkinPrefs.value = next
    }
  } catch { /* 读不到时按默认开启显示，不阻塞主视图 */ }
}

async function doAutoCheckin(a, ev) {
  const want = Boolean(ev.target.checked)
  const prev = checkinPrefs.value[a.name]
  checkinPrefs.value = { ...checkinPrefs.value, [a.name]: want }
  ops.value = { ...ops.value, [a.name]: 'prefs' }
  try {
    const r = await api.checkinPrefsSet({ [a.name]: want })
    if (!r || r.ok === false) throw new Error((r && r.message) || '保存失败')
    const next = {}
    for (const c of (r.items || [])) next[c.agent] = c.enabled !== false
    checkinPrefs.value = next
    toast(want ? `${labelFor(a)} 已开启每日自动签到` : `${labelFor(a)} 已关闭每日自动签到`, 'success')
  } catch (e) {
    checkinPrefs.value = { ...checkinPrefs.value, [a.name]: prev }
    ev.target.checked = prev !== false
    showError({
      ...explainError(e, '保存自动签到设置失败'),
      retry: () => {
        const fake = { target: { checked: want } }
        return doAutoCheckin(a, fake)
      }
    })
  } finally {
    const nextOps = { ...ops.value }
    delete nextOps[a.name]
    ops.value = nextOps
  }
}

function scrollToAgentCard(a) {
  const el = document.getElementById('agent-card-' + a.name)
  if (!el) return
  try { el.scrollIntoView({ behavior: 'smooth', block: 'start' }) }
  catch { el.scrollIntoView() }
  el.classList.remove('card-flash')
  void el.offsetHeight
  el.classList.add('card-flash')
  setTimeout(() => el.classList.remove('card-flash'), 1600)
}

async function loadCatalog(refresh = false) {
  if (refresh) catBusy.value = true
  try {
    const r = refresh ? await api.agentCatalogRefresh() : await api.agentCatalog()
    if (r && r.ok !== false) {
      catalog.value = r
      if (refresh) toast(r.message || `支持表已刷新（${(r.installed || []).length} 个本机 Agent）`, 'success')
    } else if (refresh) {
      toast((r && r.message) || '支持表刷新失败，继续使用本地支持表', 'info')
      const local = await api.agentCatalog()
      if (local && local.ok !== false) catalog.value = local
    }
  } catch (e) {
    if (refresh) toast(explainError(e, '刷新支持表失败').message, 'info')
  } finally {
    catBusy.value = false
  }
}

let pollTimer = null
onMounted(() => {
  load()
  loadScan()
  loadCaps()
  loadCatalog()
  loadCheckinPrefs()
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

async function doDefault(a) {
  const name = a.name
  if (!name || ops.value[name]) return
  ops.value[name] = 'default'
  try {
    const r = await api.agentSetDefault(name)
    if (r && r.ok === false) {
      showError({
        ...serverError('设置默认失败 · ' + labelFor(a),
          r.message || '没有设为默认执行体', JSON.stringify(r, null, 2)),
        retry: () => doDefault(a),
      })
    } else {
      toast(`${labelFor(a)} 已设为默认执行体`, 'success')
    }
  } catch (e) {
    showError({
      ...explainError(e, '设置默认失败 · ' + labelFor(a)),
      retry: () => doDefault(a),
    })
  } finally {
    ops.value[name] = ''
    setTimeout(() => load(true), 400)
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
      toast(`${labelFor({ name })} 停止：${r.message || (r.stopped ? '已停止执行体' : '当前无运行回合')}`,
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

async function proactiveCheckinConfirm(name) {
  const a = (agents.value || []).find(x => x.name === name)
  // 只确认「明确有调试连接」的运行态；状态未知时也按可能重启处理，避免误杀
  if (!a || !a.running || (a.status && a.status.cdp === true)) return true
  return await confirmAction({
    title: `重启 ${labelFor(a)} 并签到？`,
    message: '应用正在运行，但没有开启调试连接（BotCabin 默认不会结束正在运行的应用）。' +
      '继续会先关闭并重新打开它，再完成今日签到；应用里未发送的输入可能丢失。',
    confirmLabel: '重启并签到',
  })
}

async function doCheckin(name) {
  if (!(await proactiveCheckinConfirm(name))) return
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
      toast(`${labelFor({ name })} 签到：${bits.join(' ') || res.note || '签到完成'}`, 'success')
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
    setTimeout(() => load(true), 500)
  }
}

async function doManualCheckin(a) {
  const ok = await confirmAction({
    title: `确认已在 ${labelFor(a)} 手动签到？`,
    message: '请先在应用内完成「立即签到」。确认后 BotCabin 只把今天记为已签到并停止自动重试，' +
      '不会伪造积分/奖励数据，也不会修改客户端账号状态。',
    confirmLabel: '我已手动签到',
  })
  if (!ok) return
  ops.value[a.name] = 'manual'
  try {
    const d = await api.checkinManual(a.name)
    if (d && d.ok === false) throw new Error(d.message || '记录失败')
    toast(`${labelFor(a)}：已记录今天手动签到`, 'success')
    await load(true)
  } catch (e) {
    showError({
      ...explainError(e, '记录手动签到失败 · ' + labelFor(a)),
      retry: () => doManualCheckin(a),
    })
  } finally {
    ops.value[a.name] = ''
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
.cat-adv-link {
  display: inline-block;
  margin-left: 8px;
  color: var(--accent);
  text-decoration: none;
  white-space: nowrap;
}
.cat-adv-link:hover { text-decoration: underline; }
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
  padding: 15px 16px 13px;
  border: 1px solid var(--border-faint);
  border-radius: var(--r);
  background: var(--bg-card);
  box-shadow: none;
  transition: border-color .18s;
}
.agent-card.card-flash {
  border-color: var(--accent-line);
}
.agent-head { display: flex; align-items: center; gap: 8px; }
.agent-ic {
  width: 28px;
  height: 28px;
  flex: none;
  border: 0;
  border-radius: 8px;
  background: transparent;
  object-fit: contain;
}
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
.state-hint { font-size: 10.5px; line-height: 1.5; color: var(--fg-dim); align-self: center; }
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
.checkin-row {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 9px 0 0;
  padding: 6px 9px;
  border: 1px solid var(--border-faint);
  border-radius: 8px;
  background: rgb(var(--ink) / 0.025);
  font-size: 11px;
  color: var(--fg-dim);
}
.checkin-row small { margin-left: auto; font-size: 10px; color: var(--fg-faint); white-space: nowrap; }
.checkin-manual {
  flex: none;
  padding: 1px 6px;
  border: 1px solid var(--border-faint);
  border-radius: 6px;
  background: transparent;
  color: var(--fg-dim);
  font: inherit;
  font-size: 10px;
  cursor: pointer;
}
.checkin-manual:hover:not(:disabled) { color: var(--fg); border-color: var(--border-strong); }
.checkin-manual:disabled { opacity: .5; cursor: default; }
.checkin-reason {
  margin: 5px 0 0;
  padding: 5px 8px;
  border-left: 2px solid var(--warn);
  background: var(--warn-soft);
  border-radius: 0 6px 6px 0;
  font-size: 10.5px;
  line-height: 1.55;
  color: var(--fg-dim);
  /* 失败原因可能很长：卡片内只露两行，完整内容放在 title 悬停里，避免整页被说明文字填满 */
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
.checkin-badge { display: inline-flex; align-items: center; gap: 5px; font-weight: 550; color: var(--fg-muted); }
.checkin-dot { width: 6px; height: 6px; border-radius: 50%; background: var(--fg-faint); flex: none; }
.checkin-row.done { border-color: color-mix(in srgb, var(--ok) 28%, transparent); background: var(--ok-soft); }
.checkin-row.done .checkin-badge { color: var(--ok); }
.checkin-row.done .checkin-dot { background: var(--ok); }
.auto-checkin-row {
  display: flex;
  align-items: center;
  gap: 6px;
  margin: 8px 0 2px;
  padding: 6px 9px;
  border: 1px solid var(--border-faint);
  border-radius: 8px;
  background: var(--bg-elev);
  font-size: 11.5px;
  color: var(--fg-muted);
  cursor: pointer;
}
.auto-checkin-row input { accent-color: var(--accent); cursor: pointer; }
.auto-checkin-row small { margin-left: auto; font-size: 10.5px; color: var(--fg-faint); }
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
.act.default { color: var(--accent); background: var(--accent-soft); }
.act.start { color: var(--ok); background: var(--ok-soft); }
.act.stop { margin-left: auto; color: var(--bad); background: var(--bad-soft); }
.act.muted {
  color: var(--fg-faint);
  background: transparent;
  border-style: dashed;
  cursor: default;
}
.act.muted:hover { border-color: var(--border-faint); }

/* 2026-12-28 小屏：工具栏统计换行、卡片单列、头部标签不再挤压 */
@media (max-width: 720px) {
  .agent-toolbar { flex-wrap: wrap; gap: 6px 10px; margin: 0 0 10px; }
  .tool-refresh, .tool-meta { white-space: nowrap; }
  .tool-stats { margin-left: 0; flex: 1 1 100%; flex-wrap: wrap; gap: 5px 14px; }
  .agent-grid { grid-template-columns: minmax(0, 1fr); gap: 10px; }
  .agent-card { min-height: 0; padding: 13px 12px 12px; }
  .agent-head { flex-wrap: wrap; align-items: flex-start; }
  .agent-name { flex: 1 1 auto; flex-wrap: wrap; row-gap: 0; }
  .route-toggle { margin-left: auto; white-space: nowrap; }
  .agent-state { margin-top: 8px; }
  .checkin-row { flex-wrap: wrap; }
  .checkin-row small { margin-left: 0; white-space: normal; }
  .auto-checkin-row { align-items: flex-start; flex-wrap: wrap; }
  .auto-checkin-row small { margin-left: 0; flex-basis: 100%; white-space: normal; padding-left: 20px; }
  .agent-actions { flex-wrap: wrap; gap: 5px; }
  .act.stop { margin-left: 0; }
  .discovery summary { flex-wrap: wrap; }
  .disc-rescan { margin-left: 0; }
  .disc-grid { grid-template-columns: minmax(0, 1fr); }
}
</style>
