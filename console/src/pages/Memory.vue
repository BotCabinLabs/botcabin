<template>
  <div class="mem-page">
    <header class="mem-head">
      <div>
        <h1>记忆</h1>
        <p>项目记忆、决策偏好、本地工作区与异常告警。</p>
      </div>
      <div v-if="view !== 'decisions'" class="row-actions">
        <button type="button" class="btn" :disabled="loading || alertsLoading" @click="reloadAll">
          {{ loading || alertsLoading ? '刷新中…' : '刷新' }}
        </button>
        <button type="button" class="btn btn-primary" @click="startCreate">新建记忆</button>
      </div>
    </header>

    <!-- 决策记忆并入记忆页：同一页内切换，不再单独占侧栏 -->
    <div class="view-tabs" role="tablist" aria-label="记忆视图">
      <button type="button" role="tab" class="view-tab" :class="{ on: view !== 'decisions' }"
              :aria-selected="view !== 'decisions'" @click="setView('')">记忆与告警</button>
      <button type="button" role="tab" class="view-tab" :class="{ on: view === 'decisions' }"
              :aria-selected="view === 'decisions'" @click="setView('decisions')">决策记忆</button>
    </div>

    <Decisions v-if="view === 'decisions'" embedded />
    <template v-else>
    <div v-if="error" class="err-bar" role="alert">
      <span class="err-text">{{ error }}</span>
      <button type="button" class="btn btn-sm" @click="retryLast">重试</button>
    </div>
    <p v-if="notice" class="ok-bar" role="status">{{ notice }}</p>

    <section class="card" aria-labelledby="alerts-title">
      <div class="card-head">
        <h2 id="alerts-title">异常与告警</h2>
        <div class="seg" role="group" aria-label="统计天数">
          <button v-for="d in dayOptions" :key="d" type="button" class="btn btn-sm"
                  :class="{ on: days === d }" :aria-pressed="days === d" @click="setDays(d)">
            {{ d + ' 天' }}
          </button>
        </div>
      </div>

      <p v-if="alertsLoading" class="empty" role="status">告警加载中…</p>
      <ul v-else-if="alerts.length" class="alert-list" aria-label="异常告警列表">
        <li v-for="(a, idx) in alerts" :key="(a.code || 'alert') + '-' + idx" class="alert-item">
          <div class="alert-top">
            <span class="sev-tag">{{ a.severity === 'warn' ? 'warn / 高' : (a.severity || 'warn') }}</span>
            <code class="code mono">{{ a.code }}</code>
            <b class="alert-title">{{ a.title }}</b>
          </div>
          <div class="alert-meta">{{ '次数：' + (a.count || 0) + ' 次' }}</div>
          <p class="action-text">{{ '建议动作：' + (a.action || '—') }}</p>
        </li>
      </ul>
      <p v-else class="empty">近期无集中异常</p>
    </section>

    <div class="mem-layout">
      <section class="card" aria-labelledby="mem-list-title">
        <div class="card-head">
          <h2 id="mem-list-title">项目记忆</h2>
          <span class="meta">{{ '共 ' + (items.length || 0) + ' 条' }}</span>
        </div>

        <div class="filter-box">
          <div class="filter-row">
            <select class="input select-sm" :value="filterKey" aria-label="项目筛选" @change="onSelectProject">
              <option value="">全部项目</option>
              <option v-for="k in projectKeys" :key="k" :value="k">{{ k }}</option>
            </select>
            <input v-model="filterKey" class="input flex-1" list="memory-project-keys"
                   aria-label="项目标识" placeholder="筛选或输入项目 key" @keyup.enter="applyFilter" />
            <datalist id="memory-project-keys">
              <option v-for="k in projectKeys" :key="'dl-' + k" :value="k"></option>
            </datalist>
            <button type="button" class="btn btn-sm" :disabled="loading" @click="applyFilter">查询</button>
          </div>
          <p class="hint">可填项目目录标识；列表仅存脱敏哈希或自定义标识</p>
        </div>

        <div class="context-box">
          <div class="context-bar">
            <label class="budget-label" for="ctx-budget">上下文预算（字符）</label>
            <input id="ctx-budget" v-model.number="budget" type="number" min="0" max="20000" class="input budget-input" />
            <button type="button" class="btn btn-sm btn-primary" :disabled="contextBusy" @click="previewContext">
              {{ contextBusy ? '生成中…' : '查看上下文包' }}
            </button>
          </div>
          <div v-if="contextVisible" class="context-result">
            <p class="context-meta" role="status">{{ '上下文长度：' + (contextChars || 0) + ' 字符' }}</p>
            <pre class="context-pre">{{ contextText || '当前项目暂无记忆上下文' }}</pre>
          </div>
        </div>

        <p v-if="!loading && !items.length" class="empty">暂无项目记忆，可在右侧新建一条。</p>
        <p v-else-if="loading" class="empty">记忆加载中…</p>

        <ul v-else class="mem-list" aria-label="项目记忆列表">
          <li v-for="item in items" :key="item.id" class="mem-item" :class="{ editing: form.id === item.id }">
            <div class="item-head">
              <span class="star" :title="item.pinned ? '已置顶' : '未置顶'" :aria-label="item.pinned ? '已置顶' : '未置顶'">
                {{ item.pinned ? '★' : '☆' }}
              </span>
              <b class="item-title" data-no-i18n>{{ item.title || '未命名记忆' }}</b>
              <span v-if="item.pinned" class="tag pin-tag">已置顶</span>
            </div>
            <p class="mem-content" data-no-i18n>{{ item.content }}</p>
            <div v-if="item.tags && item.tags.length" class="chips">
              <span v-for="t in item.tags" :key="t" class="tag" data-no-i18n>{{ t }}</span>
            </div>
            <div class="item-foot">
              <div class="item-meta">
                <span class="mono">{{ item.project_key }}</span>
                <span>{{ '更新于 ' + formatTime(item.updated_at) }}</span>
              </div>
              <div class="row-actions wrap">
                <button type="button" class="btn btn-sm" :disabled="busy" @click="editItem(item)">编辑</button>
                <button v-if="confirmDeleteId !== item.id" type="button" class="btn btn-sm danger"
                        @click="confirmDeleteId = item.id">删除</button>
                <template v-else>
                  <button type="button" class="btn btn-sm danger-solid" :disabled="busy"
                          @click="removeItem(item)">确认删除</button>
                  <button type="button" class="btn btn-sm" :disabled="busy" @click="confirmDeleteId = ''">取消</button>
                </template>
              </div>
            </div>
          </li>
        </ul>
      </section>

      <aside class="card form-card" aria-labelledby="mem-form-title">
        <div class="card-head">
          <h2 id="mem-form-title">{{ form.id ? '编辑记忆' : '新建记忆' }}</h2>
          <span v-if="form.id" class="meta mono" data-no-i18n>{{ form.id }}</span>
        </div>

        <form class="form" @submit.prevent="saveForm">
          <label class="field" for="mem-pk">
            <span>项目标识 *</span>
            <input id="mem-pk" v-model="form.project_key" class="input" maxlength="260"
                   placeholder="例如：botcabin 或目录路径" required />
          </label>
          <label class="field" for="mem-title">
            <span>标题</span>
            <input id="mem-title" v-model="form.title" class="input" maxlength="80"
                   placeholder="记忆标题（可选，默认取内容首行）" />
          </label>
          <label class="field" for="mem-content">
            <span>内容 *</span>
            <textarea id="mem-content" v-model="form.content" rows="6" class="input" maxlength="600"
                      placeholder="记录项目约定、决策背景或注意事项" required></textarea>
          </label>
          <label class="field" for="mem-tags">
            <span>标签（逗号分隔，最多 5 个）</span>
            <input id="mem-tags" v-model="form.tagsText" class="input" maxlength="160" placeholder="例如：架构, 规范" />
          </label>
          <label class="check">
            <input v-model="form.pinned" type="checkbox" />
            <span>置顶这条记忆</span>
          </label>
          <div class="row-actions wrap form-actions">
            <button type="submit" class="btn btn-primary" :disabled="busy">
              {{ busy ? '保存中…' : '保存记忆' }}
            </button>
            <button type="button" class="btn" :disabled="busy" @click="startCreate">
              {{ form.id ? '取消编辑' : '清空表单' }}
            </button>
          </div>
        </form>
      </aside>
    </div>

    <section class="card" aria-labelledby="ws-title" data-testid="workspace-panel">
      <div class="card-head">
        <div>
          <h2 id="ws-title">本地工作区</h2>
          <p class="muted-note">工作区目录与备注仅保存在本机；删除工作区不影响已关联的任务记录。</p>
        </div>
        <button type="button" class="btn btn-sm" :disabled="wsLoading || wsBusy || wsLinkBusy" @click="loadWorkspaces">
          {{ wsLoading ? '刷新中…' : '刷新' }}
        </button>
      </div>

      <div v-if="wsError" class="err-bar ws-feedback" role="alert">
        <span class="err-text">{{ wsError }}</span>
        <button type="button" class="btn btn-sm" :disabled="wsLoading || wsBusy" @click="retryWorkspace">重试</button>
      </div>
      <p v-if="wsNotice" class="ok-bar ws-feedback" role="status">{{ wsNotice }}</p>

      <p v-if="wsLoading" class="empty" role="status">工作区加载中…</p>
      <p v-else-if="!workspaces.length" class="empty">暂无本地工作区，可在下方新建。</p>
      <ul v-else class="ws-list" aria-label="本地工作区列表">
        <li v-for="w in workspaces" :key="w.id" class="ws-item">
          <div class="item-head">
            <b class="item-title" data-no-i18n>{{ w.name || '未命名工作区' }}</b>
            <span v-if="!w.enabled" class="tag">已停用</span>
            <span class="meta mono" data-no-i18n>{{ w.id }}</span>
          </div>
          <div class="ws-path mono" data-no-i18n>{{ w.root }}</div>
          <p v-if="w.note" class="ws-note" data-no-i18n>{{ w.note }}</p>
          <div class="item-meta">
            <span>{{ '创建于 ' + formatTime(w.created_at) }}</span>
            <span>{{ '更新于 ' + formatTime(w.updated_at) }}</span>
          </div>
          <div class="row-actions wrap">
            <button type="button" class="btn btn-sm" :disabled="wsBusy || wsLinkBusy" @click="startEditWorkspace(w)">编辑</button>
            <button type="button" class="btn btn-sm" :disabled="wsContextBusy || wsBusy" @click="previewWsContext(w)">
              {{ wsContextBusy && wsContextId === w.id ? '生成中…' : '上下文预览' }}
            </button>
            <button type="button" class="btn btn-sm danger" :disabled="wsBusy || wsLinkBusy" @click="removeWorkspace(w)">删除</button>
          </div>
        </li>
      </ul>

      <div v-if="wsContextVisible" class="ws-context-box" data-testid="workspace-context-preview">
        <p class="context-meta">{{ '工作区上下文：' + (wsContextName || wsContextId) }}</p>
        <pre class="context-pre ws-context-pre">{{ wsContextText || '暂无工作区上下文内容' }}</pre>
      </div>

      <form class="form ws-form" @submit.prevent="saveWorkspace">
        <h3 class="ws-sub-title">{{ wsForm.id ? '编辑工作区' : '新建工作区' }}</h3>
        <p v-if="wsForm.id" class="hint">根目录在创建后不可修改，仅支持编辑名称与备注。</p>
        <div class="ws-form-grid">
          <label class="field" for="ws-name">
            <span>名称 *</span>
            <input id="ws-name" v-model="wsForm.name" class="input" maxlength="60" placeholder="工作区名称（必填）" required />
          </label>
          <label class="field" for="ws-root">
            <span>根目录 *</span>
            <input id="ws-root" v-model="wsForm.root" class="input mono" placeholder="本机绝对路径（必填）"
                   :disabled="!!wsForm.id || wsBusy" required />
          </label>
          <label class="field" for="ws-note">
            <span>备注（可选）</span>
            <input id="ws-note" v-model="wsForm.note" class="input" maxlength="200" placeholder="备注（可选，例如用途说明）" />
          </label>
        </div>
        <div class="row-actions wrap form-actions">
          <button type="button" class="btn btn-primary"
                  :disabled="wsBusy || wsLinkBusy || !String(wsForm.name || '').trim() || (!wsForm.id && !String(wsForm.root || '').trim())"
                  @click="saveWorkspace">
            {{ wsBusy ? '保存中…' : (wsForm.id ? '保存修改' : '新建工作区') }}
          </button>
          <button v-if="wsForm.id" type="button" class="btn" :disabled="wsBusy" @click="resetWorkspaceForm">取消编辑</button>
        </div>
      </form>

      <div class="ws-link-box">
        <h3 class="ws-sub-title">关联任务</h3>
        <div class="ws-link-row">
          <input v-model="wsLinkTaskId" class="input flex-1" placeholder="输入 task_id" aria-label="任务 ID" />
          <select v-model="wsLinkWorkspaceId" class="input select-sm" aria-label="选择工作区">
            <option value="">选择工作区</option>
            <option v-for="w in workspaces" :key="'ws-link-' + w.id" :value="w.id">{{ w.name }}</option>
          </select>
          <button type="button" class="btn btn-sm btn-primary"
                  :disabled="wsLinkBusy || wsBusy || !String(wsLinkTaskId || '').trim() || !wsLinkWorkspaceId"
                  @click="linkWorkspaceTask">
            {{ wsLinkBusy ? '关联中…' : '关联任务' }}
          </button>
        </div>
      </div>
    </section>

    <section class="card" aria-labelledby="a2a-title" data-testid="a2a-panel">
      <div class="card-head">
        <div>
          <h2 id="a2a-title">A2A 互操作（实验）</h2>
          <p class="muted-note">允许其他 Agent 通过 A2A 协议派发或查询任务。默认全部关闭，需显式开启并在「远程接入」配置访问令牌。</p>
        </div>
        <span class="meta mono">POST /a2a · /.well-known/agent-card.json</span>
      </div>
      <div class="a2a-switches">
        <label class="switch-item">
          <input type="checkbox" :checked="a2aPrefs.enabled" :disabled="a2aBusy" @change="toggleA2a('enabled', $event.target.checked)" />
          <span>允许外部 A2A 访问本服务</span>
        </label>
        <label class="switch-item">
          <input type="checkbox" :checked="a2aPrefs.allow_submit" :disabled="a2aBusy || !a2aPrefs.enabled" @change="toggleA2a('allow_submit', $event.target.checked)" />
          <span>允许通过 A2A 提交新任务（需 submit 权限令牌）</span>
        </label>
      </div>

      <div class="a2a-sub">
        <h3>远端 A2A 执行体（派任务给远端 Agent，不走本机界面）</h3>
        <p v-if="a2aRemotes.length === 0" class="empty">尚未添加远端执行体。凭据只支持环境变量名，地址仅允许公网 http/https。</p>
        <ul v-else class="remote-list">
          <li v-for="r in a2aRemotes" :key="r.id" class="remote-item">
            <div class="remote-top">
              <b>{{ r.name }}</b>
              <span class="meta">{{ r.enabled ? '已启用' : '已停用' }}</span>
              <span class="meta">{{ r.has_env_token ? '凭据环境变量已就绪' : (r.token_env ? '未设置凭据环境变量' : '无鉴权') }}</span>
            </div>
            <div class="meta mono">{{ r.card_url }}</div>
            <div class="row-actions wrap remote-ops">
              <button type="button" class="btn btn-sm" :disabled="a2aBusy" @click="toggleRemote(r)">{{ r.enabled ? '停用' : '启用' }}</button>
              <button type="button" class="btn btn-sm" :disabled="a2aBusy" @click="openRemoteSend(r)">发测试任务</button>
              <button type="button" class="btn btn-sm danger" :disabled="a2aBusy" @click="removeRemote(r.id)">移除</button>
            </div>
            <div v-if="remoteSendId === r.id" class="remote-send-box">
              <textarea v-model="remoteSendText" rows="2" class="input mono" placeholder="输入要通过 A2A 发给远端 Agent 的任务文本"></textarea>
              <div class="row-actions">
                <button type="button" class="btn btn-sm btn-primary" :disabled="a2aBusy || !remoteSendText.trim()" @click="sendRemote(r)">发送</button>
                <button type="button" class="btn btn-sm" @click="remoteSendId = ''">取消</button>
              </div>
              <p v-if="remoteSendResult" class="remote-reply">{{ remoteSendResult }}</p>
            </div>
          </li>
        </ul>

        <div class="remote-add">
          <input v-model="remoteForm.name" class="input input-sm" placeholder="名称（例如 远端代码审查 Agent）" aria-label="远端名称" />
          <input v-model="remoteForm.card_url" class="input input-sm mono" placeholder="Agent Card URL (https://.../.well-known/agent-card.json)" aria-label="远端 Agent Card 地址" />
          <input v-model="remoteForm.token_env" class="input input-sm mono" placeholder="可选：令牌环境变量名（如 A2A_REMOTE_TOKEN）" aria-label="凭据环境变量名" />
          <label class="check-inline"><input v-model="remoteForm.test" type="checkbox" /> 添加前先测试连接</label>
          <button type="button" class="btn btn-sm btn-primary" :disabled="a2aBusy || !remoteForm.name.trim() || !remoteForm.card_url.trim()" @click="addRemote">添加远端</button>
        </div>
      </div>
    </section>
    </template>

  </div>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import Decisions from './Decisions.vue'
