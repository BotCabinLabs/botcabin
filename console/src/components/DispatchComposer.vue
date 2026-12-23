<template>
  <!-- 唯一派发输入框(2026-12-14): 首页与"高级派发"合并后只剩这一套。
       执行体/模型/档位/技能/附件全部在这一个框里完成, 不再跳到第二个相同界面。 -->
  <div class="composer-wrap" :class="{ drag: dragDepth > 0 }"
       @dragenter.prevent="onDragEnter"
       @dragover.prevent
       @dragleave="onDragLeave"
       @drop.prevent="onDrop">
    <div class="dc" :class="{ focus: focused, pulse: pulsing }">
      <textarea ref="ta" v-model="text" rows="1"
                placeholder="描述任务，输入 @ 指定执行体，或输入 / 调命令…"
                @focus="focused = true" @blur="focused = false"
                @keydown="onKeydown"
                @input="onTextInput" @click="syncCaret" @keyup="syncCaret"
                @keydown.enter.exact="onEnter" @paste="onPaste"></textarea>

      <!-- @ 执行体面板(2026-12-21): 首页/新建任务 —— 选中即把本单交给该执行体 -->
      <AgentMentionPanel v-if="atOpen" :items="atMatches" :selected="atSel"
                         @pick="pickAgent" @hover="i => (atSel = i)" />

      <!-- 斜杠命令面板: 本地命令 + 当前执行体的技能 -->
      <div v-if="cmdOpen && cmdMatches.length" class="cmd-panel" role="listbox">
        <div class="cmd-head">
          命令 <span class="cmd-hint">↑↓ 选择 · Enter 执行 · Esc 关闭</span>
        </div>
        <button v-for="(c, i) in cmdMatches" :key="c.kind + c.name"
                class="cmd-item" :class="{ on: i === cmdSel }" role="option"
                :aria-selected="i === cmdSel"
                @mousedown.prevent="pickCommand(c)">
          <span class="cmd-name">{{ c.kind === 'local' ? '/' + c.name : c.name }}</span>
          <span class="cmd-desc">{{ c.desc }}</span>
        </button>
      </div>

      <!-- 命令输出: 本地命令的结果(不发任务) -->
      <div v-if="cmdResult" class="cmd-result" :class="cmdResult.ok ? 'ok' : 'bad'">
        <div class="cr-head">
          <b>{{ cmdResult.title }}</b>
          <button class="cr-x" type="button" aria-label="关闭命令输出"
                  @click="cmdResult = null">×</button>
        </div>
        <pre class="cr-body">{{ (cmdResult.lines || []).join('\n') }}</pre>
      </div>

      <div v-if="attachments.length" class="att-chips">
        <span v-for="a in attachments" :key="a.path" class="att-chip" :title="a.path">
          <AppIcon name="file" :size="13" />
          <span class="att-name">{{ a.name }}</span>
          <button class="att-x" type="button" aria-label="移除附件"
                  @click="removeAttachment(a.path)">×</button>
        </span>
      </div>

      <div class="dc-foot">
        <input ref="fileInput" type="file" multiple hidden @change="onFiles">
        <!-- 左组: 附件 + 技能 -->
        <div class="dc-left">
          <button class="icon-chip" type="button" :disabled="uploading"
                  title="添加附件（也可以把文件拖进来，或直接粘贴图片）"
                  @click="fileInput && fileInput.click()">
            <AppIcon name="plus" :size="14" />
            <span>{{ uploading ? '上传中…' : '附件' }}</span>
          </button>
          <MenuPicker v-if="skillSupported" v-model="skill"
                      :options="skillOptions" label="技能"
                      title="挑一个技能；任务正文会作为它的参数"
                      searchable allow-custom clearable align="left" width="340px"
                      :custom-label="customSkillLabel"
                      empty-text="没有匹配的技能，输入名称可直接使用">
            <template #icon><AppIcon name="spark" :size="13" /></template>
          </MenuPicker>
        </div>

        <!-- 右组: 执行体 / 模型 / 本单参数 / 发送 -->
        <div class="dc-right">
          <MenuPicker v-model="agent" :options="agentOptions" label="自动路由"
                      title="直接指定执行体；不改就自动路由"
                      align="right" width="250px" />
          <MenuPicker v-if="catalog.length" v-model="model" :options="modelOptions"
                      label="模型·自动" :title="modelTitle" searchable
                      align="right" width="380px" />
          <div class="pp-wrap" ref="ppWrap">
            <button v-if="paramRows" class="icon-chip params-btn"
                    :class="{ active: paramCount }" type="button"
                    :aria-expanded="paramsOpen"
                    title="本单的推理 / 模式 / 上下文 / 思考 / Max"
                    @click="toggleParams">
              <AppIcon name="sliders" :size="14" />
              <span class="pp-btn-label">{{ paramLabel }}</span>
              <span v-if="paramCount" class="pcount">{{ paramCount }}</span>
            </button>
            <!-- 参数浮层: 只作用于这一单, 默认全部交给产品 -->
            <div v-if="paramsOpen" class="params-pop" :class="paramsDir" role="dialog"
                 aria-label="本单参数" @mousedown.stop>
              <div class="pp-head">
                <span>本单参数</span>
                <button v-if="paramCount" class="pp-reset" type="button"
                        @click="resetParams">恢复默认</button>
              </div>
              <div v-if="effortOpts.length" class="pp-row" :title="effortTitle">
                <span class="pp-label">推理</span>
                <div class="pp-seg">
                  <button type="button" :class="{ on: !effort }"
                          @click="effort = ''">自动</button>
                  <button v-for="o in effortOpts" :key="o.v" type="button"
                          :class="{ on: effort === o.v }"
                          @click="effort = o.v">{{ o.l }}</button>
                </div>
              </div>
              <div v-if="modeOpts.length" class="pp-row">
                <span class="pp-label">模式</span>
                <div class="pp-seg">
                  <button type="button" :class="{ on: !mode }"
                          @click="mode = ''">默认</button>
                  <button v-for="m in modeOpts" :key="m" type="button"
                          :class="{ on: mode === m }"
                          @click="mode = m">{{ m }}</button>
                </div>
              </div>
              <div v-if="ctxTierOpts.length" class="pp-row">
                <span class="pp-label">上下文</span>
                <div class="pp-seg">
                  <button type="button" :class="{ on: !contextTier }"
                          @click="contextTier = ''">默认</button>
                  <button v-for="t in ctxTierOpts" :key="t" type="button"
                          :class="{ on: contextTier === t }"
                          @click="contextTier = t">
                    {{ t }}<i v-if="t === (modelRow.context_default || '')"
                              class="pp-def">默认</i>
                  </button>
                </div>
              </div>
              <div v-if="thinkOpts.length" class="pp-row">
                <span class="pp-label">思考</span>
                <div class="pp-seg">
                  <button type="button" :class="{ on: !thinkingLevel }"
                          @click="thinkingLevel = ''">默认</button>
                  <button v-for="t in thinkOpts" :key="t" type="button"
                          :class="{ on: thinkingLevel === t }"
                          @click="thinkingLevel = t">{{ t }}</button>
                </div>
              </div>
              <div v-if="maxSwitch" class="pp-row">
                <span class="pp-label">Max</span>
                <button type="button" class="pp-switch" role="switch"
                        :aria-checked="maxMode" :class="{ on: maxMode }"
                        @click="maxMode = !maxMode">
                  <span class="knob"></span>{{ maxMode ? '开' : '关' }}
                </button>
              </div>
              <div class="pp-note">
                只作用于这一单；更高档位单轮更费积分，产品侧也可能限制。
              </div>
            </div>
          </div>
          <button class="send" :class="{ busy: dispatching }"
                  :disabled="!canSend" :title="sendTitle"
                  aria-label="发送（Enter）" @click="doDispatch">
            <span v-if="dispatching" class="send-word">受理中…</span>
            <span v-else class="send-ico" aria-hidden="true">↑</span>
          </button>
        </div>
        <span class="dc-hint">Enter 发送 · Shift+Enter 换行 · / 命令 · @ 执行体
          <router-link class="dc-hint-link" :to="{ path: '/help', query: { section: 'keys' } }"
                       title="打开帮助页的输入语法与快捷键（非输入态按 ?）">快捷键 ?</router-link>
        </span>
      </div>

      <div v-if="text.length" class="size-row" :class="{ warn: overCap }" :title="sizeTitle">
        {{ sizeHint }}
      </div>
      <div v-if="overCap" class="dc-msg bad">{{ overCapMsg }}</div>
      <div v-if="skillSupported && skill.trim() && skillInfo" class="skill-hint">
        <span class="sh-kind" :class="'k-' + (skillInfo.kind || 'skill')">{{ kindLabel(skillInfo.kind) }}</span>
        <span class="sh-name">{{ skillInfo.name }}</span>
        <span class="sh-desc" :title="skillInfo.desc">{{ skillInfo.desc || '（菜单未提供描述）' }}</span>
        <span class="sh-args">参数：{{ skillInfo.args || '任务正文（自然语言要求）' }}</span>
        <span v-for="t in (skillInfo.tags || [])" :key="t" class="sh-tag" :class="'t-' + t">
          {{ tagLabel(t) }}
        </span>
      </div>
      <div v-else-if="skillSupported && skill.trim()" class="skill-hint unknown">
        「{{ skill.trim() }}」不在该执行体的技能目录里，仍会按名称尝试调用。
      </div>
      <div v-if="msg" class="dc-msg" :class="ok ? 'ok' : 'bad'">{{ msg }}</div>
    </div>
    <div v-if="dragDepth > 0" class="drop-mask" aria-hidden="true">
      <span>松开即添加附件</span>
    </div>
  </div>
