<template>
  <div class="tpl-page" :class="{ embedded }">
    <header class="tpl-head" :class="{ embedded }">
      <div v-if="!embedded">
        <h1>模板库</h1>
        <p>常用任务、计划与流水线模板；仅保存在本机。</p>
      </div>
      <div class="tpl-head-actions">
        <button type="button" class="btn" :disabled="loading" @click="loadTemplates">
          {{ loading ? '刷新中…' : '刷新' }}
        </button>
        <button type="button" class="btn btn-primary" @click="startCreate">新建模板</button>
      </div>
    </header>

    <p v-if="error" class="msg msg-error" role="alert">{{ error }}</p>
    <p v-if="notice" class="msg msg-ok" role="status">{{ notice }}</p>

    <div class="tpl-layout">
      <section class="card list-card" aria-label="模板列表">
        <div class="card-head">
          <h2>全部模板（{{ (items.length || 0) + ' / ' + (limits.max_templates || 50) }}）</h2>
          <div class="row-actions">
            <button type="button" class="btn btn-sm" @click="exportAll">导出全部</button>
          </div>
        </div>

        <p v-if="!loading && !items.length" class="empty">
          还没有模板。点「新建模板」，或在下方导入 JSON。
        </p>

        <ul v-else class="tpl-list">
          <li v-for="item in items" :key="item.id" class="tpl-item"
              :class="{ active: form.id && form.id === item.id }">
            <div class="tpl-item-main">
              <div class="tpl-item-title">
                <b>{{ item.name }}</b>
                <span class="tag">{{ kindLabel(item.kind) }}</span>
              </div>
              <p v-if="item.description" class="muted">{{ item.description }}</p>
              <p v-else-if="item.goal" class="muted goal-line">{{ item.goal }}</p>
              <div class="meta">
                {{ ((item.steps || []).length) + ' 步 · 变量：' + ((item.variables || []).join(', ') || '无') }}
              </div>
            </div>
            <div class="row-actions wrap">
              <button type="button" class="btn btn-sm" @click="editTemplate(item)">编辑</button>
              <button type="button" class="btn btn-sm" @click="choosePreview(item)">预览</button>
              <button type="button" class="btn btn-sm" @click="doExport(item.id)">导出</button>
              <button v-if="confirmDeleteId !== item.id" type="button" class="btn btn-sm danger"
                      @click="confirmDeleteId = item.id">删除</button>
              <template v-else>
                <button type="button" class="btn btn-sm danger-solid" :disabled="busy"
                        @click="removeTemplate(item)">确认删除</button>
                <button type="button" class="btn btn-sm" @click="confirmDeleteId = ''">取消</button>
              </template>
            </div>
          </li>
        </ul>

        <div class="io-box">
          <h3>导入 JSON</h3>
          <p class="muted">可粘贴单个模板、模板数组或导出文件；同名默认不覆盖。</p>
          <textarea v-model="importText" rows="5" class="input mono"
                    placeholder='粘贴 JSON，例如 {"name":"日报整理","kind":"task","goal":"整理 {{topic}}","variables":["topic"],"steps":[{"title":"整理","instruction":"汇总 {{topic}}"}]}'></textarea>
          <div class="row-actions between wrap">
            <label class="check"><input v-model="importOverwrite" type="checkbox" /> 覆盖已有同名/同 ID 模板</label>
            <button type="button" class="btn btn-primary btn-sm" :disabled="busy || !importText.trim()"
                    @click="doImport">导入</button>
          </div>
        </div>

        <div v-if="exportText" class="io-box">
          <div class="row-actions between">
            <h3>导出内容</h3>
            <div class="row-actions">
              <button type="button" class="btn btn-sm" @click="copyExport">复制 JSON</button>
              <button type="button" class="btn btn-sm" @click="downloadExport">下载 JSON</button>
            </div>
          </div>
          <textarea v-model="exportText" rows="6" readonly class="input mono"></textarea>
        </div>
      </section>

      <div class="side-col">
        <section class="card edit-card" aria-label="模板编辑">
          <div class="card-head">
            <h2>{{ form.id ? '编辑模板' : '新建模板' }}</h2>
            <span v-if="form.id" class="meta mono">{{ form.id }}</span>
          </div>

          <form class="form" @submit.prevent="saveForm">
            <label class="field">
              <span>名称 *</span>
              <input v-model="form.name" class="input" maxlength="80" placeholder="例如：竞品动态整理" />
            </label>
            <label class="field">
              <span>类型 *</span>
              <select v-model="form.kind" class="input">
                <option value="task">任务（task）</option>
                <option value="plan">计划（plan）</option>
                <option value="pipeline">流水线（pipeline）</option>
              </select>
            </label>
            <label class="field">
              <span>描述</span>
              <input v-model="form.description" class="input" maxlength="300" placeholder="一句话说明用途（可选）" />
            </label>
            <label class="field">
              <span>目标</span>
              <textarea v-model="form.goal" rows="3" class="input" maxlength="4000"
                        placeholder="整体目标，可用 {{变量名}} 占位"></textarea>
            </label>
            <label class="field">
              <span>变量（逗号分隔，字母/下划线开头）</span>
              <input v-model="form.variablesText" class="input" placeholder="topic, style" />
            </label>

            <div class="steps-head">
              <span>步骤（{{ (form.steps.length || 0) + ' / ' + (limits.max_steps || 8) }}）</span>
              <button type="button" class="btn btn-sm" :disabled="form.steps.length >= (limits.max_steps || 8)"
                      @click="addStep">添加步骤</button>
            </div>
            <div v-for="(step, idx) in form.steps" :key="idx" class="step-box">
              <div class="row-actions between">
                <b class="step-title">{{ '第 ' + (idx + 1) + ' 步' }}</b>
                <button type="button" class="btn btn-sm" :disabled="form.steps.length <= 1"
                        @click="removeStep(idx)">移除</button>
              </div>
              <input v-model="step.title" class="input" maxlength="120" placeholder="步骤标题" />
              <textarea v-model="step.instruction" rows="2" class="input" maxlength="4000"
                        placeholder="步骤说明，可写要做什么与预期产出"></textarea>
            </div>

            <div class="row-actions wrap form-actions">
              <button type="submit" class="btn btn-primary" :disabled="busy">{{ busy ? '保存中…' : '保存模板' }}</button>
              <button type="button" class="btn" :disabled="busy" @click="startCreate">清空重填</button>
            </div>
          </form>
        </section>

        <section class="card preview-card" aria-label="变量渲染预览">
          <div class="card-head">
            <h2>变量渲染预览</h2>
            <select v-model="previewId" class="input select-sm" aria-label="选择要预览的模板"
                    @change="resetRenderValues">
              <option value="">选择已保存模板</option>
              <option v-for="item in items" :key="item.id" :value="item.id">{{ item.name }}</option>
            </select>
          </div>
          <template v-if="previewItem">
            <div v-if="previewVariables.length" class="var-grid">
              <label v-for="name in previewVariables" :key="name" class="field">
                <span class="mono">{{ name }}</span>
                <input v-model="renderValues[name]" class="input" :placeholder="'填写 ' + name" />
              </label>
            </div>
            <p v-else class="muted">该模板没有声明变量，可直接生成预览。</p>
            <button type="button" class="btn btn-primary btn-sm" :disabled="renderBusy"
                    @click="runRender">{{ renderBusy ? '渲染中…' : '生成预览' }}</button>

            <div v-if="rendered" class="rendered-box">
              <div class="meta">变量使用：{{ (rendered.variables_used || []).join(', ') || '无' }}</div>
              <h3>{{ rendered.name }}</h3>
              <p v-if="rendered.goal" class="rendered-goal">{{ rendered.goal }}</p>
              <ol class="rendered-steps">
                <li v-for="(s, i) in rendered.steps || []" :key="i">
                  <b>{{ s.title || ('步骤 ' + (i + 1)) }}</b>
                  <p>{{ s.instruction }}</p>
                </li>
              </ol>
            </div>
          </template>
          <p v-else class="muted">先在上方或列表里选择一个模板，再填变量值预览替换结果。</p>
        </section>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { track } from '../analytics.js'