import { track } from '../analytics.js'
import { api } from '../api.js'

const route = useRoute()
const router = useRouter()
// 页内视图：'' = 记忆与告警，'decisions' = 决策记忆（/decisions 重定向到这里）
const view = computed(() => (String(route.query.view || '') === 'decisions' ? 'decisions' : ''))
function setView(v) {
  router.replace({ path: '/memory', query: v ? { view: v } : {} })
}

const dayOptions = [7, 14, 30]
const days = ref(7)
const alerts = ref([])
const alertsLoading = ref(false)

const items = ref([])
const loading = ref(false)
const busy = ref(false)
const appliedKey = ref('')
const filterKey = ref('')
const knownKeys = ref([])
const confirmDeleteId = ref('')

const budget = ref(1200)
const contextBusy = ref(false)
const contextVisible = ref(false)
const contextText = ref('')
const contextChars = ref(0)

const error = ref('')
const notice = ref('')
const retryFn = ref(null)

const emptyForm = (pk = '') => ({ id: '', project_key: pk, title: '', content: '', tagsText: '', pinned: false })
const form = ref(emptyForm())

const projectKeys = computed(() => {
  const fromItems = (items.value || []).map(x => x && x.project_key).filter(Boolean)
  return [...new Set([...knownKeys.value, ...fromItems])].sort()
})

