<template>
  <!-- 唯一派发输入框(2026-12-14): 首页与"高级派发"合并后只剩这一套。
       执行体/模型/档位/技能/附件全部在这一个框里完成, 不再跳到第二个相同界面。 -->
  <div ref="wrapEl" class="composer-wrap" :class="{ drag: dragDepth > 0 }"
       @dragenter.prevent="onDragEnter"
       @dragover.prevent
       @dragleave="onDragLeave"
       @drop.prevent="onDrop">
    <div class="dc" :class="{ focus: focused, pulse: pulsing }">
      <textarea ref="ta" v-model="text" rows="1"
                aria-label="任务描述" aria-describedby="dc-input-hint"
                placeholder="描述任务，输入 @ 指定执行体，或输入 / 调命令…"
                @focus="onFocus" @blur="focused = false"
                @keydown="onKeydown"
                @input="onTextInput" @click="syncCaret" @keyup="syncCaret"
                @keydown.enter.exact="onEnter" @paste="onPaste"></textarea>

      <!-- @ 执行体面板(2026-12-21): 首页/新建任务 —— 选中即把本单交给该执行体 -->
      <AgentMentionPanel v-if="atOpen" :items="atMatches" :selected="atSel"
                         :down="popDown" :max-height="popMaxHeight"
                         @pick="pickAgent" @hover="i => (atSel = i)" />

      <!-- 斜杠命令面板: 本地命令 + 当前执行体的技能 -->
      <div v-if="cmdOpen && cmdMatches.length" class="cmd-panel"
           :class="{ down: popDown }" :style="{ maxHeight: popMaxHeight + 'px' }"
           role="listbox">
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

      <div v-if="coldStart" class="dc-cold" role="status" aria-live="polite">
        <b>还没有可用的执行体</b>
        <span>先安装并打开一个 AI 应用（或启用 CLI 执行体），再回来发送任务。</span>
        <router-link to="/agents" class="dc-cold-link">去执行体页</router-link>
        <button type="button" class="dc-cold-btn" :disabled="rosterChecking"
                @click="recheckRoster">{{ rosterChecking ? '检测中…' : '重新检测' }}</button>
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
          <!-- 模板是一个统一入口：应用/保存/更新/删除都在模板菜单/管理面板内完成，
               底栏不散落多个按钮；技能统一用 / 命令（见输入框 hint）。 -->
          <MenuPicker v-if="!coldStart" v-model="templateId"
                      :options="templateOptions" label="模板" clearable
                      :actions="templateActions"
                      :return-focus-to-trigger="false"
                      title="载入/管理常用模板（只填入输入框，不自动发送）"
                      align="left" width="320px"
                      empty-text="暂无模板，可在菜单里管理/保存当前输入"
                      @pick="applyTemplate" @action="onTemplateAction" />
        </div>

        <!-- 右组: 执行体 / 模型 / 本单参数 / 发送 -->
        <div class="dc-right">
          <!-- 执行体与模型是两个清晰的选择：先定谁来做，再按需指定用哪个模型。
               只选执行体时保持一个 chip，模型目录不凭空铺开。 -->
          <MenuPicker v-if="!coldStart && !modelFirst" v-model="agentChoice"
                      :options="agentOptions" label="自动路由" :title="agentTitle"
                      align="right" width="300px" :return-focus-to-trigger="false"
                      empty-text="暂无可用执行体"
                      @open="onAgentOpen" @pick="onAgentPick">
            <template #icon><AppIcon name="bot" :size="13" /></template>
          </MenuPicker>
          <span v-if="mfEnabled && mfLoading" class="dc-model-empty"
                role="status">载入模型登记表…</span>
          <!-- 大道至简：实验入口只保留一个选择器，选模型即开启（打开+选择+发送=3 步）；
               清除选择即回到常规路由，不再有独立开关 + 二次选择器。 -->
          <MenuPicker v-if="!coldStart && mfEnabled" v-model="mfModel"
                      :options="mfOptions" label="模型优先·实验" clearable
                      :return-focus-to-trigger="false"
                      title="实验：选模型后自动选可用执行体（默认常规路由；不跨模型/服务商 fallback）"
                      searchable align="right" width="380px"
                      empty-text="没有匹配的模型（模型登记表加载中或为空）"
                      @open="loadMfModels" @pick="onMfPick" />
          <!-- 模型与参数合并为同一个面板：上半搜索/选模型，下半只显示当前可用的本单参数；
               不再在底栏并排两个风格不同的浮层。 -->
          <div v-if="!coldStart" class="cfg-wrap" ref="cfgWrap">
            <button ref="cfgBtn" class="icon-chip cfg-btn"
                    :class="{ active: cfgActive, open: configOpen }" type="button"
                    :title="configTitle" aria-haspopup="dialog" :aria-expanded="configOpen"
                    @click="toggleConfig">
              <AppIcon name="sliders" :size="13" />
              <span class="cfg-btn-label">{{ configChipLabel }}</span>
              <span v-if="paramCount" class="pcount">{{ paramCount }}</span>
              <span class="mp-caret" aria-hidden="true">⌄</span>
            </button>
            <div v-if="configOpen" class="params-pop" :class="['cfg-pop', cfgDir, { narrow: cfgNarrow }]"
                 :style="cfgStyle" role="dialog" aria-label="模型与参数" @mousedown.stop>
              <div class="cfg-head">
                <div class="cfg-head-main">
                  <b>模型与参数</b>
                  <span class="cfg-context">{{ configContextLabel }}</span>
                </div>
                <button v-if="paramCount" class="pp-reset" type="button"
                        @click="resetParams">恢复默认</button>
                <button class="cfg-close" type="button" aria-label="关闭模型与参数"
                        @click="closeConfig(true)">×</button>
              </div>
              <!-- 桌面：左列选模型（搜索固定 + 列表独立滚动），右列始终显示当前模型的本单参数；
                   窄屏：参数固定在面板底部，选模型时实时刷新，不需要滚到底才能看到。 -->
              <div class="cfg-body" :class="{ split: cfgHasModelPane }">
                <div v-if="cfgHasModelPane" class="cfg-models-pane">
                  <div class="cfg-search">
                    <input ref="cfgSearch" v-model="cfgQuery" type="text" placeholder="筛选模型…"
                           aria-label="筛选模型" autocomplete="off" spellcheck="false"
                           @keydown="onCfgKey">
                  </div>
                  <div class="cfg-model-list" role="listbox" aria-label="模型">
                    <div v-if="!cfgMatches.length" class="cfg-empty">没有匹配的模型</div>
                    <template v-for="g in cfgGroups" :key="g.key">
                      <div v-if="g.label" class="cfg-group">{{ g.label }}</div>
                      <button v-for="m in g.items" :key="m.o.value" type="button"
                              class="cfg-opt"
                              :class="{ on: m.i === cfgSel, cur: m.o.value === model, off: m.o.disabled }"
                              role="option" :aria-selected="m.o.value === model"
                              :disabled="m.o.disabled" :title="m.o.title || ''"
                              @mousedown.prevent="pickCfgModel(m.o)" @mousemove="cfgSel = m.i">
                        <span class="cfg-opt-main">
                          <span class="cfg-opt-label">{{ m.o.label }}</span>
                          <span v-if="m.o.desc" class="cfg-opt-desc">{{ m.o.desc }}</span>
                        </span>
                        <span v-if="m.o.hint" class="cfg-opt-hint">{{ m.o.hint }}</span>
                        <span v-if="m.o.value === model" class="cfg-check" aria-hidden="true">✓</span>
                      </button>
                    </template>
                  </div>
                </div>
                <div v-else-if="!modelFirst" class="cfg-side-note">
                  <div v-if="agent" class="cfg-empty">{{ modelEmptyHint || modelEmptyText }}</div>
                  <div v-else class="cfg-auto-note">
                    未指定执行体时，由路由自动选执行体与模型；在上方执行体菜单指定后，可在这里选具体模型。
                  </div>
                </div>
                <div class="cfg-params">
                  <div class="cfg-section-line">
                    <span>本单参数</span><small>{{ cfgParamTarget }}</small>
                  </div>
                  <div v-if="!agent && !mfModel" class="pp-row">
                    <span class="pp-label">调度</span>
                    <div class="pp-seg">
                      <button type="button" :class="{ on: !strategy }"
                              @click="strategy = ''; planText = ''">均衡</button>
                      <button type="button" :class="{ on: strategy === 'save_quota' }"
                              @click="strategy = 'save_quota'; previewPlan()">省额度</button>
                      <button type="button" :class="{ on: strategy === 'fastest' }"
                              @click="strategy = 'fastest'; previewPlan()">最快</button>
                      <button type="button" :class="{ on: strategy === 'best_quality' }"
                              @click="strategy = 'best_quality'; previewPlan()">最稳</button>
                    </div>
                  </div>
                  <div v-if="!agent && !mfModel && (planLoading || planText)" class="pp-plan-box">
                    <span>{{ planLoading ? '正在计算实时推荐…' : planText }}</span>
                  </div>
                  <div v-if="effortOpts.length" class="pp-row" :title="effortTitle">
                    <span class="pp-label">推理</span>
                    <div class="pp-seg">
                      <button type="button" :class="{ on: !effort }"
                              @click="setEffort('')">自动</button>
                      <button v-for="o in effortOpts" :key="o.v" type="button"
                              :class="{ on: effort === o.v }"
                              @click="setEffort(o.v)">{{ o.l }}</button>
                    </div>
                  </div>
                  <div v-if="modeOpts.length" class="pp-row">
                    <span class="pp-label">模式</span>
                    <div class="pp-seg">
                      <button type="button" :class="{ on: !mode }"
                              @click="setMode('')">默认</button>
                      <button v-for="m in modeOpts" :key="m" type="button"
                              :class="{ on: mode === m }"
                              @click="setMode(m)">{{ m }}</button>
                    </div>
                  </div>
                  <div v-if="ctxTierOpts.length" class="pp-row">
                    <span class="pp-label">上下文</span>
                    <div class="pp-seg">
                      <button type="button" :class="{ on: !contextTier }"
                              @click="setContextTier('')">默认</button>
                      <button v-for="t in ctxTierOpts" :key="t" type="button"
                              :class="{ on: contextTier === t }"
                              @click="setContextTier(t)">
                        {{ t }}<i v-if="t === (modelRow.context_default || '')"
                                  class="pp-def">默认</i>
                      </button>
                    </div>
                  </div>
                  <div v-if="thinkOpts.length" class="pp-row">
                    <span class="pp-label">思考</span>
                    <div class="pp-seg">
                      <button type="button" :class="{ on: !thinkingLevel }"
                              @click="setThinking('')">默认</button>
                      <button v-for="t in thinkOpts" :key="t" type="button"
                              :class="{ on: thinkingLevel === t }"
                              @click="setThinking(t)">{{ t }}</button>
                    </div>
                  </div>
                  <div v-if="maxSwitch" class="pp-row">
                    <span class="pp-label">Max</span>
                    <button type="button" class="pp-switch" role="switch"
                            :aria-checked="maxMode" :class="{ on: maxMode }"
                            @click="setMax(!maxMode)">
                      <span class="knob"></span>{{ maxMode ? '开' : '关' }}
                    </button>
                  </div>
                  <div v-if="cfgParamHint" class="cfg-param-hint">{{ cfgParamHint }}</div>
                  <div v-if="!cfgHasParams" class="cfg-empty">
                    当前选择没有额外可调参数，发送时按默认策略执行。
                  </div>
                  <div class="pp-note">
                    只作用于这一单；切换模型时，支持的同档位会自动沿用。更高档位单轮更费积分，产品侧也可能限制。
                  </div>
                </div>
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
        <span id="dc-input-hint" class="dc-hint">Enter 发送 · Shift+Enter 换行 · / 命令 · @ 执行体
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
    <!-- 模板管理：统一保存/更新/删除入口（最多 3 步），不再把管理按钮散在底栏 -->
    <div v-if="tplManageOpen" class="tpl-mask" @click.self="tplManageOpen = false">
      <div class="tpl-modal" role="dialog" aria-modal="true" aria-label="模板管理">
        <div class="tpl-head">
          <b>模板管理</b>
          <button type="button" class="tpl-x" aria-label="关闭模板管理"
                  @click="tplManageOpen = false">×</button>
        </div>
        <p class="tpl-hint">仅本机保存；更新使用当前输入内容，删除后可从提示撤销。</p>
        <div class="tpl-list">
          <div v-if="!templates.length" class="tpl-empty">
            还没有模板。先在输入框写下常用任务，再保存为模板。
          </div>
          <div v-for="t in templates" :key="t.id" class="tpl-row">
            <div class="tpl-info">
              <b>{{ t.title || '未命名模板' }}</b>
              <small>{{ String(t.text || '').replace(/\s+/g, ' ').slice(0, 72) }}</small>
            </div>
            <button type="button" class="tpl-btn" :disabled="!text.trim() || tplBusy"
                    @click="updateTemplateRow(t)">更新模板</button>
            <button type="button" class="tpl-btn bad" :disabled="tplBusy"
                    @click="deleteTemplateRow(t)">删除模板</button>
          </div>
        </div>
        <div class="tpl-foot">
          <button type="button" class="tpl-btn primary" :disabled="!text.trim() || tplBusy"
                  @click="saveNewTemplate">存为模板</button>
          <button type="button" class="tpl-btn" @click="tplManageOpen = false">关闭</button>
        </div>
      </div>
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
import { confirmAction, toast, showError } from '../feedback.js'
import { track, modelFamily, isCustomModel } from '../analytics.js'
import { overview } from '../utils/overviewStore.js'

