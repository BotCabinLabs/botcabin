// beta.4 E4: 本地语义事件（白名单，仅写本机 /api/client_events；不上传远程、不阻塞）。
// 镜像 scripts/event_schema.py 的字段白名单；任何非法/未知字段直接丢弃，不抛错。
const FIELDS = {
  console_page_view: ['source', 'kind'],
  dispatch_focus: ['source', 'first_run'],
  model_picker_open: ['agent', 'model_count_bucket', 'source_group_count_bucket'],
  model_source_expand: ['source_group'],
  model_select: ['agent', 'model_family', 'is_custom_model', 'source_group', 'free', 'thinking_supported'],
  thinking_level_change: ['agent', 'model_family', 'level', 'result'],
  dispatch_submit: ['route_mode', 'agent', 'model_family', 'attachments', 'result'],
  route_decision: ['agent', 'model_family', 'source_group', 'reason_code', 'candidate_count_bucket', 'fallback'],
  task_action: ['action', 'result', 'error_code', 'stage'],
  ui_error: ['error_code', 'category', 'ui_state', 'action', 'screen', 'retryable'],
  error_action_click: ['error_code', 'action', 'result'],
  feedback_submit: ['category', 'has_diagnostic'],
  update_check: ['phase', 'result']
}
const FORBIDDEN = new Set(['prompt', 'text', 'reply', 'message', 'path', 'task_id',
  'url', 'token', 'cookie', 'authorization', 'model', 'model_id', 'provider', 'email'])
const ENUMS = {
  source: ['console', 'web', 'voice', 'mcp', 'recurring'],
  kind: ['home', 'tasks', 'needs', 'focus', 'automations', 'templates', 'memory',
    'decisions', 'agents', 'usage', 'settings', 'diag', 'help', 'plugins', 'welcome', 'other'],
  source_group: ['product_catalog', 'opencode_config', 'opencode_cli',
    'opencode_cache', 'opencode_builtin', 'dsh_config', 'magpie_cache',
    'dsh_builtin', 'mixed', 'other'],
  route_mode: ['agent', 'model', 'auto'],
  result: ['created', 'queued', 'rejected', 'confirm', 'ok', 'failed', 'cancelled'],
  action: ['retry', 'handoff', 'login', 'wait_retry', 'copy_diag', 'stop',
    'pause', 'resume', 'archive', 'adopt', 'review', 'compare', 'answer',
    'confirm', 'reject', 'accept', 'recollect', 'check_app', 'check_quota',
    'none', 'fork', 'budget', 'schedule',
    'template_apply', 'template_save', 'template_delete',
    'example_fill', 'view_failures', 'view_needs',
    'automation_toggle', 'plan_create', 'plan_reassign',
    'memory_save', 'memory_delete', 'workspace_save', 'workspace_delete', 'a2a_toggle',
    'onboarding_start', 'onboarding_complete', 'onboarding_skip'],
  phase: ['check', 'download', 'install', 'done', 'failed'],
  level: ['low', 'medium', 'high', 'xhigh', 'max', 'auto', 'off'],
  category: ['network', 'http', 'auth', 'validation', 'server', 'unknown',
    'bug', 'feature', 'ux', 'other'],
  ui_state: ['inline', 'dialog', 'toast'],
  screen: ['home', 'tasks', 'needs', 'focus', 'automations', 'templates', 'memory',
    'decisions', 'agents', 'usage', 'settings', 'diag', 'help', 'plugins', 'welcome', 'other']
}
const CODE_RE = /^[A-Z][A-Z0-9_]{1,48}$/
const BOOL_FIELDS = new Set(['first_run', 'is_custom_model', 'free',
  'thinking_supported', 'retryable', 'has_diagnostic', 'fallback'])
const INT_FIELDS = new Set(['model_count_bucket', 'source_group_count_bucket',
  'attachments', 'candidate_count_bucket'])