function ensureOk(r, fallback) {
  if (!r || r.ok === false || r.ok === undefined) {
    throw new Error((r && r.message) || fallback || '操作失败')
  }
}

function rememberKeys(rows) {
  const keys = (rows || []).map(x => x && x.project_key).filter(Boolean)
  knownKeys.value = [...new Set([...knownKeys.value, ...keys])]
}

function formatTime(val) {
  const n = Number(val || 0)
  if (!n) return '—'
  const ms = n > 1e12 ? n : n * 1000
  const d = new Date(ms)
  return Number.isNaN(d.getTime()) ? String(val) : d.toLocaleString()
}

async function loadAlerts(targetDays = days.value) {
  alertsLoading.value = true
  try {
    const r = await api.insightsAlerts(targetDays)
    ensureOk(r, '加载异常告警失败')
    alerts.value = Array.isArray(r.alerts) ? r.alerts : []
  } catch (e) {
    alerts.value = []
    error.value = (e && e.message) || '加载异常告警失败'
    retryFn.value = () => loadAlerts(targetDays)
  } finally {
    alertsLoading.value = false
  }
}

async function loadMemories(key = appliedKey.value) {
  loading.value = true
  try {
    const pk = String(key || '').trim()
    const r = await api.memoryList(pk)
    ensureOk(r, '加载项目记忆失败')
    items.value = Array.isArray(r.items) ? r.items : []
    rememberKeys(items.value)
  } catch (e) {
    error.value = (e && e.message) || '加载项目记忆失败'
    retryFn.value = () => loadMemories(key)
  } finally {
    loading.value = false
  }
}