// beta.4 M4 review: composer 直接请求也带超时，避免挂起锁死加载守卫
async function fetchJson(url, timeoutMs = 30000) {
  const ctl = new AbortController()
  const timer = setTimeout(() => ctl.abort(), timeoutMs)
  try {
    const r = await fetch(url, { signal: ctl.signal })
    if (!r.ok) throw new Error('HTTP ' + r.status)
    return await r.json()
  } finally { clearTimeout(timer) }
}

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
const rosterLoaded = ref(false)
const catalogLoaded = ref(false)
const catalogError = ref(false)
// beta.4 E5/B4-34: 常用任务模板（本地）
const templates = ref([])
const templateId = ref('')
const tplBusy = ref(false)
const tplManageOpen = ref(false)
// beta.4 E6/B4-29: 模型优先实验（默认关闭；仅后端开关开启时显示）
const mfEnabled = ref(false)
const modelFirst = ref(false)
const mfModels = ref([])
const mfModel = ref('')
const mfLoading = ref(false)
const mfLoaded = ref(false)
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
const configOpen = ref(false)
const cfgDir = ref('down')
const cfgNarrow = ref(false)
const cfgStyle = ref({})
const cfgWrap = ref(null)
const cfgBtn = ref(null)
const cfgSearch = ref(null)
const cfgQuery = ref('')
const cfgSel = ref(0)
const wrapEl = ref(null)
const popDown = ref(false)
const popMaxHeight = ref(300)
const agentList = ['workbuddy', 'workbuddy-ai', 'codebuddy', 'trae', 'doubao',
  'doubaowork', 'qwenwork', 'deepseek-harness', 'opencode', 'openai-compat']