const CUSTOM_SOURCE_GROUPS = new Set(['opencode_config', 'dsh_config'])
const FAMILY_RULES = [
  ['deepseek', 'deepseek'],
  ['glm', 'glm'],
  ['qwen', 'qwen'], ['千问', 'qwen'], ['通义', 'qwen'],
  ['kimi', 'kimi'],
  ['minimax', 'minimax'], ['space-bunny', 'minimax'],
  ['doubao', 'doubao'], ['豆包', 'doubao'], ['seed', 'doubao'],
  ['hy4', 'tencent'], ['hunyuan', 'tencent'], ['混元', 'tencent'],
  ['step', 'stepfun'],
  ['ling', 'ant'],
  ['mimo', 'xiaomi'],
  ['claude', 'anthropic'],
  ['gpt', 'openai'], ['o1', 'openai'], ['o3', 'openai'], ['o4', 'openai'],
  ['gemini', 'google'],
  ['llama', 'meta'],
  ['grok', 'xai'],
]
const KNOWN_FAMILIES = new Set([
  'auto', 'custom', 'other', 'deepseek', 'glm', 'qwen', 'kimi', 'minimax',
  'doubao', 'tencent', 'stepfun', 'ant', 'xiaomi', 'anthropic', 'openai',
  'google', 'meta', 'xai', 'unknown',
])

function cleanProps(event, props) {
  const allowed = FIELDS[event]
  if (!allowed) return null
  const out = {}
  for (const [k, v] of Object.entries(props || {})) {
    if (FORBIDDEN.has(k) || !allowed.includes(k)) continue
    if (typeof v === 'boolean') {
      if (BOOL_FIELDS.has(k)) out[k] = v
      continue
    }
    if (typeof v === 'number' && Number.isFinite(v)) {
      if (INT_FIELDS.has(k)) out[k] = Math.max(0, Math.min(1000000, Math.trunc(v)))
      continue
    }
    if (v === null || v === undefined) continue
    const s = String(v).trim().slice(0, 60)
    if (!s || s.includes('\n') || s.includes('\r')) continue
    const en = ENUMS[k]
    if (en && !en.includes(s)) continue
    if (k === 'error_code' && !CODE_RE.test(s)) continue
    out[k] = s
  }
  return out
}

let queue = []
let timer = null
let sending = false

async function flush() {
  timer = null
  if (sending || !queue.length) return
  if (typeof window === 'undefined' || typeof fetch !== 'function') { queue = []; return }
  sending = true
  const batch = queue.splice(0, 20)
  try {
    await fetch('/api/client_events', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json',
                 'X-Requested-With': 'xiaozhi-local' },
      body: JSON.stringify({ events: batch }),
      keepalive: true
    })
  } catch { /* 本地事件失败不影响主流程，不重试轰炸 */ }
  finally {
    sending = false
    if (queue.length && !timer) timer = setTimeout(flush, 1800)
  }
}

export function track(event, props = {}) {
  try {
    const clean = cleanProps(event, props)
    if (!clean) return false
    queue.push({ event, props: clean })
    if (queue.length > 100) queue = queue.slice(-100)
    if (!timer) timer = setTimeout(flush, 900)
    if (queue.length >= 20) flush()
    return true
  } catch { return false }
}

export function errorCode(value) {
  const raw = String(value || '').toUpperCase().replace(/[^A-Z0-9_]/g, '').slice(0, 48)
  return /^[A-Z][A-Z0-9_]{1,48}$/.test(raw) ? raw : 'UNKNOWN'
}

// 隐私安全：只归类到固定已知模型家族，绝不返回原始自定义模型 ID 或私有 provider 名。
export function modelFamily(value, sourceGroup = '') {
  const s = String(value || '').trim().toLowerCase()
  const sg = String(sourceGroup || '').trim().toLowerCase()
  if (!s || s === 'auto') return 'auto'
  for (const [token, fam] of FAMILY_RULES) {
    if (s.includes(token)) return fam
  }
  if (CUSTOM_SOURCE_GROUPS.has(sg)) return 'custom'
  if (KNOWN_FAMILIES.has(s)) return s
  return 'other'
}

export function isCustomModel(modelObj, sourceGroup = '') {
  const sg = String((modelObj && modelObj.source_group) || sourceGroup || '').trim().toLowerCase()
  return Boolean((modelObj && modelObj.custom) || CUSTOM_SOURCE_GROUPS.has(sg))
}