function reloadAll() {
  error.value = ''
  notice.value = ''
  loadAlerts(days.value)
  loadMemories()
  loadWorkspaces()
}

function setDays(d) {
  if (days.value === d) return
  days.value = d
  error.value = ''
  loadAlerts(d)
}

function applyFilter() {
  error.value = ''
  appliedKey.value = String(filterKey.value || '').trim()
  loadMemories(appliedKey.value)
}

function onSelectProject(e) {
  filterKey.value = e.target.value || ''
  applyFilter()
}

function previewContext() {
  return runPreviewContext()
}

async function runPreviewContext() {
  const pk = String(filterKey.value || '').trim() || String(form.value.project_key || '').trim()
  if (!pk) {
    error.value = '请先填写项目标识再查看上下文包'
    retryFn.value = null
    return
  }
  contextBusy.value = true
  error.value = ''
  try {
    const b = Math.max(0, Math.min(20000, Number(budget.value) || 1200))
    const r = await api.memoryContext(pk, b)
    ensureOk(r, '生成上下文包失败')
    contextText.value = r.context || ''
    contextChars.value = Number.isFinite(Number(r.chars)) ? Number(r.chars) : contextText.value.length
    contextVisible.value = true
  } catch (e) {
    contextVisible.value = false
    error.value = (e && e.message) || '生成上下文包失败'
    retryFn.value = runPreviewContext
  } finally {
    contextBusy.value = false
  }
}