let focusTracked = false
function isFirstRun() {
  const ob = overview.onboarding
  if (ob && ob.steps) return ob.steps.has_task === false
  if (ob && ob.state && ob.state.status && ob.state.status !== 'done') return true
  return overview.tasksReady ? overview.tasks.length === 0 : false
}
function modelSupportsThinking(m) {
  if (!m) return false
  if (Array.isArray(m.thinking_levels) && m.thinking_levels.length > 0) return true
  const r = m.reasoning || {}
  const prod = r.product && Array.isArray(r.product.levels) ? r.product.levels : []
  if (prod.length > 0) return true
  return Array.isArray(r.levels) && r.levels.length > 0
}
const expandedSources = new Set()
function trackSourceExpandOnce(sg) {
  const key = String(sg || 'other')
  if (key === 'product_catalog' || expandedSources.has(key)) return
  expandedSources.add(key)
  track('model_source_expand', { source_group: key })
}
function currentRouteModelMeta() {
  const useMf = mfEnabled.value && modelFirst.value
  if (useMf) {
    const m = mfModels.value.find(x => x.id === mfModel.value) || null
    const bindings = (m && Array.isArray(m.bindings)) ? m.bindings : []
    const groups = [...new Set(bindings.map(b => b.source_group).filter(Boolean))]
    const sg = groups.length === 1 ? groups[0] : (groups.length > 1 ? 'mixed' : 'other')
    const custom = bindings.some(b => isCustomModel(b, b.source_group))
    return {
      model_family: m ? modelFamily(m.display || m.id, custom ? 'opencode_config' : sg) : 'auto',
      source_group: sg,
      is_custom_model: custom,
    }
  }
  if (model.value) {
    const sg = (modelRow.value && modelRow.value.source_group) || 'other'
    const custom = isCustomModel(modelRow.value, sg)
    return {
      model_family: modelFamily((modelRow.value && modelRow.value.display) || model.value, sg),
      source_group: sg,
      is_custom_model: custom,
    }
  }
  return { model_family: 'auto', source_group: undefined, is_custom_model: false }
}
function onFocus() {
  focused.value = true
  if (focusTracked) return
  focusTracked = true
  track('dispatch_focus', { source: 'console', first_run: isFirstRun() })
}
function onAgentOpen() {
  // 打开执行体菜单只报“打开”，不在打开瞬间虚报来源展开
  const sources = new Set()
  let count = 0
  for (const a of agentOptions.value) {
    if (!a || !a.value) continue
    const cap = caps.value[a.value] || null
    const models = cap && Array.isArray(cap.models_detail)
      ? cap.models_detail : (catalogs.value[a.value] || [])
    count += models.length
    for (const m of models) sources.add(m.source_group || 'other')
  }
  track('model_picker_open', {
    agent: agent.value || undefined,
    model_count_bucket: Math.min(100, count),
    source_group_count_bucket: Math.min(100, sources.size)
  })
}
function onAgentPick(o) {
  const ag = String((o && o.value) || '')
  const prev = agent.value
  if (!ag) {
    agent.value = ''
    model.value = ''
    nextTick(() => { if (ta.value) ta.value.focus() })
    track('model_select', {
      agent: undefined,
      model_family: 'auto',
      source_group: 'product_catalog',
      free: false,
      thinking_supported: false,
      is_custom_model: false
    })
    return
  }
  agent.value = ag
  // 换执行体时模型回到自动，避免把上一个执行体的模型悄悄带过去
  if (prev !== ag) model.value = ''
  track('model_select', {
    agent: ag,
    model_family: 'auto',
    source_group: 'product_catalog',
    free: false,
    thinking_supported: false,
    is_custom_model: false
  })
  nextTick(() => { if (ta.value) ta.value.focus() })
}
function onModelOpen() {
  expandedSources.clear()
  const sources = new Set()
  for (const m of catalog.value) sources.add((m && m.source_group) || 'other')
  track('model_picker_open', {
    agent: agent.value || undefined,
    model_count_bucket: Math.min(100, catalog.value.length),
    source_group_count_bucket: Math.min(100, sources.size)
  })
}
function onModelFilter() {
  for (const m of catalog.value) {
    const sg = (m && m.source_group) || 'other'
    if (sg !== 'product_catalog') trackSourceExpandOnce(sg)
  }
}
function pickCfgModel(o) {
  if (!o || o.disabled) return
  const md = String(o.value || '')
  model.value = md
  if (md) {
    const m = catalog.value.find(x => x.id === md) || null
    const sg = (m && m.source_group) || 'other'
    trackSourceExpandOnce(sg)
    track('model_select', {
      agent: agent.value || undefined,
      model_family: modelFamily((m && m.display) || md, sg),
      source_group: sg,
      free: !!(m && m.free),
      thinking_supported: modelSupportsThinking(m),
      is_custom_model: isCustomModel(m, sg)
    })
  } else {
    track('model_select', {
      agent: agent.value || undefined,
      model_family: 'auto',
      source_group: 'product_catalog',
      free: false,
      thinking_supported: false,
      is_custom_model: false
    })
  }
}
const agentChoice = computed({
  get() { return agent.value },
  set() { /* 真实选择由 @pick 处理，避免双写 */ }
})
const agentTitle = computed(() => agent.value
  ? `本单执行体：${agentLabel(agent.value)}；点击可改选或切回自动路由`
  : '默认自动路由；点击可指定执行体，选定后可选具体模型')
const agentCaps = computed(() => caps.value[agent.value] || null)
const modeOpts = computed(() => (agentCaps.value && agentCaps.value.modes) || [])

// 产品档位: 驱动声明能切 + 选中的模型确实有多档, 两个条件同时满足才显示
const tierSwitch = computed(() =>
  (agentCaps.value && agentCaps.value.tier_controls &&
   agentCaps.value.tier_controls.switch) || {})
const modelRow = computed(() =>
  (model.value && catalog.value.find(m => m.id === model.value)) || null)
const LEVEL_ALIASES = {
  '低': 'low', '中': 'medium', '高': 'high', '超高': 'xhigh',
  '极高': 'xhigh', '极致': 'max', '轻': 'low', 'ultra': 'max',
  'x-high': 'xhigh', 'xhigh': 'xhigh', 'max': 'max',
  'high': 'high', 'medium': 'medium', 'low': 'low',
  'off': 'off', 'auto': 'auto'
}
function normalizeLevel(level) {
  const k = String(level || 'auto').trim().toLowerCase()
  return LEVEL_ALIASES[k] || 'auto'
}
function setThinking(level) {
  thinkingLevel.value = level || ''
  persistParamMemory()
  track('thinking_level_change', {
    agent: agent.value || undefined,
    model_family: modelFamily(
      (modelRow.value && modelRow.value.display) || model.value,
      (modelRow.value && modelRow.value.source_group) || ''
    ),
    level: normalizeLevel(level),
    result: 'ok'
  })
}
function setEffort(v) { effort.value = v || ''; persistParamMemory() }
function setMode(m) { mode.value = m || ''; persistParamMemory() }
function setContextTier(t) { contextTier.value = t || ''; persistParamMemory() }
function setMax(on) { maxMode.value = !!on; persistParamMemory() }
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