</template>

<script setup>
import { ref, computed, onMounted, onBeforeUnmount, watch, nextTick } from 'vue'
import { api } from '../api.js'
import AppIcon from './AppIcon.vue'
import MenuPicker from './MenuPicker.vue'
import AgentMentionPanel from './AgentMentionPanel.vue'
import {
  mentionQuery, removeMention, filterAgentChoices,
  loadRecentAgents, rememberAgent, orderByRecent, agentStateOfPhase
} from '../utils/mention.js'
import { agentLabel } from '../utils/agents.js'
import {
  agentKind, agentMenuDesc, agentPhase, agentStatusHint
} from '../utils/agentStatus.js'
import { explainError } from '../utils/errors.js'
import { confirmAction, toast } from '../feedback.js'

const emit = defineEmits(['dispatched'])

const text = ref('')
const agent = ref('')
const effort = ref('')
const model = ref('')
const focused = ref(false)
const pulsing = ref(false)
const catalogs = ref({})
const caps = ref({})
const roster = ref([])
const dispatching = ref(false)
const uploading = ref(false)
const msg = ref('')
const ok = ref(false)
const ta = ref(null)
const fileInput = ref(null)
const attachments = ref([])
const skill = ref('')
const mode = ref('')
const contextTier = ref('')
const thinkingLevel = ref('')
const maxMode = ref(false)
const dragDepth = ref(0)
const paramsOpen = ref(false)
const paramsDir = ref('up')
const ppWrap = ref(null)
const agentList = ['workbuddy', 'codebuddy', 'trae', 'doubao', 'doubaowork',
  'qwenwork', 'deepseek-harness', 'opencode', 'openai-compat']

const agentCaps = computed(() => caps.value[agent.value] || null)
const modeOpts = computed(() => (agentCaps.value && agentCaps.value.modes) || [])

// 产品档位: 驱动声明能切 + 选中的模型确实有多档, 两个条件同时满足才显示
const tierSwitch = computed(() =>
  (agentCaps.value && agentCaps.value.tier_controls &&
   agentCaps.value.tier_controls.switch) || {})
const modelRow = computed(() =>
  (model.value && catalog.value.find(m => m.id === model.value)) || null)
const ctxTierOpts = computed(() => {
  if (!tierSwitch.value.context || !modelRow.value) return []
  const t = modelRow.value.context_tiers || []
  return t.length > 1 ? t : []
})
const thinkOpts = computed(() => {
  if (!tierSwitch.value.thinking || !modelRow.value) return []
  const t = (modelRow.value.reasoning && modelRow.value.reasoning.product &&
             modelRow.value.reasoning.product.levels) || []
  return t.length > 1 ? t : []
})
const maxSwitch = computed(() =>
  !!(tierSwitch.value.max && modelRow.value && modelRow.value.max_mode))