function startCreate() {
  form.value = emptyForm(String(filterKey.value || '').trim())
  confirmDeleteId.value = ''
  error.value = ''
  notice.value = ''
}

function editItem(item) {
  form.value = {
    id: item.id || '',
    project_key: item.project_key || '',
    title: item.title || '',
    content: item.content || '',
    tagsText: Array.isArray(item.tags) ? item.tags.join(', ') : '',
    pinned: !!item.pinned,
  }
  confirmDeleteId.value = ''
  error.value = ''
  notice.value = ''
}

async function saveForm() {
  if (busy.value) return
  error.value = ''
  notice.value = ''
  const pk = String(form.value.project_key || '').trim()
  const content = String(form.value.content || '').trim()
  if (!pk || !content) {
    error.value = '请填写项目标识与记忆内容'
    return
  }
  const tags = String(form.value.tagsText || '').split(/[,，]/).map(s => s.trim()).filter(Boolean).slice(0, 5)
  const payload = {
    project_key: pk, title: form.value.title.trim(), content, tags,
    pinned: !!form.value.pinned, source: 'manual',
  }
  if (form.value.id) payload.id = form.value.id
  busy.value = true
  try {
    const r = await api.memorySave(payload)
    ensureOk(r, '保存项目记忆失败')
    filterKey.value = appliedKey.value
    await loadMemories(appliedKey.value)
    form.value = emptyForm(pk)
    notice.value = '记忆已保存'
    track('task_action', { action: 'memory_save', result: 'ok' })
  } catch (e) {
    track('task_action', { action: 'memory_save', result: 'failed' })
    error.value = (e && e.message) || '保存项目记忆失败'
    retryFn.value = saveForm
  } finally {
    busy.value = false
  }
}

async function removeItem(item) {
  if (busy.value || !item || !item.id) return
  busy.value = true
  error.value = ''
  notice.value = ''
  try {
    const r = await api.memoryDelete(item.id)
    ensureOk(r, '删除项目记忆失败')
    confirmDeleteId.value = ''
    if (form.value.id === item.id) startCreate()
    await loadMemories(appliedKey.value)
    notice.value = '已删除该记忆'
    track('task_action', { action: 'memory_delete', result: 'ok' })
  } catch (e) {
    track('task_action', { action: 'memory_delete', result: 'failed' })
    error.value = (e && e.message) || '删除项目记忆失败'
    retryFn.value = () => removeItem(item)
  } finally {
    busy.value = false
  }
}

function retryLast() {
  error.value = ''
  if (typeof retryFn.value === 'function') retryFn.value()
  else reloadAll()
}


const a2aPrefs = ref({ enabled: false, allow_submit: false })
const a2aRemotes = ref([])
const a2aBusy = ref(false)
const remoteForm = ref({ name: '', card_url: '', token_env: '', test: false })
const remoteSendId = ref('')
const remoteSendText = ref('')
const remoteSendResult = ref('')

async function loadA2a() {
  try {
    const [p, r] = await Promise.all([api.a2aPrefs(), api.a2aRemotes()])
    if (p && p.ok !== false && p.prefs) a2aPrefs.value = p.prefs
    if (r && r.ok !== false && Array.isArray(r.items)) a2aRemotes.value = r.items
  } catch (e) {
    // A2A 面板加载失败只显示在面板提示，不影响记忆主流程
  }
}

async function toggleA2a(key, val) {
  a2aBusy.value = true
  error.value = ''
  try {
    const next = { ...a2aPrefs.value, [key]: val }
    const r = await api.a2aPrefsSet(next)
    if (!r || r.ok === false) throw new Error((r && r.message) || '保存 A2A 设置失败')
    a2aPrefs.value = r.prefs || next
    notice.value = 'A2A 设置已保存'
  } catch (e) {
    error.value = (e && e.message) || '保存 A2A 设置失败'
  } finally {
    a2aBusy.value = false
  }
}

async function addRemote() {
  a2aBusy.value = true
  error.value = ''
  try {
    const r = await api.a2aRemoteAdd({ ...remoteForm.value })
    if (!r || r.ok === false) throw new Error((r && r.message) || '添加远端失败')
    remoteForm.value = { name: '', card_url: '', token_env: '', test: false }
    await loadA2a()
    notice.value = '远端已添加（需点「启用」才会派单）'
  } catch (e) {
    error.value = (e && e.message) || '添加远端失败'
  } finally {
    a2aBusy.value = false
  }
}

async function toggleRemote(r) {
  a2aBusy.value = true
  try {
    const res = await api.a2aRemoteToggle(r.id, !r.enabled)
    if (!res || res.ok === false) throw new Error((res && res.message) || '切换失败')
    await loadA2a()
  } catch (e) {
    error.value = (e && e.message) || '切换远端失败'
  } finally {
    a2aBusy.value = false
  }
}