import { api } from '../api.js'

// embedded：作为「自动化 → 模板库」页内视图时，隐藏自带标题
defineProps({ embedded: { type: Boolean, default: false } })

const items = ref([])
const limits = ref({})
const loading = ref(false)
const busy = ref(false)
const renderBusy = ref(false)
const error = ref('')
const notice = ref('')
const confirmDeleteId = ref('')
const importText = ref('')
const importOverwrite = ref(false)
const exportText = ref('')
const exportName = ref('template-library')
const previewId = ref('')
const renderValues = ref({})
const rendered = ref(null)

function blankStep() {
  return { title: '', instruction: '' }
}

function emptyForm() {
  return { id: '', name: '', kind: 'task', description: '', goal: '', variablesText: '', steps: [blankStep()] }
}

const form = ref(emptyForm())

const kindNames = { task: '任务', plan: '计划', pipeline: '流水线' }
function kindLabel(kind) { return kindNames[kind] || kind }

const previewItem = computed(() => items.value.find(x => x.id === previewId.value) || null)
const previewVariables = computed(() => (previewItem.value && previewItem.value.variables) || [])

function parseVariables(text) {
  return String(text || '').split(/[,，]/).map(s => s.trim()).filter(Boolean)
}

function checkOk(r, fallback) {
  if (!r || r.ok === false || r.ok === undefined) {
    throw new Error((r && r.message) || fallback || '操作失败')
  }
}