// 档位偏好记忆: 按「执行体|模型」记住上次选的档位, 只在本机 localStorage
const TIER_PREF_KEY = 'bc.tierPrefs'
function tierPrefKey() {
  return `${agent.value || ''}|${model.value || ''}`
}
function loadTierPrefs() {
  try { return JSON.parse(localStorage.getItem(TIER_PREF_KEY) || '{}') } catch { return {} }
}
function saveTierPref() {
  if (!agent.value || !model.value) return
  try {
    const all = loadTierPrefs()
    all[tierPrefKey()] = { context: contextTier.value, thinking: thinkingLevel.value }
    localStorage.setItem(TIER_PREF_KEY, JSON.stringify(all))
  } catch { /* 隐私模式 */ }
}
function applyTierPref() {
  if (!agent.value || !model.value) return
  const pref = loadTierPrefs()[tierPrefKey()] || {}
  if (pref.context && ctxTierOpts.value.includes(pref.context)) {
    contextTier.value = pref.context
  }
  if (pref.thinking && thinkOpts.value.includes(pref.thinking)) {
    thinkingLevel.value = pref.thinking
  }
}
watch([model, agent], () => {
  if (!ctxTierOpts.value.includes(contextTier.value)) contextTier.value = ''
  if (!thinkOpts.value.includes(thinkingLevel.value)) thinkingLevel.value = ''
  if (!maxSwitch.value) maxMode.value = false
  nextTick(applyTierPref)
})
watch([contextTier, thinkingLevel], saveTierPref)

const skillSupported = computed(() =>
  !!(agentCaps.value && agentCaps.value.skills &&
     agentCaps.value.skills.supported &&
     agentCaps.value.skills.invoke !== false))
const catalog = computed(() => {
  const d = agentCaps.value
  if (d && Array.isArray(d.models_detail) && d.models_detail.length) {
    return d.models_detail
  }
  return catalogs.value[agent.value] || []
})

const POW_LABELS = { 65536: '64k', 131072: '128k', 262144: '256k',
  393216: '384k', 524288: '512k', 983040: '960k' }
const fmtCtx = c => !c ? '' : c >= 1000000 ? Math.round(c / 1000000) + 'M'
  : POW_LABELS[c] || (c >= 1000 ? Math.round(c / 1000) + 'k' : String(c))
const modelTitle = computed(() => catalog.value.length
  ? '该执行体的模型目录（悬停看产品给的上下文档位 / 思考强度 · 计费倍率）'
  : '该执行体暂无模型目录, 由路由自动选档')

const agentOptions = computed(() => {
  // 已下线的历史执行体不进入新任务选择器。
  const hidden = new Set(['doubaox'])
  // 统一来源: 后端 roster(支持表 + 注册表 + 实际可用性); 未加载时用内置名单兜底。
  // 支持表内 7 个执行体始终列出; 额外插件/实验执行体仅在已启用时列出。
  let rows = roster.value.filter(a => !hidden.has(a.name) && (
    a.supported || a.plugin || (a.enabled && a.phase === 'ready')))
  if (!rows.length) {
    const known = new Set(agentList)
    const extra = Object.keys(caps.value).filter(a => !known.has(a) && !hidden.has(a))
    rows = [...agentList, ...extra].map(name => ({
      name, label: agentLabel(name), phase: '',
      kind: (name === 'deepseek-harness' || name === 'opencode') ? 'cli' : 'gui',
    }))
  }
  return [
    { value: '', label: '自动路由', desc: '按任务挑最合适的执行体', hint: '推荐' },
    ...rows.map(a => {
      const c = caps.value[a.name] || null
      const n = (c && Array.isArray(c.models_detail)) ? c.models_detail.length : 0
      const phase = agentPhase(a)
      const bad = phase === 'missing' || phase === 'disabled'
      const comp = a.compat || {}
      const verHint = comp.state && !['tested', 'missing'].includes(comp.state)
        ? (comp.state === 'unknown' ? '版本未知' : '版本待验证') : ''
      const hint = [n ? `${n} 模型` : '', verHint].filter(Boolean).join(' · ')
      return {
        value: a.name,
        label: a.label || agentLabel(a.name),
        desc: a.phase ? agentMenuDesc(a) : '',
        title: [a.phase ? agentStatusHint(a) : '', comp.note || ''].filter(Boolean).join('；'),
        phase: a.phase || '',
        state: agentStateOfPhase(a.phase),
        kind: agentKind(a),
        disabled: bad,
        hint
      }
    })
  ]
})
function modelDesc(m) {
  const bits = []
  const tiers = m.context_tiers || []
  if (tiers.length) {
    bits.push('上下文 ' + tiers.join('/')
      + (tiers.length > 1 && m.context_default ? `（默认 ${m.context_default}）` : ''))
  } else if (m.context) {
    bits.push('上下文 ' + fmtCtx(m.context))
  }
  const r = m.reasoning || {}
  let lv = (r.product && r.product.levels) || []
  if (!lv.length && r.mode === 'independent') lv = r.levels || []
  if (lv.length) bits.push('思考 ' + lv.join('/'))
  if (m.max_mode) bits.push('Max ' + m.max_mode)
  if (m.max_output) bits.push('输出 ' + fmtCtx(m.max_output))
  if (m.free) bits.push('免费')
  if (m.blocked) bits.push(m.blocked.reason || '当前不可用')
  return bits.join(' · ')
}
const modelOptions = computed(() => [
  { value: '', label: '自动', desc: '交给执行体/路由决定', hint: '推荐' },
  ...catalog.value.map(m => ({
    value: m.id,
    label: m.display,
    desc: modelDesc(m),
    hint: m.credits || '',
    title: modelTip(m),
    disabled: !!m.blocked
  }))
])
const skillOptions = computed(() => skillItems.value.map(s => ({
  value: s.name,
  label: s.name,
  desc: s.desc || '（菜单未提供描述）',
  hint: [kindLabel(s.kind), (s.tags || []).map(tagLabel).join('·')]
    .filter(Boolean).join(' · ')
})))
function customSkillLabel(q) { return `按名称使用「${q}」` }

const paramRows = computed(() => !!(effortOpts.value.length || modeOpts.value.length
  || ctxTierOpts.value.length || thinkOpts.value.length || maxSwitch.value))
const paramCount = computed(() => (effort.value ? 1 : 0) + (mode.value ? 1 : 0)
  + (contextTier.value ? 1 : 0) + (thinkingLevel.value ? 1 : 0)
  + (maxMode.value ? 1 : 0))
const paramLabel = computed(() => {
  if (!paramCount.value) return '参数'
  const eff = (effortOpts.value.find(o => o.v === effort.value) || {}).l || ''
  const bits = [contextTier.value, thinkingLevel.value,
    eff.split(' ')[0], mode.value, maxMode.value ? 'Max' : '']
    .filter(Boolean).slice(0, 2)
  return bits.join(' · ')
})
function resetParams() {
  effort.value = ''
  mode.value = ''
  contextTier.value = ''
  thinkingLevel.value = ''
  maxMode.value = false
}
const canSend = computed(() =>
  !!text.value.trim() && !overCap.value && !dispatching.value && !uploading.value)
const sendTitle = computed(() => overCap.value ? '超出输入上限，不会发送'
  : uploading.value ? '附件还在上传'
  : dispatching.value ? '已受理，等待执行体接单'
  : '发送（Enter；Shift+Enter 换行）')