async function removeRemote(id) {
  a2aBusy.value = true
  try {
    const res = await api.a2aRemoteRemove(id)
    if (!res || res.ok === false) throw new Error((res && res.message) || '移除失败')
    await loadA2a()
  } catch (e) {
    error.value = (e && e.message) || '移除远端失败'
  } finally {
    a2aBusy.value = false
  }
}

function openRemoteSend(r) {
  remoteSendId.value = remoteSendId.value === r.id ? '' : r.id
  remoteSendResult.value = ''
  remoteSendText.value = ''
}

async function sendRemote(r) {
  a2aBusy.value = true
  error.value = ''
  remoteSendResult.value = ''
  try {
    const res = await api.a2aRemoteSend(r.id, remoteSendText.value)
    if (!res || res.ok === false) throw new Error((res && res.message) || '发送失败')
    remoteSendResult.value = (res.reply || res.message || JSON.stringify(res)).slice(0, 1000)
  } catch (e) {
    error.value = (e && e.message) || '发送远端任务失败'
  } finally {
    a2aBusy.value = false
  }
}

const workspaces = ref([])
const wsLoading = ref(false)
const wsBusy = ref(false)
const wsLinkBusy = ref(false)
const wsContextBusy = ref(false)
const wsError = ref('')
const wsNotice = ref('')
const wsForm = ref({ id: '', name: '', root: '', note: '' })
const wsLinkTaskId = ref('')
const wsLinkWorkspaceId = ref('')
const wsContextVisible = ref(false)
const wsContextId = ref('')
const wsContextName = ref('')
const wsContextText = ref('')

function resetWorkspaceForm() {
  wsForm.value = { id: '', name: '', root: '', note: '' }
}

function startEditWorkspace(w) {
  if (!w || !w.id) return
  wsForm.value = { id: w.id, name: w.name || '', root: '', note: w.note || '' }
  wsError.value = ''
  wsNotice.value = ''
}

async function loadWorkspaces() {
  if (wsLoading.value) return
  wsLoading.value = true
  try {
    const r = await api.workspaces()
    ensureOk(r, '加载本地工作区失败')
    workspaces.value = Array.isArray(r.items) ? r.items : (Array.isArray(r.list) ? r.list : [])
    if (!workspaces.value.some(x => x && x.id === wsLinkWorkspaceId.value)) {
      wsLinkWorkspaceId.value = workspaces.value.length ? workspaces.value[0].id : ''
    }
  } catch (e) {
    wsError.value = (e && e.message) || '加载本地工作区失败'
  } finally {
    wsLoading.value = false
  }
}

function retryWorkspace() {
  wsError.value = ''
  loadWorkspaces()
}

async function saveWorkspace() {
  if (wsBusy.value || wsLinkBusy.value) return
  wsError.value = ''
  wsNotice.value = ''
  const wid = String(wsForm.value.id || '').trim()
  const name = String(wsForm.value.name || '').trim()
  const root = String(wsForm.value.root || '').trim()
  const note = String(wsForm.value.note || '').trim()
  if (!name || (!wid && !root)) {
    wsError.value = '请填写工作区名称与根目录'
    return
  }
  wsBusy.value = true
  try {
    const payload = wid ? { id: wid, name, note } : { name, root, note }
    const r = await api.workspaceSave(payload)
    ensureOk(r, '保存本地工作区失败')
    resetWorkspaceForm()
    await loadWorkspaces()
    wsNotice.value = wid ? '工作区已更新' : '工作区已创建'
    track('task_action', { action: 'workspace_save', result: 'ok' })
  } catch (e) {
    track('task_action', { action: 'workspace_save', result: 'failed' })
    wsError.value = (e && e.message) || '保存本地工作区失败'
  } finally {
    wsBusy.value = false
  }
}

async function removeWorkspace(w) {
  if (wsBusy.value || wsLinkBusy.value || !w || !w.id) return
  if (!window.confirm('确定删除该工作区吗？删除仅移除工作区定义，不影响任务记录。')) return
  wsBusy.value = true
  wsError.value = ''
  wsNotice.value = ''
  try {
    const r = await api.workspaceDelete(w.id)
    ensureOk(r, '删除本地工作区失败')
    if (wsForm.value.id === w.id) resetWorkspaceForm()
    if (wsContextId.value === w.id) wsContextVisible.value = false
    await loadWorkspaces()
    wsNotice.value = '已删除工作区，任务记录不受影响'
    track('task_action', { action: 'workspace_delete', result: 'ok' })
  } catch (e) {
    track('task_action', { action: 'workspace_delete', result: 'failed' })
    wsError.value = (e && e.message) || '删除本地工作区失败'
  } finally {
    wsBusy.value = false
  }
}

async function previewWsContext(w) {
  if (wsContextBusy.value || wsBusy.value || !w || !w.id) return
  wsContextBusy.value = true
  wsContextId.value = w.id
  wsContextName.value = w.name || w.id
  wsContextVisible.value = true
  wsError.value = ''
  try {
    const r = await api.workspaceContext(w.id)
    ensureOk(r, '获取工作区上下文失败')
    wsContextText.value = String(r.context || r.brief || '')
  } catch (e) {
    wsContextVisible.value = false
    wsContextText.value = ''
    wsError.value = (e && e.message) || '获取工作区上下文失败'
  } finally {
    wsContextBusy.value = false
  }
}