// 参数偏好记忆（2026-12-27）：思考强度/上下文/推理/模式/Max 存一份全局记忆，
// 切换模型或执行体时按「语义档位」自动换算到新模型支持的最近档位（如 高→高、极高→超高），
// 不用每个模型重新设一遍；新模型不支持该维度时只隐藏/回退默认，不丢记忆。
const PARAM_MEM_KEY = 'bc.paramMemory'
const THINK_RANKS = [
  ['low', 1, /^(轻|低|low)$/i],
  ['medium', 2, /^(中|medium)$/i],
  ['high', 3, /^(高|high)$/i],
  ['xhigh', 4, /^(超高|x-high|xhigh|极高|ultra)$/i],
  ['max', 5, /^(极致|最高|max)$/i]
]
function thinkCanon(label) {
  const s = String(label || '').trim()
  if (!s) return ''
  for (const [key, , re] of THINK_RANKS) if (re.test(s)) return key
  return ''
}
function thinkRank(key) {
  const hit = THINK_RANKS.find(x => x[0] === key)
  return hit ? hit[1] : 0
}
function tierTokens(label) {
  const m = /([\d.]+)\s*([KM])/i.exec(String(label || ''))
  if (!m) return 0
  return Math.round(parseFloat(m[1]) * (m[2].toUpperCase() === 'M' ? 1e6 : 1000))
}
function loadParamMemory() {
  try {
    const raw = JSON.parse(localStorage.getItem(PARAM_MEM_KEY) || '{}')
    return raw && typeof raw === 'object' ? raw : {}
  } catch { return {} }
}
function persistParamMemory() {
  try {
    const next = { ...loadParamMemory() }
    const thinkSrc = thinkingLevel.value ||
      ((effortOpts.value.find(o => o.v === effort.value) || {}).l || '')
    const tk = thinkCanon(thinkSrc)
    if (tk) next.thinking = tk; else delete next.thinking
    const ctx = contextTier.value ? tierTokens(contextTier.value) : 0
    if (ctx) next.context = ctx; else delete next.context
    if (effort.value) next.effort = effort.value; else delete next.effort
    if (mode.value) next.mode = mode.value; else delete next.mode
    if (maxMode.value) next.max = true; else delete next.max
    localStorage.setItem(PARAM_MEM_KEY, JSON.stringify(next))
  } catch { /* 隐私模式 */ }
}
function pickByRank(cands, prefKey) {
  if (!cands.length || !prefKey) return ''
  const pref = thinkRank(prefKey)
  if (!pref) return ''
  const exact = cands.find(c => c.rank === pref)
  if (exact) return exact.val
  const lower = cands.filter(c => c.rank < pref).sort((a, b) => b.rank - a.rank)[0]
  if (lower) return lower.val
  return [...cands].sort((a, b) => a.rank - b.rank)[0].val
}
function applyParamMemory() {
  const mem = loadParamMemory()
  const prefCtx = Number(mem.context) || 0
  if (prefCtx > 0 && ctxTierOpts.value.length) {
    const cands = ctxTierOpts.value.map(t => ({ t, tok: tierTokens(t) })).filter(x => x.tok > 0)
    if (cands.length) {
      const exact = cands.find(x => x.tok === prefCtx)
      const pick = exact || cands.filter(x => x.tok <= prefCtx).sort((a, b) => b.tok - a.tok)[0]
        || [...cands].sort((a, b) => a.tok - b.tok)[0]
      if (pick) contextTier.value = pick.t
    }
  }
  const prefThink = String(mem.thinking || '')
  if (prefThink && thinkOpts.value.length) {
    const cands = thinkOpts.value
      .map(t => ({ val: t, rank: thinkRank(thinkCanon(t)) }))
      .filter(x => x.rank > 0)
    const pick = pickByRank(cands, prefThink)
    if (pick) thinkingLevel.value = pick
  }
  if (effortOpts.value.length) {
    let pickE = ''
    if (mem.effort && effortOpts.value.some(o => o.v === mem.effort)) {
      pickE = mem.effort
    } else if (prefThink) {
      const cands = effortOpts.value
        .map(o => ({ val: o.v, rank: thinkRank(thinkCanon(o.v) || thinkCanon(o.l)) }))
        .filter(x => x.rank > 0)
      pickE = pickByRank(cands, prefThink)
    }
    if (pickE) effort.value = pickE
  }
  if (modeOpts.value.length && mem.mode && modeOpts.value.includes(mem.mode)) {
    mode.value = mem.mode
  }
  if (maxSwitch.value && mem.max) maxMode.value = true
}
watch([model, agent], () => {
  if (!ctxTierOpts.value.includes(contextTier.value)) contextTier.value = ''
  if (!thinkOpts.value.includes(thinkingLevel.value)) thinkingLevel.value = ''
  if (!maxSwitch.value) maxMode.value = false
  nextTick(applyParamMemory)
})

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
const modelEmptyHint = computed(() => {
  if (coldStart.value || !rosterLoaded.value || !catalogLoaded.value) return ''
  if (catalogError.value) return '模型目录读取失败，请稍后重试'
  return agent.value && !catalog.value.length
    ? '该执行体暂无模型目录，请先在本机客户端完成配置'
    : ''
})
const modelEmptyText = computed(() =>
  !catalogLoaded.value ? '正在读取模型目录…' : '该执行体暂无模型目录')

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
      kind: (['deepseek-harness', 'opencode'].includes(name)) ? 'cli' : 'gui',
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
const usableRosterCount = computed(() => roster.value.filter(
  a => a && a.name !== 'doubaox' && a.enabled !== false
    && !['missing', 'disabled'].includes(agentPhase(a))).length)
const coldStart = computed(() => rosterLoaded.value && usableRosterCount.value === 0)
const rosterChecking = ref(false)
async function recheckRoster() {
  if (rosterChecking.value) return
  rosterChecking.value = true
  try {
    await loadRoster(true)
    try { await loadCatalog() } catch { /* ignore */ }
  } finally { rosterChecking.value = false }
}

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
  { value: '', label: '自动模型', desc: '交给执行体/路由决定', hint: '推荐' },
  ...catalog.value.map(m => ({
    value: m.id,
    label: m.display,
    desc: modelDesc(m),
    hint: m.credits || '',
    title: modelTip(m),
    disabled: !!m.blocked,
    // beta.4 M6: 按来源分组；旧后端无字段时归入「其他来源」
    group: m.source_group || 'other',
    groupLabel: m.source_label || '其他来源'
  }))
])
const cfgMatches = computed(() => {
  const needle = cfgQuery.value.trim().toLowerCase()
  if (!needle) return modelOptions.value
  return modelOptions.value.filter(o => [o.label, o.value, o.desc, o.hint, o.groupLabel, o.group]
    .some(v => String(v || '').toLowerCase().includes(needle)))
})
const cfgGroups = computed(() => {
  const keys = new Set(cfgMatches.value
    .map(o => String(o.group || o.groupLabel || '')).filter(Boolean))
  const grouped = keys.size > 1
  const out = []
  const byKey = new Map()
  cfgMatches.value.forEach((o, i) => {
    const key = grouped ? String(o.group || o.groupLabel || '') : ''
    let g = byKey.get(key)
    if (!g) {
      g = { key, label: grouped ? String(o.groupLabel || '其他来源') : '', items: [] }
      byKey.set(key, g)
      out.push(g)
    }
    g.items.push({ o, i })
  })
  return out
})
watch(cfgQuery, () => {
  cfgSel.value = 0
  if (cfgQuery.value.trim()) onModelFilter()
})
const templateOptions = computed(() => templates.value.map(t => ({
  value: t.id,
  label: t.title || '未命名模板',
  desc: String(t.text || '').replace(/\s+/g, ' ').slice(0, 70),
  hint: t.agent || '',
  title: t.text || ''
})))
const templateActions = computed(() => {
  const out = []
  if (text.value.trim()) {
    out.push({
      key: templateId.value ? 'update' : 'save',
      label: templateId.value ? '更新当前模板' : '存为模板（当前输入）'
    })
  }
  out.push({ key: 'manage', label: '管理模板…' })
  return out
})
const mfOptions = computed(() => mfModels.value.map(m => ({
  value: m.id,
  label: m.display || m.id,
  desc: `${m.agent_count || 0} 个执行体 · ${m.family || 'unknown'}`,
  hint: `${(m.bindings || []).length} 绑定`,
  title: (m.aliases || []).join(' / ')
})))

async function loadModelFirst() {
  try {
    const r = await api.modelFirstStatus()
    if (r && r.ok !== false && r.enabled) mfEnabled.value = true
  } catch { /* 实验功能状态缺席时保持隐藏 */ }
}
async function loadMfModels() {
  const sources = new Set()
  for (const m of mfModels.value) {
    for (const b of (m.bindings || [])) {
      if (b && b.source_group) sources.add(b.source_group)
    }
  }
  track('model_picker_open', {
    agent: agent.value || undefined,
    model_count_bucket: Math.min(100, mfModels.value.length),
    source_group_count_bucket: Math.min(100, sources.size)
  })
  if (mfLoaded.value || mfLoading.value) return
  mfLoading.value = true
  try {
    const r = await api.modelRegistry()
    if (r && r.ok !== false && Array.isArray(r.models)) {
      mfModels.value = r.models
      mfLoaded.value = true
    }
  } catch { /* 加载失败时保持空列表，可关闭后重开重试 */ } finally { mfLoading.value = false }
}
// 选模型即开启模型优先；清除选择即回到常规路由（无需额外开关）
watch(mfModel, (v) => {
  const on = !!v
  if (on && !modelFirst.value) {
    // 实验模式隐藏了执行体/模型/档位控件；清掉隐藏状态，避免把旧 agent/档位
    // 悄悄带进 route_mode=model（@提及仍可显式指定执行体）。
    agent.value = ''
    model.value = ''
    contextTier.value = ''
    thinkingLevel.value = ''
    maxMode.value = false
  }
  modelFirst.value = on
})
function onMfPick(o) {
  if (!o || !o.value) return
  const m = mfModels.value.find(x => x.id === o.value)
  if (!m) return
  const bindings = Array.isArray(m.bindings) ? m.bindings : []
  const groups = [...new Set(bindings.map(b => b.source_group).filter(Boolean))]
  const sg = groups.length === 1 ? groups[0] : (groups.length > 1 ? 'mixed' : 'other')
  const custom = bindings.some(b => isCustomModel(b, b.source_group))
  const free = bindings.some(b => !!(b && b.free))
  const thinking = bindings.some(b => modelSupportsThinking(b))
  track('model_select', {
    agent: agent.value || undefined,
    model_family: modelFamily(m.display || m.id, custom ? 'opencode_config' : sg),
    source_group: sg,
    is_custom_model: custom,
    free,
    thinking_supported: thinking
  })
}