function modelTip(m) {
  const bits = []
  const tiers = m.context_tiers || []
  if (tiers.length) {
    bits.push('上下文档位 ' + tiers.join(' / ') + (tiers.length > 1
      ? '（默认 ' + m.context_default + '，切高档更费积分）' : ''))
  } else if (m.context) {
    bits.push('上下文 ' + fmtCtx(m.context))
  } else {
    bits.push(m.max_mode ? '上下文 不开 Max 时产品未标' : '上下文未标')
  }
  if (m.max_mode) bits.push('可开 Max → ' + m.max_mode + '（更费积分）')
  const r = m.reasoning || {}
  const think = r.product || {}
  let lv = think.levels || []
  if (!lv.length && r.mode === 'independent') lv = r.levels || []
  if (lv.length) {
    const labels = (r.mode === 'independent' && r.labels && r.labels.length)
      ? r.labels : lv
    bits.push('推理档 ' + labels.join('/') +
      (think.driven || r.mode === 'independent' ? '' : '（仅展示，未接入切换）'))
  } else if (think.read) {
    bits.push('推理档 产品不提供')
  } else if (r.note) {
    bits.push(r.note)
  }
  if (m.vendor_context) bits.push('厂商口径 ' + fmtCtx(m.vendor_context))
  if (m.max_output) bits.push('最大输出 ' + fmtCtx(m.max_output))
  if (m.vision === true) bits.push('支持图片')
  else if (m.vision === false) bits.push('仅文本')
  if (m.note) bits.push(m.note)
  if (m.product_note) bits.push(m.product_note)
  if (m.blocked) bits.push(m.blocked.reason || '当前不可用')
  return bits.join(' · ') || '参数未公开'
}

const fmtNum = x => Number(x || 0).toLocaleString('en-US')
const limits = computed(() => (agentCaps.value && agentCaps.value.limits) || {})
const overCap = computed(() => {
  const cap = limits.value.input_chars
  return !!(cap && limits.value.input_chars_kind === 'hard_cap'
    && text.value.length > Number(cap))
})
const sizeHint = computed(() => {
  const n = fmtNum(text.value.length)
  const lim = limits.value
  if (lim.input_chars_kind === 'hard_cap') return `${n} / ${fmtNum(lim.input_chars)} 字`
  if (lim.input_chars_kind === 'at_least') {
    return `${n} 字 · 实测可发到 ${fmtNum(lim.input_chars)} 字以上`
  }
  return agent.value ? `${n} 字 · 输入上限未测` : `${n} 字 · 自动路由`
})
const sizeTitle = computed(() => limits.value.note || '输入框上限尚未实测')
const overCapMsg = computed(() => '已超出 ' + agentLabel(agent.value) + ' 输入框上限 '
  + fmtNum(limits.value.input_chars)
  + ' 字 —— 超出部分会被静默截断，所以不会发送。请拆成几段分次发送，或把内容存成文件后用「＋ 附件」。')

const EFFORT_OPTS = {
  workbuddy: [
    { v: 'low', l: '快速 0.15x' },
    { v: 'medium', l: '均衡 0.50x' },
    { v: 'high', l: '极致 1.00x' }
  ]
}
const NO_EFFORT = new Set(['trae', 'codebuddy',
  'qwenwork', 'deepseek-harness', 'opencode'])
const effortOpts = computed(() => {
  if (agentCaps.value && agentCaps.value.blocked) return []
  const m = catalog.value.find(x => x.id === model.value)
  if (m) {
    if (m.blocked) return []
    const r = m.reasoning || {}
    if (r.mode === 'independent' && (r.levels || []).length) {
      return r.levels.filter(x => x !== 'none')
        .map((x, i) => ({ v: x, l: (r.labels || [])[i] || x }))
    }
    return []
  }
  if (NO_EFFORT.has(agent.value) || agent.value === 'doubao') return []
  return EFFORT_OPTS[agent.value] || []
})
const effortTitle = computed(() => {
  const m = catalog.value.find(x => x.id === model.value)
  if (m) {
    if (m.blocked) return m.blocked.reason || '该模型当前不可用'
    const r = m.reasoning || {}
    const labels = r.labels || []
    return r.mode === 'independent' && labels.length
      ? `该模型可用推理档：${labels.join(' / ')}`
      : '该模型没有独立推理档'
  }
  return agent.value === 'workbuddy' ? 'WB 模型档位（快速/均衡/极致）'
    : '先选模型，再按该模型支持的推理档显示'
})
watch(effortOpts, (opts) => { if (!opts.length) effort.value = '' })
watch(model, () => {
  if (!effortOpts.value.some(o => o.v === effort.value)) effort.value = ''
})
watch(agent, () => {
  if (!catalog.value.some(m => m.id === model.value)) model.value = ''
  if (!effortOpts.value.some(o => o.v === effort.value)) effort.value = ''
  if (!modeOpts.value.includes(mode.value)) mode.value = ''
  if (!skillSupported.value) skill.value = ''
})

const skillItems = computed(() => {
  const s = agentCaps.value && agentCaps.value.skills
  if (s && Array.isArray(s.items) && s.items.length) return s.items
  return (s && s.examples || []).map(name => ({ name, kind: 'skill' }))
})
const KIND_LABEL = { skill: '技能', command: '指令', plugin: '插件' }
const TAG_LABEL = {
  payment: '涉及付款',
  external: '有外部操作',
  system: '会操作电脑/浏览器',
  ide: '需要 IDE 上下文',
}
function kindLabel(k) { return KIND_LABEL[k] || '技能' }
function tagLabel(t) { return TAG_LABEL[t] || t }
function skillOptionLabel(s) {
  const bits = [kindLabel(s.kind)]
  if (s.args) bits.push('参数 ' + s.args)
  if (s.tags && s.tags.length) bits.push(s.tags.map(tagLabel).join('·'))
  return bits.join(' · ')
}
const skillName = computed(() => skill.value.trim().replace(/^\/+/, ''))
const skillInfo = computed(() =>
  skillName.value
    ? (skillItems.value.find(s => s.name === skillName.value) || null)
    : null)
const SKILL_RISK_TAGS = ['payment', 'external', 'system']

function onEnter(e) {
  if (e.isComposing || e.keyCode === 229) return
  if (e.defaultPrevented) return          // @ 面板的 Enter 已在 onKeydown 里处理(选定执行体)
  if (cmdOpen.value && cmdMatches.value.length) return
  e.preventDefault()
  if (handleSlash()) return
  doDispatch()
}