async function linkWorkspaceTask() {
  if (wsLinkBusy.value || wsBusy.value) return
  wsError.value = ''
  wsNotice.value = ''
  const taskId = String(wsLinkTaskId.value || '').trim()
  const wid = String(wsLinkWorkspaceId.value || '').trim()
  if (!taskId || !wid) {
    wsError.value = '请填写 task_id 并选择工作区'
    return
  }
  wsLinkBusy.value = true
  try {
    const r = await api.workspaceLink(taskId, wid)
    ensureOk(r, '关联任务到工作区失败')
    wsLinkTaskId.value = ''
    wsNotice.value = '任务已关联到工作区'
  } catch (e) {
    wsError.value = (e && e.message) || '关联任务到工作区失败'
  } finally {
    wsLinkBusy.value = false
  }
}

onMounted(() => {
  loadAlerts(7)
  loadMemories('')
  loadA2a()
  loadWorkspaces()
})
</script>

<style scoped>
.mem-page { display: flex; flex-direction: column; gap: 14px; color: var(--fg); min-width: 0; max-width: 100%; overflow-x: hidden; }
.view-tabs { display: inline-flex; align-self: flex-start; gap: 2px; padding: 3px; border: 1px solid var(--border-faint); border-radius: 10px; background: var(--bg-elev); }
.view-tab { border: 0; background: transparent; color: var(--fg-muted); font-size: 12.5px; padding: 5px 14px; border-radius: 8px; cursor: pointer; }
.view-tab:hover { color: var(--fg); background: var(--bg-hover); }
.view-tab.on { background: var(--bg-active); color: var(--fg); font-weight: 600; }
.mem-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; flex-wrap: wrap; }
.mem-head h1 { margin: 0; font-size: 20px; font-weight: 650; }
.mem-head p { margin: 6px 0 0; font-size: 12px; color: var(--fg-muted); }
.row-actions { display: flex; align-items: center; gap: 6px; min-width: 0; }
.wrap { flex-wrap: wrap; }

.mem-layout { display: grid; grid-template-columns: minmax(0, 1.35fr) minmax(280px, 1fr); gap: 14px; align-items: start; min-width: 0; }
.card { background: var(--bg-card); border: 1px solid var(--border-faint); border-radius: var(--r); padding: 14px; min-width: 0; max-width: 100%; }
.card-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; margin-bottom: 12px; }
.card h2 { margin: 0; font-size: 14px; font-weight: 600; }
.meta { color: var(--fg-faint); font-size: 11px; overflow-wrap: anywhere; }
.mono { font-family: var(--mono); }
.empty { color: var(--fg-muted); font-size: 12px; padding: 18px 0; text-align: center; margin: 0; }

.btn { display: inline-flex; align-items: center; justify-content: center; min-height: 30px; padding: 0 11px; max-width: 100%;
  border: 1px solid var(--border-faint); border-radius: var(--r); background: var(--bg-card); color: var(--fg);
  font: inherit; font-size: 12px; cursor: pointer; }