async function loadTemplates() {
  loading.value = true
  error.value = ''
  try {
    const r = await api.templateLibrary()
    checkOk(r, '模板库加载失败')
    items.value = Array.isArray(r.items) ? r.items : []
    if (r.limits && typeof r.limits === 'object') limits.value = r.limits
  } catch (e) {
    error.value = e && e.message ? e.message : '模板库加载失败'
  } finally {
    loading.value = false
  }
}

function startCreate() {
  form.value = emptyForm()
  confirmDeleteId.value = ''
  error.value = ''
}

function editTemplate(item) {
  form.value = {
    id: item.id,
    name: item.name || '',
    kind: item.kind || 'task',
    description: item.description || '',
    goal: item.goal || '',
    variablesText: (item.variables || []).join(', '),
    steps: (item.steps && item.steps.length ? item.steps : [blankStep()]).map(s => ({
      title: s.title || '', instruction: s.instruction || '',
    })),
  }
  error.value = ''
}

function addStep() {
  const max = limits.value.max_steps || 8
  if (form.value.steps.length < max) form.value.steps.push(blankStep())
}

function removeStep(idx) {
  if (form.value.steps.length > 1) form.value.steps.splice(idx, 1)
}

function validateForm() {
  if (!form.value.name.trim()) throw new Error('请填写模板名称')
  if (!['task', 'plan', 'pipeline'].includes(form.value.kind)) throw new Error('模板类型不正确')
  const vars = parseVariables(form.value.variablesText)
  const re = /^[A-Za-z_][A-Za-z0-9_]*$/
  for (const v of vars) {
    if (!re.test(v)) throw new Error('变量名不合法：' + v + '（请用字母、数字、下划线，且不以数字开头）')
  }
  if (new Set(vars).size !== vars.length) throw new Error('变量名不能重复')
  if (vars.length > (limits.value.max_variables || 20)) throw new Error('变量数量超过上限')
  return vars
}

async function saveForm() {
  if (busy.value) return
  error.value = ''
  notice.value = ''
  try {
    const variables = validateForm()
    const payload = {
      name: form.value.name.trim(),
      kind: form.value.kind,
      description: form.value.description.trim(),
      goal: form.value.goal,
      variables,
      steps: form.value.steps.map(s => ({ title: s.title, instruction: s.instruction })),
    }
    if (form.value.id) payload.id = form.value.id
    busy.value = true
    const r = await api.saveTemplateLibrary(payload)
    checkOk(r, '保存模板失败')
    if (Array.isArray(r.items)) items.value = r.items
    else await loadTemplates()
    if (r.item) editTemplate(r.item)
    notice.value = '模板已保存'
    track('task_action', { action: 'template_save', result: 'ok' })
    confirmDeleteId.value = ''
  } catch (e) {
    track('task_action', { action: 'template_save', result: 'failed' })
    error.value = e && e.message ? e.message : '保存模板失败'
  } finally {
    busy.value = false
  }
}