// ---------------- @ 执行体提及(2026-12-21) ----------------
// 输入 @ → 弹出已安装/支持的执行体(与页脚执行体选择器同一份名单);
// 继续输入按 名称/机器名 过滤; ↑↓ 选择, Enter/Tab 或点击选定, Esc 关闭。
// 选定后把 @token 从正文里移除, 并把本单执行体设为它(与页脚 MenuPicker 同一状态)。
const caretPos = ref(0)
const atClosed = ref(false)
const atSel = ref(0)
const recentAgents = ref(loadRecentAgents())
const atHit = computed(() => atClosed.value ? null : mentionQuery(text.value, caretPos.value))
const atMatches = computed(() => {
  const h = atHit.value
  if (!h) return []
  const choices = agentOptions.value.filter(o => o.value && !o.disabled).map(o => {
    // 面板已有在线/离线徽标，说明行只留状态之外的补充信息
    let desc = o.desc || ''
    if (o.phase === 'ready') desc = o.kind === 'cli' ? '后台运行' : '就绪'
    else if (o.phase === 'stopped') desc = '已安装 · 未启动（派发时自动拉起）'
    return { ...o, desc }
  })
  const filtered = filterAgentChoices(choices, h.query)
  return orderByRecent(filtered, recentAgents.value)
    .map(c => ({ ...c, recent: recentAgents.value.includes(c.value) }))
})
const atOpen = computed(() => !!(atHit.value && atMatches.value.length))
// 只在 @ 查询串变化时重置选中项; 名单后台刷新(20s roster/catalog)重算 atMatches 时不跳回第一项
watch(() => (atHit.value ? atHit.value.query : null), () => { atSel.value = 0 })
watch(atMatches, (list) => { if (atSel.value >= list.length) atSel.value = 0 })

function onTextInput(e) {
  caretPos.value = (e && e.target && e.target.selectionStart) || 0
  atClosed.value = false
}
function syncCaret(e) {
  caretPos.value = (e && e.target && e.target.selectionStart) || 0
}
function pickAgent(a) {
  const h = atHit.value
  if (!h || !a) return
  const r = removeMention(text.value, h.start, h.end)
  atClosed.value = true
  text.value = r.text
  caretPos.value = r.caret
  const same = agent.value === a.value
  agent.value = a.value
  recentAgents.value = rememberAgent(a.value)
  nextTick(() => {
    const el = ta.value
    if (el) {
      el.focus()
      try { el.setSelectionRange(r.caret, r.caret) } catch (err) { /* 老浏览器 */ }
    }
    autogrow()
  })
  if (!same) toast(`已指定执行体：${a.label}`, 'success')
}

// ---------------- 斜杠命令 ----------------
const cmdList = ref([])
const cmdClosed = ref(false)
const cmdSel = ref(0)
const cmdResult = ref(null)

const cmdMatches = computed(() => {
  const s = text.value
  if (!s.startsWith('/')) return []
  const q = s.slice(1).toLowerCase()
  if (/[\s\n]/.test(q)) return []
  const out = []
  for (const c of cmdList.value) {
    const hit = !q || c.name.toLowerCase().startsWith(q)
      || (c.aliases || []).some(a => a.toLowerCase().startsWith(q))
    if (hit) {
      out.push({ kind: 'local', name: c.name, args: c.args || '',
                 desc: (c.args ? c.args + ' · ' : '') + c.desc })
    }
  }
  for (const it of skillItems.value) {
    if (!q || (it.name || '').toLowerCase().startsWith(q)) {
      out.push({ kind: 'skill', name: it.name, desc: skillOptionLabel(it) })
    }
  }
  return out.slice(0, 12)
})

const cmdOpen = computed(() =>
  !cmdClosed.value && cmdMatches.value.length > 0)

watch(() => text.value, (v) => {
  cmdClosed.value = false
  if (v.startsWith('/') && !cmdList.value.length) loadCommands()
})
watch(cmdMatches, () => { cmdSel.value = 0 })

async function loadCommands() {
  try {
    const r = await api.consoleCommands()
    cmdList.value = r.commands || []
  } catch { /* 命令表读不到时只显示技能 */ }
}

function parseSlash(s) {
  const m = /^\/([^\s]+)(?:\s+([\s\S]*))?$/.exec((s || '').trim())
  return m ? { name: m[1], rest: (m[2] || '').trim() } : null
}
function findLocal(name) {
  const q = (name || '').toLowerCase()
  return cmdList.value.find(c => c.name.toLowerCase() === q ||
    (c.aliases || []).some(a => a.toLowerCase() === q)) || null
}
function findSkill(name) {
  const q = (name || '').toLowerCase()
  return skillItems.value.find(s => (s.name || '').toLowerCase() === q) || null
}
function handleSlash() {
  const sl = parseSlash(text.value)
  if (!sl) return false
  const lc = findLocal(sl.name)
  if (lc) { runCommand(text.value.trim()); return true }
  const sk = findSkill(sl.name)
  if (sk && skillSupported.value) {
    skill.value = sk.name
    text.value = sl.rest
    cmdClosed.value = true
    toast(`技能「${sk.name}」已选，正文会作为参数`)
    return true
  }
  return false
}

function onKeydown(e) {
  if (atOpen.value) {
    const n = atMatches.value.length
    if (e.key === 'ArrowDown') {
      e.preventDefault()
      atSel.value = (atSel.value + 1) % n
    } else if (e.key === 'ArrowUp') {
      e.preventDefault()
      atSel.value = (atSel.value - 1 + n) % n
    } else if (e.key === 'Escape') {
      e.preventDefault()
      atClosed.value = true
    } else if ((e.key === 'Enter' || e.key === 'Tab') && !e.isComposing) {
      e.preventDefault()
      e.stopPropagation()
      pickAgent(atMatches.value[atSel.value])
    }
    return
  }
  if (!cmdOpen.value || !cmdMatches.value.length) return
  if (e.key === 'ArrowDown') {
    e.preventDefault()
    cmdSel.value = (cmdSel.value + 1) % cmdMatches.value.length
  } else if (e.key === 'ArrowUp') {
    e.preventDefault()
    cmdSel.value = (cmdSel.value - 1 + cmdMatches.value.length) % cmdMatches.value.length
  } else if (e.key === 'Escape') {
    e.preventDefault()
    cmdClosed.value = true
  } else if (e.key === 'Enter' && !e.isComposing) {
    e.preventDefault()
    e.stopPropagation()
    const c = cmdMatches.value[cmdSel.value]
    if (c) pickCommand(c)
  }
}