async function loadTemplates() {
  try {
    const r = await api.templates()
    if (r && r.ok !== false) templates.value = Array.isArray(r.items) ? r.items : []
  } catch { /* 模板缺席不阻塞派发 */ }
}

function applyTemplate(o) {
  const t = templates.value.find(x => x.id === (o && o.value))
  if (!t) return
  if (t.text) text.value = t.text
  if (modelFirst.value) {
    // 模型优先实验下不注入隐藏的 agent/model 状态；尽量按模板模型匹配规范模型
    agent.value = ''
    model.value = ''
    const wanted = String(t.model || '').trim().toLowerCase()
    if (wanted) {
      const m = mfModels.value.find(x =>
        String(x.id || '').toLowerCase() === wanted ||
        String(x.display || '').toLowerCase() === wanted ||
        (x.aliases || []).some(a => String(a).toLowerCase() === wanted))
      if (m) mfModel.value = m.id
    }
  } else {
    if (t.agent) agent.value = t.agent
    if (t.model) model.value = t.model
  }
  nextTick(() => { if (ta.value) ta.value.focus() })
  track('task_action', { action: 'template_apply', result: 'ok', stage: 'send' })
  toast(`已载入模板：${t.title || '未命名'}`, 'info')
}

function onTemplateAction(key) {
  if (key === 'manage') { tplManageOpen.value = true; return }
  if (key === 'save') { saveTemplate(); return }
  if (key === 'update') {
    const cur = templates.value.find(x => x.id === templateId.value)
    if (cur) updateTemplateRow(cur)
  }
}

async function saveTemplate() {
  const body = String(text.value || '').trim()
  if (!body || tplBusy.value) return
  const payload = {
    title: body.replace(/\s+/g, ' ').slice(0, 24),
    text: body,
    agent: agent.value || '',
    model: model.value || ''
  }
  tplBusy.value = true
  try {
    const r = await api.saveTemplate(payload)
    if (r && r.ok === false) throw new Error(r.message || '保存模板失败')
    templates.value = Array.isArray(r.items) ? r.items : templates.value
    if (r && r.item && r.item.id) templateId.value = r.item.id
    toast('已保存为模板（仅本机）', 'success')
  } catch (e) {
    showError({ ...explainError(e, '保存模板失败'), retry: () => saveTemplate() })
  } finally { tplBusy.value = false }
}

async function updateTemplateRow(t) {
  const body = String(text.value || '').trim()
  if (!t || !body || tplBusy.value) return
  tplBusy.value = true
  try {
    const payload = {
      id: t.id,
      title: t.title || body.replace(/\s+/g, ' ').slice(0, 24),
      text: body,
      agent: agent.value || '',
      model: model.value || ''
    }
    if (t.format) payload.format = t.format
    const r = await api.saveTemplate(payload)
    if (r && r.ok === false) throw new Error(r.message || '更新模板失败')
    templates.value = Array.isArray(r.items) ? r.items : templates.value
    templateId.value = t.id
    tplManageOpen.value = false
    toast('已更新模板（仅本机）', 'success')
  } catch (e) {
    showError({ ...explainError(e, '更新模板失败'), retry: () => updateTemplateRow(t) })
  } finally { tplBusy.value = false }
}

async function deleteTemplateRow(t) {
  if (!t || !t.id || tplBusy.value) return
  const backup = { ...t }
  tplBusy.value = true
  try {
    const r = await api.deleteTemplate(t.id)
    if (r && r.ok === false) throw new Error(r.message || '删除模板失败')
    templates.value = Array.isArray(r.items) ? r.items
      : templates.value.filter(x => x.id !== t.id)
    if (templateId.value === t.id) templateId.value = ''
    tplManageOpen.value = false
    const undo = {
      label: '撤销',
      onClick: async () => {
        try {
          const rr = await api.saveTemplate({
            title: backup.title, text: backup.text,
            agent: backup.agent || '', model: backup.model || '',
            ...(backup.format ? { format: backup.format } : {})
          })
          if (rr && rr.ok === false) throw new Error(rr.message || '恢复模板失败')
          templates.value = Array.isArray(rr.items) ? rr.items : templates.value
          toast('已恢复模板', 'success')
        } catch (e) {
          showError({ ...explainError(e, '恢复模板失败') })
        }
      }
    }
    toast('已删除模板', 'success', 5000, undo)
  } catch (e) {
    showError({ ...explainError(e, '删除模板失败'), retry: () => deleteTemplateRow(t) })
  } finally { tplBusy.value = false }
}

const strategy = ref('')
const planLoading = ref(false)
const planText = ref('')
async function previewPlan() {
  planLoading.value = true
  planText.value = ''
  try {
    const r = await api.schedulerPlan({
      text: text.value || '',
      strategy: strategy.value || 'balanced',
    })
    if (r && r.ok && r.explanation) {
      planText.value = r.explanation
    } else if (r && r.message) {
      planText.value = r.message
    } else {
      planText.value = '当前本机服务暂不支持实时调度预览（重启本地桥后生效）'
    }
  } catch {
    planText.value = '当前本机服务暂不支持实时调度预览（重启本地桥后生效）'
  } finally {
    planLoading.value = false
  }
}

const paramRows = computed(() => !!(effortOpts.value.length || modeOpts.value.length
  || ctxTierOpts.value.length || thinkOpts.value.length || maxSwitch.value))
const paramCount = computed(() => (effort.value ? 1 : 0) + (mode.value ? 1 : 0)
  + (contextTier.value ? 1 : 0) + (thinkingLevel.value ? 1 : 0)
  + (maxMode.value ? 1 : 0) + (strategy.value ? 1 : 0))
const paramLabel = computed(() => {
  if (!paramCount.value) return '参数'
  const eff = (effortOpts.value.find(o => o.v === effort.value) || {}).l || ''
  const stratMap = { save_quota: '省额度', fastest: '最快', best_quality: '最稳' }
  const bits = [stratMap[strategy.value] || '', contextTier.value, thinkingLevel.value,
    eff.split(' ')[0], mode.value, maxMode.value ? 'Max' : '']
    .filter(Boolean).slice(0, 2)
  return bits.join(' · ')
})
const cfgHasParams = computed(() => paramRows.value || (!agent.value && !mfModel.value))
const cfgParamHint = computed(() => {
  if (!agent.value || !modelRow.value) return ''
  const bits = []
  const prod = (modelRow.value.reasoning && modelRow.value.reasoning.product) || {}
  if (tierSwitch.value.thinking && !thinkOpts.value.length) {
    const lv = prod.levels || []
    bits.push(lv.length === 1 ? `该模型思考强度固定为「${lv[0]}」，不可调`
      : '该模型不支持思考强度')
  }
  return bits.join('；')
})
// 有模型目录时面板分两栏：左选模型、右看/调当前模型参数；无目录/自动路由时单栏只显示调度
const cfgHasModelPane = computed(() =>
  !modelFirst.value && !!agent.value && catalog.value.length > 0)
const cfgParamTarget = computed(() => {
  if (modelFirst.value) return '模型优先实验'
  if (!agent.value) return '自动路由'
  if (!model.value) return '自动模型'
  return (modelOptions.value.find(o => o.value === model.value) || {}).label || model.value
})
const cfgActive = computed(() => !!(model.value || paramCount.value))
const configChipLabel = computed(() => {
  if (modelFirst.value) return paramLabel.value
  const p = paramCount.value ? paramLabel.value : ''
  if (agent.value) {
    const base = model.value
      ? ((modelOptions.value.find(o => o.value === model.value) || {}).label || model.value)
      : '自动模型'
    return p ? `${base} · ${p}` : base
  }
  return p || '模型与参数'
})
const configTitle = computed(() => {
  const bits = []
  if (agent.value) bits.push(`执行体 ${agentLabel(agent.value)}`)
  bits.push(modelFirst.value
    ? (mfModel.value ? `模型优先 ${mfModel.value}` : '模型优先实验')
    : (model.value ? `模型 ${model.value}` : (agent.value ? '自动模型' : '自动路由')))
  if (paramCount.value) bits.push(`参数 ${paramLabel.value}`)
  return `本单${bits.join(' · ')}；点击选择模型与参数`
})
const configContextLabel = computed(() => {
  if (modelFirst.value) return '模型优先实验'
  if (!agent.value) return '自动路由 · 由路由器选择执行体与模型'
  return agentLabel(agent.value) + (model.value ? ' · 已指定模型' : ' · 自动模型')
})
// 面板打开期间：模型目录异步到达、或 chip 文案变宽导致锚点位移时，重新定位面板
watch(cfgHasModelPane, () => { if (configOpen.value) layoutConfig() })
watch(configChipLabel, () => { if (configOpen.value) layoutConfig() })
function resetParams() {
  effort.value = ''
  mode.value = ''
  contextTier.value = ''
  thinkingLevel.value = ''
  maxMode.value = false
  strategy.value = ''
  planText.value = ''
  try {
    localStorage.removeItem(PARAM_MEM_KEY)
    localStorage.removeItem('bc.tierPrefs')
  } catch { /* 隐私模式 */ }
}
const canSend = computed(() =>
  !!text.value.trim() && !overCap.value && !dispatching.value
  && !uploading.value && !coldStart.value)