async function removeTemplate(item) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    const r = await api.deleteTemplateLibrary(item.id)
    checkOk(r, '删除模板失败')
    if (Array.isArray(r.items)) items.value = r.items
    else await loadTemplates()
    if (form.value.id === item.id) startCreate()
    if (previewId.value === item.id) {
      previewId.value = ''
      rendered.value = null
    }
    confirmDeleteId.value = ''
    notice.value = '已删除「' + item.name + '」'
    track('task_action', { action: 'template_delete', result: 'ok' })
  } catch (e) {
    track('task_action', { action: 'template_delete', result: 'failed' })
    error.value = e && e.message ? e.message : '删除模板失败'
  } finally {
    busy.value = false
  }
}

async function doImport() {
  if (busy.value || !importText.value.trim()) return
  busy.value = true
  error.value = ''
  notice.value = ''
  try {
    const r = await api.importTemplateLibrary({ data: importText.value, overwrite: importOverwrite.value })
    checkOk(r, '导入失败，请检查 JSON 格式与字段')
    importText.value = ''
    notice.value = '已导入 ' + (r.count || 0) + ' 个模板'
    await loadTemplates()
  } catch (e) {
    error.value = e && e.message ? e.message : '导入失败'
  } finally {
    busy.value = false
  }
}

async function doExport(id) {
  error.value = ''
  try {
    const r = await api.exportTemplateLibrary(id || '')
    checkOk(r, '导出失败')
    const data = r.items
    exportText.value = JSON.stringify(data, null, 2)
    exportName.value = id ? 'template-' + id : 'template-library'
    notice.value = '已生成导出 JSON，可复制或下载'
  } catch (e) {
    error.value = e && e.message ? e.message : '导出失败'
  }
}

function exportAll() { doExport('') }

async function copyText(text) {
  if (navigator.clipboard && navigator.clipboard.writeText) {
    try { await navigator.clipboard.writeText(text); return true } catch { /* 尝试兜底 */ }
  }
  const ta = document.createElement('textarea')
  ta.value = text
  ta.style.position = 'fixed'
  ta.style.opacity = '0'
  document.body.appendChild(ta)
  ta.select()
  let ok = false
  try { ok = document.execCommand('copy') } catch { ok = false }
  document.body.removeChild(ta)
  return ok
}

async function copyExport() {
  const ok = await copyText(exportText.value)
  if (ok) notice.value = '导出 JSON 已复制'
  else error.value = '浏览器拒绝复制，请手动全选文本复制'
}