function pickCommand(c) {
  cmdClosed.value = true
  if (c.kind === 'skill') {
    skill.value = c.name
    text.value = ''
    if (ta.value) ta.value.focus()
    toast(`技能「${c.name}」已选，正文会作为参数`)
    return
  }
  if (c.args) {
    text.value = '/' + c.name + ' '
    nextTick(() => { if (ta.value) ta.value.focus() })
    return
  }
  runCommand('/' + c.name)
}

async function runCommand(line) {
  cmdClosed.value = true
  cmdResult.value = { ok: true, title: '执行中…', lines: [line] }
  try {
    const r = await api.consoleCommand(line)
    cmdResult.value = r
    if (r.ok) text.value = ''
  } catch (e) {
    cmdResult.value = { ok: false, title: '命令失败',
                        lines: [explainError(e, '命令执行失败').message] }
  }
}

async function doDispatch() {
  const t = text.value.trim()
  if (!t || dispatching.value || uploading.value) return
  if (agent.value) {
    const row = roster.value.find(a => a.name === agent.value)
    if (row && (row.phase === 'missing' || row.phase === 'disabled')) {
      ok.value = false
      msg.value = row.phase === 'missing'
        ? `${row.label || agentLabel(row.name)} 未安装，请先安装或改回自动路由`
        : `${row.label || agentLabel(row.name)} 已停用路由，请到执行体页启用或改回自动路由`
      return
    }
  }
  const info = skillInfo.value
  const risky = info ? (info.tags || []).filter(x => SKILL_RISK_TAGS.includes(x)) : []
  if (risky.length) {
    const yes = await confirmAction({
      title: '确认调用技能「' + info.name + '」',
      message: (info.desc || '') +
        '\n\n这个技能' + risky.map(tagLabel).join('，') + '，执行体将代表你完成操作。' +
        (info.args ? '\n参数：' + info.args : '\n参数：任务正文（自然语言要求）'),
      confirmLabel: '确认调用',
    })
    if (!yes) return
  }
  dispatching.value = true
  msg.value = ''
  try {
    const r = await api.dispatch(
      t, agent.value || undefined, effort.value || undefined,
      model.value || undefined,
      attachments.value.map(a => a.path),
      skillName.value || undefined, mode.value || undefined,
      { context_tier: contextTier.value || undefined,
        thinking_level: thinkingLevel.value || undefined,
        max_mode: maxSwitch.value ? maxMode.value : undefined })
    ok.value = r.ok !== false && r.get_ok !== false
    if (ok.value) {
      msg.value = '已受理,执行进度可在任务中心跟踪'
      text.value = ''
      attachments.value = []
      if (agent.value) recentAgents.value = rememberAgent(agent.value)
      skill.value = ''
      paramsOpen.value = false
      emit('dispatched', r.task_id || '')
    } else {
      msg.value = r.message || '受理失败'
    }
  } catch (e) {
    ok.value = false
    msg.value = explainError(e, '任务受理失败').message
  } finally { dispatching.value = false }
}

async function uploadFiles(files) {
  const list = Array.from(files || [])
  if (!list.length || uploading.value) return
  uploading.value = true
  try {
    for (const f of list) {
      const r = await api.upload(f)
      if (r && r.ok !== false && r.path) {
        attachments.value.push({ path: r.path, name: r.name || f.name })
      } else {
        msg.value = (r && r.message) || `附件上传失败: ${f.name}`
        ok.value = false
      }
    }
  } catch (err) {
    ok.value = false
    msg.value = explainError(err, '附件上传失败').message
  } finally {
    uploading.value = false
  }
}

async function onFiles(e) {
  await uploadFiles((e.target && e.target.files) || [])
  if (fileInput.value) fileInput.value.value = ''
}

function onDragEnter(e) {
  const types = Array.from((e.dataTransfer && e.dataTransfer.types) || [])
  if (!types.includes('Files')) return
  dragDepth.value++
}
function onDrop(e) {
  dragDepth.value = 0
  const files = (e.dataTransfer && e.dataTransfer.files) || []
  if (files.length) uploadFiles(files)
}
function onDragLeave() { dragDepth.value = Math.max(0, dragDepth.value - 1) }
function onPaste(e) {
  const files = (e.clipboardData && e.clipboardData.files) || []
  if (!files.length) return
  e.preventDefault()
  uploadFiles(files)
}

function autogrow() {
  const el = ta.value
  if (!el) return
  const max = Math.round(window.innerHeight * 0.42)
  el.style.height = 'auto'
  el.style.height = Math.min(el.scrollHeight, max) + 'px'
  el.style.overflowY = el.scrollHeight > max ? 'auto' : 'hidden'
}
watch(text, () => nextTick(autogrow))

function positionParams() {
  const b = ppWrap.value && ppWrap.value.querySelector('.params-btn')
  if (!b) return
  const r = b.getBoundingClientRect()
  const above = r.top - 16
  const below = window.innerHeight - r.bottom - 16
  paramsDir.value = (above < 340 && below > above) ? 'down' : 'up'
}
function toggleParams() {
  if (paramsOpen.value) { paramsOpen.value = false; return }
  positionParams()
  paramsOpen.value = true
}
function onWinResize() {
  autogrow()
  if (paramsOpen.value) positionParams()
}
function onDocDown(e) {
  if (paramsOpen.value && ppWrap.value && !ppWrap.value.contains(e.target)) {
    paramsOpen.value = false
  }
}
function onDocKey(e) {
  if (e.key === 'Escape' && paramsOpen.value) paramsOpen.value = false
}
watch(paramRows, (v) => { if (!v) paramsOpen.value = false })

function removeAttachment(path) {
  attachments.value = attachments.value.filter(a => a.path !== path)
}

function focus() {
  if (ta.value) ta.value.focus()
  pulsing.value = false
  setTimeout(() => { pulsing.value = true }, 0)
  setTimeout(() => { pulsing.value = false }, 900)
}
function fill(t) {
  text.value = t
  nextTick(() => {
    autogrow()
    if (ta.value) ta.value.focus()
  })
}
defineExpose({ focus, fill })

let refreshTimer = null
let rosterTimer = null
onMounted(() => {
  loadCatalog()
  loadRoster()
  nextTick(autogrow)
  document.addEventListener('mousedown', onDocDown, true)
  document.addEventListener('keydown', onDocKey)
  window.addEventListener('resize', onWinResize)
  refreshTimer = setInterval(loadCatalog, 120000)
  rosterTimer = setInterval(loadRoster, 20000)
})
onBeforeUnmount(() => {
  if (refreshTimer) clearInterval(refreshTimer)
  if (rosterTimer) clearInterval(rosterTimer)
  document.removeEventListener('mousedown', onDocDown, true)
  document.removeEventListener('keydown', onDocKey)
  window.removeEventListener('resize', onWinResize)
})