const sendTitle = computed(() => overCap.value ? '超出输入上限，不会发送'
  : coldStart.value ? '还没有可用的执行体，请先安装/打开应用'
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
  if (!same) model.value = ''
  recentAgents.value = rememberAgent(a.value)
  nextTick(() => {
    const el = ta.value
    if (el) {
      el.focus()
      try { el.setSelectionRange(r.caret, r.caret) } catch (err) { /* 老浏览器 */ }
    }
    autogrow()
  })
  if (!same) {
    track('model_select', {
      agent: a.value,
      model_family: 'auto',
      source_group: 'product_catalog',
      free: false,
      thinking_supported: false,
      is_custom_model: false
    })
    toast(`已指定执行体：${a.label}`, 'success')
  }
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
watch(cmdOpen, layoutPops)
watch(atOpen, layoutPops)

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
  const useMf = mfEnabled.value && modelFirst.value
  const routeMode = useMf ? 'model' : (agent.value ? 'agent' : (model.value ? 'model' : 'auto'))
  const attCount = attachments.value.length
  const meta = currentRouteModelMeta()
  if (coldStart.value) {
    ok.value = false
    msg.value = '还没有可用的执行体，请先安装或打开一个 AI 应用，再点“重新检测”'
    track('dispatch_submit', {
      route_mode: routeMode, model_family: meta.model_family,
      attachments: attCount, result: 'rejected'
    })
    return
  }
  if (useMf && !mfModel.value) {
    ok.value = false
    msg.value = '请先选择模型（模型优先实验）；或关闭“模型优先·开”回到自动路由'
    track('dispatch_submit', {
      route_mode: 'model', model_family: 'auto',
      attachments: attCount, result: 'rejected'
    })
    return
  }
  if (agent.value) {
    const row = roster.value.find(a => a.name === agent.value)
    if (row && (row.phase === 'missing' || row.phase === 'disabled')) {
      ok.value = false
      msg.value = row.phase === 'missing'
        ? `${row.label || agentLabel(row.name)} 未安装，请先安装或改回自动路由`
        : `${row.label || agentLabel(row.name)} 已停用路由，请到执行体页启用或改回自动路由`
      track('dispatch_submit', {
        route_mode: routeMode, agent: agent.value,
        model_family: meta.model_family, attachments: attCount, result: 'rejected'
      })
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
    if (!yes) {
      track('dispatch_submit', {
        route_mode: routeMode, agent: agent.value || undefined,
        model_family: meta.model_family, attachments: attCount, result: 'cancelled'
      })
      return
    }
  }
  dispatching.value = true
  msg.value = ''
  try {
    const r = await api.dispatch(
      t, agent.value || undefined, effort.value || undefined,
      useMf ? undefined : (model.value || undefined),
      attachments.value.map(a => a.path),
      skillName.value || undefined, mode.value || undefined,
      { context_tier: contextTier.value || undefined,
        thinking_level: thinkingLevel.value || undefined,
        max_mode: maxSwitch.value ? maxMode.value : undefined,
        ...(!agent.value && !useMf && strategy.value ? { strategy: strategy.value } : {}),
        ...(useMf ? { route_mode: 'model', model_ref: mfModel.value } : {}) })
    ok.value = r.ok !== false && r.get_ok !== false
    if (ok.value) {
      msg.value = '已受理,执行进度可在任务中心跟踪'
      text.value = ''
      attachments.value = []
      const resolvedAgent = r.resolved_agent || r.agent || agent.value || undefined
      if (agent.value) recentAgents.value = rememberAgent(agent.value)
      skill.value = ''
      configOpen.value = false
      const resolvedFamily = r.model_family || meta.model_family || 'auto'
      const hasFallback = Boolean(r.fallback || r.model_fallback)
      const mfReason = r.decision_reason
        ? String(r.decision_reason).toUpperCase().replace(/[^A-Z0-9_]/g, '_').replace(/^_+|_+$/g, '').slice(0, 48)
        : ''
      const reasonCode = hasFallback
        ? 'QUOTA_FALLBACK'
        : (useMf ? (mfReason || 'MODEL_FIRST')
          : (routeMode === 'agent' ? 'EXPLICIT_AGENT'
            : (routeMode === 'model' ? 'EXPLICIT_MODEL' : 'AUTO_ROUTE')))
      track('dispatch_submit', {
        route_mode: routeMode, agent: resolvedAgent,
        model_family: resolvedFamily,
        attachments: attCount, result: 'created'
      })
      track('route_decision', {
        agent: resolvedAgent,
        model_family: resolvedFamily,
        source_group: r.source_group || meta.source_group || undefined,
        reason_code: reasonCode,
        candidate_count_bucket: Math.min(100, Number(r.candidate_count ?? usableRosterCount.value)),
        fallback: hasFallback
      })
      emit('dispatched', r.task_id || '')
    } else {
      msg.value = r.message || '受理失败'
      track('dispatch_submit', {
        route_mode: routeMode, agent: agent.value || undefined,
        model_family: meta.model_family,
        attachments: attCount, result: 'rejected'
      })
    }
  } catch (e) {
    ok.value = false
    msg.value = explainError(e, '任务受理失败').message
    track('dispatch_submit', {
      route_mode: routeMode, agent: agent.value || undefined,
      model_family: meta.model_family,
      attachments: attCount, result: 'failed'
    })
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

function mainLeftPad() {
  // 手机端左侧是图标窄栏，浮层要落在主内容区内，不能钻到侧栏下面
  const mainEl = document.querySelector('.main') || document.querySelector('.work')
  const r = mainEl ? mainEl.getBoundingClientRect() : null
  return r && r.width > 0 ? Math.max(8, Math.round(r.left) + 8) : 8
}
function layoutConfig() {
  if (!configOpen.value) return
  nextTick(() => {
    const w = cfgWrap.value
    const pop = w && w.querySelector('.cfg-pop')
    if (!w || !pop) return
    const rr = w.getBoundingClientRect()
    const vw = window.innerWidth
    const vh = window.innerHeight
    const pad = 8
    const topbar = document.querySelector('.topbar')
    const topInset = Math.max(8, Math.round(
      topbar ? topbar.getBoundingClientRect().bottom : 0) + 8)
    const minLeft = mainLeftPad()
    const maxW = Math.max(260, Math.round(vw - minLeft - pad))
    const wantW = cfgHasModelPane.value ? 680 : 440
    const width = Math.min(wantW, maxW)
    let left = rr.right - width
    if (left + width > vw - pad) left = vw - pad - width
    if (left < minLeft) left = minLeft
    const spaceBelow = Math.max(0, Math.round(vh - rr.bottom - 16))
    const spaceAbove = Math.max(0, Math.round(rr.top - 8 - topInset))
    const openUp = spaceAbove > spaceBelow + 24
    const avail = Math.max(220, Math.min(520, openUp ? spaceAbove : spaceBelow))
    cfgDir.value = openUp ? 'up' : 'down'
    cfgNarrow.value = width < 560
    cfgStyle.value = {
      left: Math.round(left - rr.left) + 'px',
      right: 'auto',
      width: width + 'px',
      maxWidth: maxW + 'px',
      maxHeight: avail + 'px'
    }
  })
}
function openConfig() {
  configOpen.value = true
  cfgQuery.value = ''
  const idx = cfgMatches.value.findIndex(o => o.value === model.value)
  cfgSel.value = idx >= 0 ? idx : 0
  if (agent.value && !modelFirst.value) onModelOpen()
  nextTick(() => {
    layoutConfig()
    if (cfgSearch.value) cfgSearch.value.focus()
  })
}
function closeConfig(restoreFocus = false) {
  if (!configOpen.value) return
  configOpen.value = false
  cfgQuery.value = ''
  cfgStyle.value = {}
  if (restoreFocus) nextTick(() => { if (cfgBtn.value) cfgBtn.value.focus() })
}
function toggleConfig() {
  if (configOpen.value) closeConfig(false)
  else openConfig()
}
function moveCfgSel(delta) {
  const n = cfgMatches.value.length
  if (!n) return
  let i = cfgSel.value
  for (let k = 0; k < n; k++) {
    i = (i + delta + n) % n
    if (!cfgMatches.value[i].disabled) { cfgSel.value = i; return }
  }
}
function onCfgKey(e) {
  if (e.key === 'Escape') {
    e.preventDefault(); e.stopPropagation(); closeConfig(true); return
  }
  if (e.key === 'ArrowDown') { e.preventDefault(); moveCfgSel(1); return }
  if (e.key === 'ArrowUp') { e.preventDefault(); moveCfgSel(-1); return }
  if (e.key === 'Enter') {
    e.preventDefault()
    const cur = cfgMatches.value[cfgSel.value]
    const pick = (cur && !cur.disabled)
      ? cur : cfgMatches.value.find(o => !o.disabled)
    if (pick) pickCfgModel(pick)
    return
  }
  if (e.key === 'Tab') closeConfig(false)
}
function layoutPops() {
  // 首页输入框位置偏高：命令/@ 浮层自动改向上/向下，并限制高度不顶出视口或钻到顶栏下面
  nextTick(() => {
    const w = wrapEl.value
    if (!w) return
    const r = w.getBoundingClientRect()
    const topbar = document.querySelector('.topbar')
    const topInset = topbar
      ? Math.round(topbar.getBoundingClientRect().bottom) + 8 : 8
    const above = Math.max(120, Math.round(r.top - 8 - topInset))
    const below = Math.round(window.innerHeight - r.bottom - 16)
    const down = above < 180 && below > above
    popDown.value = down
    popMaxHeight.value = Math.max(120, Math.min(300, down ? below : above))
  })
}
function onWinResize() {
  autogrow()
  if (configOpen.value) layoutConfig()
  if (cmdOpen.value || atOpen.value) layoutPops()
}
function onDocDown(e) {
  if (configOpen.value && cfgWrap.value && !cfgWrap.value.contains(e.target)) {
    configOpen.value = false
    cfgQuery.value = ''
  }
}
function onDocKey(e) {
  if (e.key === 'Escape' && configOpen.value) closeConfig(true)
}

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
function selectAgent(name) {
  if (!name || coldStart.value) return
  modelFirst.value = false
  mfModel.value = ''
  configOpen.value = false
  agent.value = name
  model.value = ''
  track('model_select', {
    agent: name,
    model_family: 'auto',
    source_group: 'product_catalog',
    free: false,
    thinking_supported: false,
    is_custom_model: false
  })
  focus()
}
defineExpose({ focus, fill, selectAgent })

let refreshTimer = null
let rosterTimer = null
onMounted(() => {
  loadCatalog()
  loadRoster()
  loadTemplates()
  loadModelFirst()
  nextTick(autogrow)
  document.addEventListener('mousedown', onDocDown, true)
  document.addEventListener('keydown', onDocKey)
  window.addEventListener('resize', onWinResize)
  refreshTimer = setInterval(loadCatalog, 180000)
  rosterTimer = setInterval(loadRoster, 30000)
})
onBeforeUnmount(() => {
  if (refreshTimer) clearInterval(refreshTimer)
  if (rosterTimer) clearInterval(rosterTimer)
  document.removeEventListener('mousedown', onDocDown, true)
  document.removeEventListener('keydown', onDocKey)
  window.removeEventListener('resize', onWinResize)
})

let rosterBusy = false
let catalogBusy = false
let rosterSeq = 0
let catalogSeq = 0
async function loadRoster(fresh = false) {
  // fresh=1 不能被普通轮询在飞时丢弃：允许覆盖并发，旧响应按序号丢弃
  if (rosterBusy && !fresh) return
  const seq = ++rosterSeq
  rosterBusy = true
  try {
    const j = await fetchJson('/api/agent-roster' + (fresh ? '?fresh=1' : ''))
    if (seq !== rosterSeq) return
    if (j && j.ok !== false) {
      roster.value = Array.isArray(j.agents) ? j.agents : []
      rosterLoaded.value = true
    }
  } catch { /* roster 缺席时用内置名单/能力表兜底 */ }
  finally {
    if (seq === rosterSeq) rosterBusy = false
  }
}

async function loadCatalog() {
  if (catalogBusy) return
  const seq = ++catalogSeq
  catalogBusy = true
  try {
    // capabilities 已含 models_detail，正常只需 1 个请求；失败时才回退 /api/models
    let okC = false, okM = false
    try {
      const j3 = await fetchJson('/api/capabilities')
      if (seq === catalogSeq && j3 && j3.ok !== false) {
        caps.value = j3.agents || {}
        okC = true
      }
    } catch { /* 回退 models */ }
    if (!okC && seq === catalogSeq) {
      try {
        const j = await fetchJson('/api/models')
        if (seq === catalogSeq && j && j.ok !== false) {
          catalogs.value = Object.fromEntries(
            Object.entries(j.agents || {})
              .map(([k, v]) => [k, v.catalog || []]))
          okM = true
        }
      } catch { /* 目录缺席 */ }
    }
    if (seq === catalogSeq) catalogError.value = !(okM || okC)
  } finally {
    if (seq === catalogSeq) {
      catalogBusy = false
      catalogLoaded.value = true
    }
  }
}
</script>

<style scoped>
.composer-wrap { position: relative; }
.dc {
  border: 1px solid var(--border);
  border-radius: 18px;
  background: var(--bg-card);
  padding: 16px 16px 10px;
  box-shadow: var(--shadow-panel);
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
.dc-cold {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-top: 10px;
  padding: 10px 12px;
  border: 1px solid var(--border-faint);
  border-radius: 10px;
  background: var(--bg-elev);
  font-size: 13px;
}
.dc-cold b { color: var(--fg); }
.dc-cold span { color: var(--fg-muted, var(--fg)); opacity: 0.8; }
.dc-cold-link, .dc-cold-btn {
  border: 1px solid var(--border-faint);
  border-radius: 8px;
  background: transparent;
  color: var(--accent, var(--fg));
  padding: 3px 9px;
  font-size: 12px;
  cursor: pointer;
  text-decoration: none;
}
.dc-cold-btn:hover, .dc-cold-link:hover { border-color: var(--accent, var(--fg)); }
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
.dc-model-empty {
  font-size: 11px;
  color: var(--fg-faint);
  max-width: 230px;
  line-height: 1.35;
}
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
.cfg-wrap { position: relative; display: inline-flex; }
.cfg-btn { max-width: 236px; }
.cfg-btn .cfg-btn-label {
  max-width: 178px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.cfg-btn .mp-caret { font-size: 10px; opacity: .65; line-height: 1; }
.cfg-btn.open { border-color: var(--border-strong); color: var(--fg); }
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
  top: calc(100% + 8px);
  right: 0;
  z-index: 60;
  width: 440px;
  max-width: calc(100vw - 32px);
  padding: 0;
  border: 1px solid var(--border-strong);
  border-radius: 12px;
  background: var(--bg-card);
  box-shadow: var(--shadow-pop);
  display: flex;
  flex-direction: column;
  overflow: hidden;
}
.params-pop.up { top: auto; bottom: calc(100% + 8px); }
.cfg-head {
  flex: none;
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 9px 8px 8px 12px;
  border-bottom: 1px solid var(--border-faint);
}
.cfg-head-main {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: baseline;
  gap: 8px;
}
.cfg-head-main b { font-size: 12.5px; font-weight: 600; color: var(--fg); white-space: nowrap; }
.cfg-context {
  font-size: 10.5px;
  color: var(--fg-faint);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.cfg-close {
  flex: none;
  width: 24px;
  height: 24px;
  display: grid;
  place-items: center;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--fg-faint);
  font: inherit;
  font-size: 16px;
  line-height: 1;
  cursor: pointer;
}
.cfg-close:hover { color: var(--fg); background: var(--bg-hover); }
.cfg-search { flex: none; padding: 8px 10px 6px; }
.cfg-search input {
  width: 100%;
  box-sizing: border-box;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--bg-elev);
  color: var(--fg);
  font: inherit;
  font-size: 12.5px;
  padding: 7px 9px;
  outline: none;
}
.cfg-search input:focus { border-color: var(--accent-line); }
.cfg-search input::placeholder { color: var(--fg-faint); }
.cfg-body {
  flex: 1 1 auto;
  min-height: 0;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}
.cfg-body.split { flex-direction: row; }
.cfg-models-pane {
  flex: 1 1 0;
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
}
.cfg-side-note { flex: none; }
.cfg-model-list {
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  padding: 0 5px 6px;
}
.cfg-group {
  position: sticky;
  top: 0;
  z-index: 1;
  padding: 7px 13px 4px;
  margin: 0 -5px;
  background: var(--bg-card);
  color: var(--fg-faint);
  font-size: 10.5px;
  font-weight: 600;
  letter-spacing: .02em;
}
.cfg-group:first-child { padding-top: 3px; }
.cfg-opt {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  padding: 7px 8px;
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: var(--fg);
  font: inherit;
  text-align: left;
  cursor: pointer;
}
.cfg-opt.on { background: var(--accent-fill); }
.cfg-opt.cur .cfg-opt-label { color: var(--accent); }
.cfg-opt.off { opacity: .45; cursor: default; }
.cfg-opt-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 1px;
}
.cfg-opt-label { font-size: 12.5px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.cfg-opt-desc { font-size: 11px; color: var(--fg-faint); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.cfg-opt-hint { flex: none; font-family: var(--mono); font-size: 10px; color: var(--fg-faint); }
.cfg-check { flex: none; font-size: 11px; color: var(--accent); }
.cfg-empty { padding: 8px 8px; font-size: 11.5px; color: var(--fg-faint); line-height: 1.5; }
.cfg-param-hint {
  margin: 2px 4px 0;
  padding: 6px 8px;
  border: 1px solid var(--border-faint);
  border-radius: 7px;
  background: var(--bg-elev);
  font-size: 10.5px;
  line-height: 1.5;
  color: var(--fg-dim);
}
.cfg-auto-note { padding: 8px 8px 2px; font-size: 11px; line-height: 1.6; color: var(--fg-dim); }
.cfg-params {
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  padding: 2px 4px 6px;
  border-top: 1px solid var(--border-faint);
}
.cfg-body.split .cfg-params {
  flex: 0 0 272px;
  border-top: 0;
  border-left: 1px solid var(--border-faint);
}
.cfg-pop.narrow .cfg-body.split { flex-direction: column; }
.cfg-pop.narrow .cfg-body.split .cfg-models-pane { flex: 1 1 180px; min-height: 110px; }
.cfg-pop.narrow .cfg-body.split .cfg-params {
  flex: 0 1 auto;
  max-height: 240px;
  border-left: 0;
  border-top: 1px solid var(--border-faint);
}
.cfg-pop.narrow .pp-row { padding: 4px 8px; }
.cfg-pop.narrow .pp-label { padding-top: 3px; }
.cfg-pop.narrow .pp-note { margin-top: 2px; padding-top: 5px; }
.cfg-section-line {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 5px 8px 3px;
  font-size: 10.5px;
  font-weight: 600;
  color: var(--fg-faint);
}
.cfg-section-line small {
  font-weight: 400;
  font-size: 10px;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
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
  padding: 6px 8px;
}
.pp-label {
  flex: 0 0 36px;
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
  padding: 3px 7px;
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
  margin: 4px 4px 0;
  padding: 7px 4px 0;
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
/* 与 MenuPicker / 本单参数共用同一套浮层语言：浮在输入框上方，不把页面顶长 */
.cmd-panel {
  position: absolute;
  left: 0;
  right: 0;
  bottom: calc(100% + 8px);
  z-index: 60;
  margin: 0;
  border: 1px solid var(--border-strong);
  border-radius: 12px;
  background: var(--bg-card);
  box-shadow: var(--shadow-pop);
  max-height: min(300px, calc(100vh - 24px));
  overflow: auto;
  padding: 5px;
}
.cmd-panel.down { top: calc(100% + 8px); bottom: auto; }
.cmd-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  padding: 5px 8px 6px;
  font-size: 10.5px;
  font-weight: 600;
  letter-spacing: .02em;
  color: var(--fg-faint);
  border-bottom: 1px solid var(--border-faint);
  margin-bottom: 2px;
}
.cmd-hint { font-size: 10px; font-weight: 400; color: var(--fg-faint); }
.cmd-item {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  padding: 7px 8px;
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: var(--fg);
  text-align: left;
  font: inherit;
  font-size: 12.5px;
  cursor: pointer;
}
.cmd-item.on, .cmd-item:hover { background: var(--accent-fill); }
.cmd-name {
  flex: 0 0 auto;
  min-width: 86px;
  font-family: var(--mono, ui-monospace, Consolas, monospace);
  font-size: 12px;
  color: var(--accent);
}
.cmd-desc {
  flex: 1 1 auto;
  color: var(--fg-faint);
  font-size: 11px;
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
  border-color: var(--warn-line);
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
  background: var(--warn-soft);
}
.sh-tag.t-payment { color: var(--bad); background: var(--bad-soft); }
.sh-tag.t-ide { color: var(--fg-dim); background: var(--bg-elev); }
@media (max-width: 720px) {
  .dc-hint { display: none; }
  .dc-right { margin-left: 0; width: 100%; justify-content: flex-start; }
  .dc-right .send { margin-left: auto; }
  .cfg-btn { max-width: 210px; }
  .cfg-btn .cfg-btn-label { max-width: 150px; }
}
.tpl-mask {
  position: fixed; inset: 0; z-index: 80;
  background: rgb(0 0 0 / .45);
  display: flex; align-items: center; justify-content: center;
  padding: 20px;
}
.tpl-modal {
  width: min(620px, 100%); max-height: 78vh;
  display: flex; flex-direction: column; gap: 10px;
  padding: 16px 18px;
  border: 1px solid var(--border-strong);
  border-radius: 14px;
  background: var(--bg-card);
  box-shadow: var(--shadow-pop);
}
.tpl-head { display: flex; align-items: center; justify-content: space-between; }
.tpl-head b { font-size: 13px; }
.tpl-x {
  border: 0; background: transparent; color: var(--fg-dim);
  font-size: 16px; line-height: 1; padding: 4px 6px; cursor: pointer;
}
.tpl-x:hover { color: var(--fg); }
.tpl-hint { margin: 0; font-size: 11px; color: var(--fg-faint); }
.tpl-list { flex: 1 1 auto; min-height: 0; overflow: auto; display: flex; flex-direction: column; gap: 6px; }
.tpl-empty { padding: 14px 4px; font-size: 12px; color: var(--fg-faint); }
.tpl-row {
  display: flex; align-items: center; gap: 8px;
  padding: 7px 9px; border: 1px solid var(--border);
  border-radius: 9px; background: var(--bg-elev);
}
.tpl-info { flex: 1 1 auto; min-width: 0; display: flex; flex-direction: column; gap: 1px; }
.tpl-info b { font-size: 12px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.tpl-info small { font-size: 10.5px; color: var(--fg-faint); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.tpl-btn {
  flex: none; border: 1px solid var(--border); border-radius: 7px;
  background: transparent; color: var(--fg-dim); font: inherit;
  font-size: 11px; padding: 5px 8px; cursor: pointer;
}
.tpl-btn:hover:not(:disabled) { border-color: var(--border-strong); color: var(--fg); }
.tpl-btn.primary { border-color: var(--accent-line); color: var(--accent); background: var(--accent-fill); }
.tpl-btn.bad:hover:not(:disabled) { border-color: var(--bad); color: var(--bad); }
.tpl-btn:disabled { opacity: .45; cursor: default; }
.tpl-foot { display: flex; gap: 7px; justify-content: flex-end; padding-top: 4px; border-top: 1px solid var(--border-faint); }
.pp-plan-box {
  margin: 4px 0 6px; padding: 7px 9px; border-radius: 8px;
  border: 1px solid var(--border-faint); background: var(--bg-elev);
  font-size: 11px; line-height: 1.5; color: var(--fg-dim);
}
</style>