function downloadExport() {
  const blob = new Blob([exportText.value], { type: 'application/json;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = exportName.value + '.json'
  document.body.appendChild(a)
  a.click()
  document.body.removeChild(a)
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

function resetRenderValues() {
  const vars = previewVariables.value || []
  renderValues.value = Object.fromEntries(vars.map(v => [v, '']))
  rendered.value = null
}

function choosePreview(item) {
  previewId.value = item.id
  resetRenderValues()
}

async function runRender() {
  if (!previewItem.value || renderBusy.value) return
  renderBusy.value = true
  error.value = ''
  try {
    const r = await api.renderTemplateLibrary(previewItem.value.id, { ...renderValues.value })
    checkOk(r, '渲染预览失败')
    rendered.value = r.item || r.rendered || null
    if (!rendered.value) throw new Error('服务端未返回渲染结果')
  } catch (e) {
    rendered.value = null
    error.value = e && e.message ? e.message : '渲染预览失败'
  } finally {
    renderBusy.value = false
  }
}

onMounted(loadTemplates)
</script>

<style scoped>
.tpl-page { display: flex; flex-direction: column; gap: 14px; color: var(--fg); }
.tpl-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; flex-wrap: wrap; }
.tpl-head.embedded { justify-content: flex-end; }
.tpl-head h1 { margin: 0; font-size: 20px; font-weight: 650; }
.tpl-head p { margin: 6px 0 0; font-size: 12px; color: var(--fg-muted); }
.tpl-head-actions, .row-actions { display: flex; align-items: center; gap: 6px; }
.wrap { flex-wrap: wrap; }
.between { justify-content: space-between; }
.tpl-layout { display: grid; grid-template-columns: minmax(0, 1.15fr) minmax(320px, 1fr); gap: 14px; align-items: start; }
.side-col { display: flex; flex-direction: column; gap: 14px; min-width: 0; }
.card { background: var(--bg-card); border: 1px solid var(--border-faint); border-radius: var(--r); padding: 14px; min-width: 0; }
.card-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; margin-bottom: 10px; }
.card h2 { margin: 0; font-size: 14px; font-weight: 600; }
.card h3 { margin: 0; font-size: 13px; font-weight: 600; }
.muted { color: var(--fg-muted); font-size: 12px; margin: 0; line-height: 1.5; overflow-wrap: anywhere; }
.meta { color: var(--fg-faint); font-size: 11px; margin-top: 6px; }
.mono { font-family: var(--mono); }
.empty { color: var(--fg-muted); font-size: 12px; padding: 18px 0; text-align: center; }

.btn { display: inline-flex; align-items: center; justify-content: center; min-height: 30px; padding: 0 11px;
  border: 1px solid var(--border-faint); border-radius: var(--r); background: var(--bg-card); color: var(--fg);
  font: inherit; font-size: 12px; cursor: pointer; }
.btn:hover:not(:disabled) { background: var(--bg-hover); }
.btn:disabled { opacity: .5; cursor: default; }
.btn-sm { min-height: 25px; padding: 0 8px; font-size: 11.5px; }
.btn-primary { border-color: var(--accent-line); background: var(--accent-soft); color: var(--accent); font-weight: 600; }
.danger { color: var(--bad); }
.danger-solid { background: var(--bad); border-color: var(--bad); color: #fff; }

.msg { margin: 0; padding: 9px 12px; border-radius: var(--r); border: 1px solid var(--border-faint); font-size: 12px; }
.msg-error { border-color: var(--bad); color: var(--bad); }
.msg-ok { border-color: var(--accent-line); color: var(--accent); }

.tpl-list { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 8px; }
.tpl-item { border: 1px solid var(--border-faint); border-radius: var(--r); padding: 10px 11px; display: flex; flex-direction: column; gap: 8px; }
.tpl-item.active { border-color: var(--accent-line); }
.tpl-item-title { display: flex; align-items: center; gap: 8px; margin-bottom: 4px; }
.tpl-item-title b { font-size: 13px; }
.tag { padding: 1px 6px; border-radius: 99px; border: 1px solid var(--border-faint); font-size: 10.5px; color: var(--fg-muted); }
.goal-line { display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }

.io-box { margin-top: 14px; padding-top: 12px; border-top: 1px solid var(--border-faint); display: flex; flex-direction: column; gap: 8px; }
.check { display: inline-flex; align-items: center; gap: 6px; font-size: 12px; color: var(--fg-muted); }

.form { display: flex; flex-direction: column; gap: 10px; }
.field { display: flex; flex-direction: column; gap: 5px; font-size: 12px; color: var(--fg-muted); }
.input { width: 100%; box-sizing: border-box; padding: 7px 9px; border: 1px solid var(--border-faint); border-radius: var(--r);
  background: var(--bg); color: var(--fg); font: inherit; font-size: 12px; outline: none; }
.input:focus { border-color: var(--accent-line); }
textarea.input { resize: vertical; line-height: 1.5; }
.select-sm { width: auto; max-width: 210px; }
.steps-head { display: flex; align-items: center; justify-content: space-between; font-size: 12px; color: var(--fg-muted); margin-top: 2px; }
.step-box { display: flex; flex-direction: column; gap: 6px; border: 1px solid var(--border-faint); border-radius: var(--r); padding: 9px; }
.step-title { font-size: 12px; font-weight: 600; }
.form-actions { margin-top: 4px; }

.var-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(130px, 1fr)); gap: 8px; margin-bottom: 10px; }
.preview-card .btn { margin-top: 8px; }
.rendered-box { margin-top: 12px; padding: 10px; border: 1px solid var(--border-faint); border-radius: var(--r); background: var(--bg); }
.rendered-box h3 { margin: 6px 0; }
.rendered-goal { margin: 0 0 8px; font-size: 12px; color: var(--fg-muted); white-space: pre-wrap; overflow-wrap: anywhere; }
.rendered-steps { margin: 0; padding-left: 20px; display: flex; flex-direction: column; gap: 6px; font-size: 12px; }
.rendered-steps p { margin: 3px 0 0; color: var(--fg-muted); white-space: pre-wrap; overflow-wrap: anywhere; }

@media (max-width: 980px) {
  .tpl-layout { grid-template-columns: minmax(0, 1fr); }
}
</style>