.btn:hover:not(:disabled) { background: var(--bg-hover); }
.btn:disabled { opacity: .5; cursor: default; }
.btn-sm { min-height: 26px; padding: 0 8px; font-size: 11.5px; }
.btn-primary { border-color: var(--accent-line); background: var(--accent-soft); color: var(--accent); font-weight: 600; }
.btn-sm.on { border-color: var(--accent-line); background: var(--accent-soft); color: var(--accent); }
.danger { color: var(--bad); }
.danger-solid { background: var(--bad); border-color: var(--bad); color: #fff; }

.err-bar { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; padding: 9px 12px;
  border-radius: var(--r); border: 1px solid var(--bad); color: var(--bad); font-size: 12px; }
.err-text { overflow-wrap: anywhere; min-width: 0; }
.ok-bar { margin: 0; padding: 9px 12px; border-radius: var(--r); border: 1px solid var(--accent-line); color: var(--accent); font-size: 12px; }

.seg { display: flex; align-items: center; gap: 4px; flex-wrap: wrap; }
.alert-list { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 8px; }
.alert-item { border: 1px solid var(--border-faint); border-radius: var(--r); padding: 10px 11px; min-width: 0; }
.alert-top { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; min-width: 0; }
.sev-tag { padding: 1px 7px; border-radius: 99px; border: 1px solid var(--warn, var(--border-faint)); color: var(--warn, var(--fg)); font-size: 10.5px; font-weight: 600; }
.code { font-size: 11px; color: var(--fg-muted); overflow-wrap: anywhere; }
.alert-title { font-size: 12.5px; overflow-wrap: anywhere; min-width: 0; }
.alert-meta { margin-top: 6px; font-size: 11px; color: var(--fg-muted); }
.action-text { margin: 4px 0 0; font-size: 12px; color: var(--fg-muted); line-height: 1.5; overflow-wrap: anywhere; }

.filter-box { display: flex; flex-direction: column; gap: 6px; margin-bottom: 10px; }
.filter-row { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; min-width: 0; }
.hint { margin: 0; font-size: 11px; color: var(--fg-faint); overflow-wrap: anywhere; }

.context-box { border: 1px solid var(--border-faint); border-radius: var(--r); padding: 10px; margin-bottom: 12px; }
.context-bar { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; min-width: 0; }
.budget-label { font-size: 12px; color: var(--fg-muted); }
.budget-input { max-width: 120px; }
.context-result { margin-top: 8px; }
.context-meta { margin: 0 0 6px; font-size: 11px; color: var(--fg-faint); }
.context-pre { margin: 0; padding: 9px; max-height: 240px; overflow: auto; white-space: pre-wrap; overflow-wrap: anywhere;
  background: var(--bg); border: 1px solid var(--border-faint); border-radius: var(--r); font-size: 11.5px; color: var(--fg); }

.mem-list { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 8px; }
.mem-item { border: 1px solid var(--border-faint); border-radius: var(--r); padding: 10px 11px; min-width: 0; display: flex; flex-direction: column; gap: 7px; }
.mem-item.editing { border-color: var(--accent-line); }
.item-head { display: flex; align-items: center; gap: 7px; flex-wrap: wrap; min-width: 0; }
.star { color: var(--accent); font-size: 14px; line-height: 1; }
.item-title { font-size: 13px; overflow-wrap: anywhere; min-width: 0; word-break: break-word; }
.mem-content { margin: 0; font-size: 12px; color: var(--fg-muted); line-height: 1.55; white-space: pre-wrap; overflow-wrap: anywhere; word-break: break-word; }
.chips { display: flex; flex-wrap: wrap; gap: 5px; }
.tag { padding: 1px 6px; border-radius: 99px; border: 1px solid var(--border-faint); font-size: 10.5px; color: var(--fg-muted); overflow-wrap: anywhere; }
.pin-tag { color: var(--accent); }
.item-foot { display: flex; flex-direction: column; gap: 6px; min-width: 0; }
.item-meta { display: flex; flex-wrap: wrap; gap: 4px 10px; font-size: 11px; color: var(--fg-faint); overflow-wrap: anywhere; }

.form { display: flex; flex-direction: column; gap: 10px; }
.field { display: flex; flex-direction: column; gap: 5px; font-size: 12px; color: var(--fg-muted); min-width: 0; }
.input { width: 100%; box-sizing: border-box; padding: 7px 9px; border: 1px solid var(--border-faint); border-radius: var(--r);
  background: var(--bg); color: var(--fg); font: inherit; font-size: 12px; outline: none; min-width: 0; max-width: 100%; }
.input:focus { border-color: var(--accent-line); }
.flex-1 { flex: 1 1 160px; width: auto; }
.select-sm { width: auto; max-width: 170px; flex: 0 1 170px; }
textarea.input { resize: vertical; line-height: 1.5; }
.check { display: inline-flex; align-items: center; gap: 6px; font-size: 12px; color: var(--fg-muted); }
.form-actions { margin-top: 4px; }

@media (max-width: 960px) {
  .mem-layout { grid-template-columns: minmax(0, 1fr); }
}
@media (max-width: 480px) {
  .card { padding: 11px; }
  .select-sm, .flex-1, .budget-input { max-width: 100%; flex: 1 1 100%; width: 100%; }
}

.a2a-switches { display: flex; flex-direction: column; gap: 8px; margin-bottom: 14px; }
.switch-item { display: flex; align-items: center; gap: 8px; font-size: 12.5px; cursor: pointer; }
.muted-note { margin: 4px 0 0; color: var(--fg-muted); font-size: 12px; }
.a2a-sub { border-top: 1px solid var(--border-faint); padding-top: 12px; }
.a2a-sub h3 { margin: 0 0 8px; font-size: 13px; }
.remote-list { list-style: none; padding: 0; margin: 0 0 12px; display: flex; flex-direction: column; gap: 8px; }
.remote-item { border: 1px solid var(--border-faint); border-radius: var(--r); padding: 10px; }
.remote-top { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; margin-bottom: 4px; }
.remote-ops { margin-top: 8px; }
.remote-add { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
.input-sm { flex: 1 1 200px; min-height: 30px; padding: 4px 9px; font-size: 12px; border: 1px solid var(--border-faint); border-radius: var(--r); background: var(--bg-card); color: var(--fg); min-width: 0; }
.check-inline { display: inline-flex; align-items: center; gap: 5px; font-size: 12px; }
.remote-send-box { margin-top: 8px; display: flex; flex-direction: column; gap: 6px; }
.remote-reply { margin: 4px 0 0; font-size: 12px; color: var(--fg-muted); white-space: pre-wrap; overflow-wrap: anywhere; }

.ws-feedback { margin-bottom: 10px; }
.ws-list { list-style: none; margin: 0 0 12px; padding: 0; display: flex; flex-direction: column; gap: 8px; }
.ws-item { border: 1px solid var(--border-faint); border-radius: var(--r); padding: 10px 11px; min-width: 0; display: flex; flex-direction: column; gap: 6px; }
.ws-path { font-size: 11.5px; color: var(--fg-muted); overflow-wrap: anywhere; word-break: break-all; }
.ws-note { margin: 0; font-size: 12px; color: var(--fg-muted); overflow-wrap: anywhere; }
.ws-context-box { margin-bottom: 12px; }
.ws-context-pre { white-space: pre-wrap; }
.ws-form { border-top: 1px solid var(--border-faint); padding-top: 12px; margin-bottom: 12px; }
.ws-sub-title { margin: 0; font-size: 13px; font-weight: 600; color: var(--fg); }
.ws-form-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 10px; min-width: 0; }
.ws-link-box { border-top: 1px solid var(--border-faint); padding-top: 12px; display: flex; flex-direction: column; gap: 8px; }
.ws-link-row { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; min-width: 0; }
@media (max-width: 480px) {
  .ws-link-row .input, .ws-link-row .select-sm { flex: 1 1 100%; width: 100%; max-width: 100%; }
}
</style>