export function inferErrorMeta(rawError, codeHint = '') {
  const explicitCode = String(codeHint || (rawError && typeof rawError === 'object' && (rawError.code || rawError.error_code)) || '').trim()
  const raw = String(
    rawError && typeof rawError === 'object'
      ? (rawError.message || rawError.details || '')
      : (rawError || '')
  ).trim()
  if (explicitCode && CODE_RE.test(explicitCode.toUpperCase())) {
    const ec = explicitCode.toUpperCase()
    let cat = 'server'
    if (/NETWORK|TIMEOUT|RATE_LIMIT|CONN/.test(ec)) cat = 'network'
    else if (/AUTH|LOGIN|TOKEN|FORBIDDEN|UNAUTH|401|403/.test(ec)) cat = 'auth'
    else if (/INPUT|VALID|TOO_LONG|INVALID|BAD_PARAM/.test(ec)) cat = 'validation'
    else if (/HTTP_4/.test(ec)) cat = 'http'
    return { error_code: ec, category: cat }
  }
  if (!raw) return { error_code: 'UNKNOWN', category: 'unknown' }
  if (/AbortError|请求超时|timed?\s*out|timeout/i.test(raw)) {
    return { error_code: 'TIMEOUT', category: 'network' }
  }
  if (/Failed to fetch|NetworkError|Load failed|fetch failed|offline|无法连接|没有响应/i.test(raw)) {
    return { error_code: 'NETWORK_ERROR', category: 'network' }
  }
  const status = raw.match(/HTTP\s+(\d{3})/i)
  if (status) {
    const code = Number(status[1])
    if (code === 401 || code === 403) return { error_code: `HTTP_${code}`, category: 'auth' }
    if (code === 404) return { error_code: 'HTTP_404', category: 'http' }
    if (code >= 500) return { error_code: 'HTTP_5XX', category: 'server' }
    return { error_code: 'HTTP_4XX', category: 'http' }
  }
  if (/RATE_LIMIT|429|限流|频繁/i.test(raw)) return { error_code: 'RATE_LIMITED', category: 'network' }
  if (/未登录|登录已过期|login|unauthorized|forbidden|token|配对|鉴权/i.test(raw)) {
    return { error_code: 'AUTH_REQUIRED', category: 'auth' }
  }
  if (/不能为空|过长|超出|上限|不存在|无效|格式|只接受|最多/i.test(raw)) {
    return { error_code: 'VALIDATION_ERROR', category: 'validation' }
  }
  if (/服务端|内部错误|500|502|503|504|处理失败/i.test(raw)) {
    return { error_code: 'SERVER_ERROR', category: 'server' }
  }
  return { error_code: 'UNKNOWN', category: 'unknown' }
}

export function pageKind(path) {
  const p = String(path || '/')
  const q = p.includes('?') ? p.slice(p.indexOf('?')) : ''
  if (p === '/home' || p === '/') return 'home'
  if (p.startsWith('/tasks/') && p.length > '/tasks/'.length) return 'focus'
  // 合并后的页内视图按 query 区分：任务中心→需要你、自动化→模板库、记忆→决策记忆、设置→诊断
  if (p.startsWith('/tasks')) return q.includes('tab=action') ? 'needs' : 'tasks'
  if (p.startsWith('/needs')) return 'needs'
  if (p.startsWith('/automations')) return q.includes('view=templates') ? 'templates' : 'automations'
  if (p.startsWith('/templates')) return 'templates'
  if (p.startsWith('/memory')) return q.includes('view=decisions') ? 'decisions' : 'memory'
  if (p.startsWith('/decisions')) return 'decisions'
  if (p.startsWith('/agents')) return 'agents'
  if (p.startsWith('/usage')) return 'usage'
  if (p.startsWith('/settings')) return q.includes('view=diag') ? 'diag' : 'settings'
  if (p.startsWith('/diag')) return 'diag'
  if (p.startsWith('/help')) return 'help'
  if (p.startsWith('/plugins')) return 'plugins'
  if (p.startsWith('/welcome')) return 'welcome'
  return 'other'
}

export function trackPage(path) {
  return track('console_page_view', { source: 'console', kind: pageKind(path) })
}

export function flushNow() {
  if (timer) { clearTimeout(timer); timer = null }
  return flush()
}