async function loadRoster() {
  try {
    const r = await fetch('/api/agent-roster')
    if (r.ok) {
      const j = await r.json()
      roster.value = Array.isArray(j.agents) ? j.agents : []
    }
  } catch { /* roster 缺席时用内置名单/能力表兜底 */ }
}

async function loadCatalog() {
  try {
    const r2 = await fetch('/api/models')
    if (r2.ok) {
      const j = await r2.json()
      catalogs.value = Object.fromEntries(
        Object.entries(j.agents || {})
          .map(([k, v]) => [k, v.catalog || []]))
    }
  } catch { /* 目录缺席时模型下拉隐藏 */ }
  try {
    const r3 = await fetch('/api/capabilities')
    if (r3.ok) {
      const j3 = await r3.json()
      caps.value = j3.agents || {}
    }
  } catch { /* 能力缺席时附件/技能/模式控件隐藏 */ }
}
</script>

<style scoped>
.composer-wrap { position: relative; }
.dc {
  border: 1px solid var(--border);
  border-radius: 18px;
  background: var(--bg-card);
  padding: 16px 16px 10px;
  box-shadow: var(--shadow-panel), 0 1px 0 rgb(255 255 255 / .04) inset;
  transition: border-color var(--t), box-shadow var(--t);
}
.dc.focus {
  border-color: var(--accent-line);
  box-shadow: 0 0 0 3px var(--accent-fill), var(--shadow-panel);
}
.dc.pulse { animation: composerPulse .45s ease; }
@keyframes composerPulse {
  0% { box-shadow: 0 0 0 0 var(--accent-line); }
  100% { box-shadow: 0 0 0 8px transparent; }
}
.composer-wrap.drag .dc {
  border-color: var(--accent);
  border-style: dashed;
}
.drop-mask {
  position: absolute;
  inset: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  border-radius: 18px;
  background: color-mix(in oklab, var(--bg-card) 78%, transparent);
  border: 1px dashed var(--accent);
  color: var(--accent);
  font-size: 13px;
  font-weight: 600;
  pointer-events: none;
  z-index: 5;
}
.dc textarea {
  width: 100%;
  border: 0;
  outline: none;
  background: transparent;
  resize: none;
  color: var(--fg);
  font-size: 15px;
  line-height: 1.7;
  font-family: inherit;
  min-height: 52px;
  max-height: 42vh;
  overflow-y: hidden;
}
.dc textarea::placeholder { color: var(--fg-faint); }
.att-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  padding: 8px 0 2px;
}
.att-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  max-width: 260px;
  padding: 5px 9px;
  border-radius: 8px;
  border: 1px solid var(--border);
  background: var(--bg-elev);
  color: var(--fg-muted);
  font-size: 11.5px;
}
.att-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.att-x {
  border: 0;
  background: transparent;
  color: var(--fg-faint);
  cursor: pointer;
  font-size: 13px;
  line-height: 1;
  padding: 0 2px;
}
.att-x:hover { color: var(--bad); }
.dc-foot {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 10px;
  padding-top: 10px;
  border-top: 1px solid var(--border-faint);
  flex-wrap: wrap;
}
.dc-left, .dc-right {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  min-width: 0;
}
.dc-left { flex: 0 1 auto; }
.dc-right { flex: 0 1 auto; justify-content: flex-end; margin-left: auto; }
.dc-foot > .send { margin-left: 6px; flex: 0 0 auto; }
.dc-foot .dc-hint {
  flex: 1 0 100%;
  text-align: right;
  margin-top: 2px;
}
.dc-hint {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  text-align: right;
  font-size: 10.5px;
  color: var(--fg-faint);
}
.dc-hint-link {
  margin-left: 6px;
  color: var(--fg-muted);
  text-decoration: none;
}
.dc-hint-link:hover { color: var(--accent); }
.icon-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 6px 11px;
  border: 1px solid var(--border);
  border-radius: 99px;
  background: var(--bg-elev);
  color: var(--fg-muted);
  font: inherit;
  font-size: 11.5px;
  cursor: pointer;
  transition: border-color var(--t), color var(--t), background var(--t);
}
.icon-chip:hover:not(:disabled) { border-color: var(--border-strong); color: var(--fg); }
.icon-chip:disabled { opacity: .55; cursor: default; }
.icon-chip.active {
  color: var(--accent);
  border-color: var(--accent-line);
  background: var(--accent-fill);
}
.icon-chip:focus-visible { outline: 2px solid var(--accent-line); outline-offset: 2px; }
.pp-wrap { position: relative; display: inline-flex; }
.params-btn .pp-btn-label {
  max-width: 112px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.pcount {
  min-width: 15px;
  height: 15px;
  padding: 0 4px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border-radius: 99px;
  font-size: 9.5px;
  font-weight: 600;
  color: var(--on-accent);
  background: var(--accent);
}
.params-pop {
  position: absolute;
  bottom: calc(100% + 8px);
  right: 0;
  z-index: 60;
  width: 336px;
  max-width: calc(100vw - 32px);
  padding: 10px 12px 11px;
  border: 1px solid var(--border-strong);
  border-radius: 12px;
  background: var(--bg-card);
  box-shadow: 0 18px 48px rgb(0 0 0 / .28), 0 2px 6px rgb(0 0 0 / .12);
  max-height: calc(100vh - 24px);
  overflow: auto;
}
.params-pop.down { top: calc(100% + 8px); bottom: auto; }
.pp-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 1px 1px 8px;
  font-size: 12px;
  font-weight: 600;
  color: var(--fg);
}
.pp-reset {
  border: 0;
  background: transparent;
  color: var(--fg-faint);
  font: inherit;
  font-size: 10.5px;
  cursor: pointer;
  padding: 2px 5px;
  border-radius: 5px;
}
.pp-reset:hover { color: var(--accent); background: var(--accent-fill); }
.pp-row {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 6px 1px;
}
.pp-label {
  flex: 0 0 42px;
  padding-top: 4px;
  font-size: 11px;
  color: var(--fg-dim);
}
.pp-seg {
  flex: 1 1 auto;
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  min-width: 0;
}
.pp-seg button {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 3px 9px;
  border: 1px solid var(--border);
  border-radius: 7px;
  background: var(--bg-elev);
  color: var(--fg-muted);
  font: inherit;
  font-size: 11px;
  cursor: pointer;
  transition: border-color var(--t), color var(--t), background var(--t);
}
.pp-seg button:hover { border-color: var(--border-strong); color: var(--fg); }
.pp-seg button.on {
  color: var(--accent);
  border-color: var(--accent-line);
  background: var(--accent-fill);
}
.pp-def {
  font-style: normal;
  font-size: 8.5px;
  color: var(--fg-faint);
}
.pp-switch {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  padding: 3px 9px 3px 4px;
  border: 1px solid var(--border);
  border-radius: 99px;
  background: var(--bg-elev);
  color: var(--fg-muted);
  font: inherit;
  font-size: 11px;
  cursor: pointer;
}
.pp-switch .knob {
  width: 22px;
  height: 13px;
  border-radius: 99px;
  background: var(--border-strong);
  position: relative;
  transition: background var(--t);
}
.pp-switch .knob::after {
  content: '';
  position: absolute;
  top: 2px;
  left: 2px;
  width: 9px;
  height: 9px;
  border-radius: 50%;
  background: var(--bg-card);
  transition: transform var(--t);
}
.pp-switch.on { color: var(--accent); border-color: var(--accent-line); background: var(--accent-fill); }
.pp-switch.on .knob { background: var(--accent); }
.pp-switch.on .knob::after { transform: translateX(9px); }
.pp-note {
  margin-top: 6px;
  padding-top: 7px;
  border-top: 1px solid var(--border-faint);
  font-size: 10px;
  line-height: 1.5;
  color: var(--fg-faint);
}
.size-row {
  margin-top: 7px;
  text-align: right;
  font-size: 10.5px;
  font-variant-numeric: tabular-nums;
  color: var(--fg-faint);
}
.size-row.warn { color: var(--bad); font-weight: 600; }
.send {
  flex: none;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 36px;
  height: 36px;
  padding: 0;
  border-radius: 50%;
  font-size: 13px;
  font-weight: 600;
  color: var(--on-accent);
  border: 1px solid var(--accent-line);
  background: var(--accent);
  cursor: pointer;
  box-shadow: 0 1px 0 rgb(255 255 255 / 0.14) inset;
  transition: background var(--t), border-color var(--t),
              transform var(--t), width var(--t);
}
.send:hover:not(:disabled) {
  background: var(--accent-hover);
  border-color: var(--accent-hover);
  transform: translateY(-1px);
}
.send:active:not(:disabled) { transform: translateY(0); }
.send:disabled {
  color: var(--fg-faint);
  background: var(--accent-fill);
  border-color: var(--accent-line);
  box-shadow: none;
  cursor: default;
}
.send.busy {
  width: auto;
  padding: 0 12px;
  border-radius: 10px;
}
.send-ico { font-size: 17px; line-height: 1; transform: translateY(-1px); }
.send-word { font-size: 12px; }
.dc-msg {
  margin-top: 9px;
  font-size: 12px;
}
.dc-msg.ok { color: var(--ok); }
.dc-msg.bad { color: var(--bad); }
.cmd-panel {
  margin: 2px 0 6px;
  border: 1px solid var(--border);
  border-radius: var(--r);
  background: var(--bg-elev);
  box-shadow: var(--shadow-panel);
  max-height: 264px;
  overflow: auto;
  padding: 4px;
}
.cmd-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  padding: 5px 8px 7px;
  font-size: 11.5px;
  letter-spacing: .04em;
  color: var(--fg-faint);
  border-bottom: 1px solid var(--border-faint);
}
.cmd-hint { font-size: 11px; color: var(--fg-faint); }
.cmd-item {
  display: flex;
  align-items: baseline;
  gap: 10px;
  width: 100%;
  padding: 7px 9px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--fg);
  text-align: left;
  font: inherit;
  font-size: 13px;
  cursor: pointer;
}
.cmd-item.on, .cmd-item:hover { background: var(--accent-fill); }
.cmd-name {
  flex: 0 0 auto;
  min-width: 86px;
  font-family: var(--mono, ui-monospace, Consolas, monospace);
  font-size: 12.5px;
  color: var(--accent);
}
.cmd-desc {
  flex: 1 1 auto;
  color: var(--fg-muted);
  font-size: 12px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.cmd-result {
  margin: 2px 0 8px;
  border: 1px solid var(--border);
  border-left: 3px solid var(--accent-line, var(--border));
  border-radius: 8px;
  background: var(--bg-elev);
  overflow: hidden;
}
.cmd-result.bad { border-left-color: var(--bad); }
.cr-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 6px 10px;
  font-size: 12.5px;
  border-bottom: 1px solid var(--border-faint);
}
.cmd-result.bad .cr-head b { color: var(--bad); }
.cr-x {
  border: 0;
  background: transparent;
  color: var(--fg-faint);
  font-size: 15px;
  line-height: 1;
  padding: 2px 5px;
  border-radius: 5px;
  cursor: pointer;
}
.cr-x:hover { background: var(--accent-fill); color: var(--fg); }
.cr-body {
  margin: 0;
  padding: 8px 10px 9px;
  font-family: var(--mono, ui-monospace, Consolas, monospace);
  font-size: 12px;
  line-height: 1.7;
  color: var(--fg-muted);
  white-space: pre-wrap;
  word-break: break-word;
  max-height: 260px;
  overflow: auto;
}
.skill-hint {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px 8px;
  margin-top: 8px;
  padding: 7px 10px;
  border: 1px solid var(--border-faint);
  border-radius: 8px;
  background: rgb(var(--ink) / 0.025);
  font-size: 11px;
  line-height: 1.5;
  color: var(--fg-dim);
}
.skill-hint.unknown {
  color: var(--warn);
  border-color: oklch(76% 0.15 75 / 0.3);
}
.sh-kind {
  flex: none;
  padding: 1px 6px;
  border-radius: 5px;
  font-family: var(--mono);
  font-size: 9.5px;
  letter-spacing: 0.06em;
  color: var(--accent);
  background: var(--accent-fill);
}
.sh-kind.k-command { color: var(--fg-muted); background: var(--bg-elev); }
.sh-name { flex: none; font-weight: 600; color: var(--fg); }
.sh-desc {
  flex: 1 1 240px;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.sh-args { flex: none; color: var(--fg-muted); }
.sh-tag {
  flex: none;
  padding: 1px 7px;
  border-radius: 99px;
  font-size: 10px;
  color: var(--warn);
  background: oklch(76% 0.15 75 / 0.14);
}
.sh-tag.t-payment { color: var(--bad); background: var(--bad-soft); }
.sh-tag.t-ide { color: var(--fg-dim); background: var(--bg-elev); }
@media (max-width: 720px) {
  .dc-hint { display: none; }
  .dc-right { margin-left: 0; width: 100%; justify-content: flex-start; }
  .dc-right .send { margin-left: auto; }
  .params-pop { right: auto; left: 0; }
}
</style>
