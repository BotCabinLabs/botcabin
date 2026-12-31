import { track, errorCode, inferErrorMeta } from './analytics.js'

// beta.4 E4: 任务操作本地埋点（只记录动作名/结果/错误码/阶段，不含任务正文/路径）
function trackedAction(action, fn, actionFor = null) {
  return async (...args) => {
    const act = actionFor ? actionFor(...args) : action
    try {
      const r = await fn(...args)
      const ok = !(r && r.ok === false)
      const codeRaw = (!ok && r && (r.code || r.error_code)) ? (r.code || r.error_code) : ''
      track('task_action', {
        action: act,
        result: ok ? 'ok' : 'failed',
        error_code: codeRaw ? errorCode(codeRaw) : undefined,
        stage: 'send',
      })
      return r
    } catch (e) {
      const meta = inferErrorMeta(e)
      track('task_action', {
        action: act,
        result: 'failed',
        error_code: meta.error_code !== 'UNKNOWN' ? meta.error_code : undefined,
        stage: 'send',
      })
      throw e
    }
  }
}

// 统一 API 层:管理台全部数据来源(数据契约见 CONSOLE-UI-PRODUCT-PLAN §五)
// beta.4 M4 review: 所有请求带超时，避免挂起请求让页面 in-flight 守卫永久卡死。
async function request(path, opts = {}, timeoutMs = 30000) {
  const ctl = new AbortController()
  const timer = setTimeout(() => ctl.abort(), timeoutMs)
  try {
    const r = await fetch(path, { ...opts, signal: ctl.signal })
    if (!r.ok) throw new Error(`HTTP ${r.status}: ${path}`)
    return await r.json()
  } catch (e) {
    if (e && (e.name === 'AbortError' || e.code === 20)) {
      throw new Error('请求超时，请稍后重试')
    }
    throw e
  } finally {
    clearTimeout(timer)
  }
}

async function get(path, opts = {}, timeoutMs = 30000) {
  return request(path, opts, timeoutMs)
}

async function post(path, body) {
  return request(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'xiaozhi-local' },
    body: JSON.stringify(body || {})
  })
}

export const api = {
  // 状态与首页
  status: () => get('/api/status'),
  selfcheck: () => get('/api/selfcheck'),
  repair: (item) => post('/api/repair', { item }),
  // 任务
  tasks: (params = {}, opts = {}) => {
    const q = new URLSearchParams(params).toString()
    return get('/api/tasks' + (q ? '?' + q : ''), opts)
  },
  taskStatus: (task_id) => post('/api/tasks/status', { task_id }),
  statsBrief: (days = 1) => get('/api/stats/brief?days=' + days),
  localInsights: (days = 7) => get('/api/local_insights?days=' + days),
  modelFirstStatus: () => get('/api/model_first/status'),
  modelRegistry: () => get('/api/model_registry', {}, 60000),
  // beta.4 E5: 常用任务模板（本地）
  templates: () => get('/api/templates'),
  saveTemplate: trackedAction('template_save', (payload) => post('/api/templates/save', payload || {})),
  deleteTemplate: trackedAction('template_delete', (id) => post('/api/templates/delete', { id })),
  // NF-07 统一模板库（任务/计划/流水线模板）
  templateLibrary: () => get('/api/template-library'),
  saveTemplateLibrary: (payload) => post('/api/template-library/save', payload || {}),
  deleteTemplateLibrary: (id) => post('/api/template-library/delete', { id }),
  exportTemplateLibrary: (id) => get('/api/template-library/export?id=' + encodeURIComponent(id || '')),
  importTemplateLibrary: (payload) => post('/api/template-library/import', payload || {}),
  renderTemplateLibrary: (id, values) => post('/api/template-library/render', { id, values: values || {} }),
  taskDiagnostic: (task_id) => get('/api/tasks/diagnostic?task_id=' + encodeURIComponent(task_id || '')),
  taskArtifact: (task_id, turn) => get('/api/tasks/artifact?task_id=' + encodeURIComponent(task_id || '')
    + (turn !== undefined && turn !== null && turn !== '' ? '&turn=' + encodeURIComponent(turn) : '')),
  taskReport: (task_id, format) => get('/api/tasks/report?task_id=' + encodeURIComponent(task_id || '')
    + (format ? '&format=' + encodeURIComponent(format) : '')),
  followUp: trackedAction('answer', (task_id, text) => post('/api/follow_up', { task_id, text })),
  handoffTask: trackedAction('handoff', (task_id, agent, text, confirm_context) =>
    post('/api/tasks/handoff', { task_id, agent, text, confirm_context: !!confirm_context })),
  compareTask: trackedAction('compare', (task_id, agent, text, include_context = true, confirm_context = true) =>
    post('/api/tasks/compare', { task_id, agent, text,
                                 include_context: !!include_context,
                                 confirm_context: !!confirm_context })),
  chooseCompare: trackedAction('adopt', (task_id, agent, turn) =>
    post('/api/tasks/compare/choose', { task_id, agent, turn })),
  reviewTask: trackedAction('review', (task_id, agent, confirm_context = true) =>
    post('/api/tasks/review', { task_id, agent,
                                confirm_context: !!confirm_context })),
  closeTask: trackedAction('archive', (task_id) => post('/api/tasks/close', { task_id })),
  forkTask: trackedAction('fork', (task_id, turn) => post('/api/tasks/fork', { task_id, turn })),
  setTaskBudget: trackedAction('budget', (task_id, max_turns, max_credits) =>
    post('/api/tasks/budget', { task_id, max_turns, max_credits })),
  setTaskSchedule: trackedAction('schedule', (task_id, payload) =>
    post('/api/tasks/schedule', { task_id, ...(payload || {}) })),
  redeliver: trackedAction('retry', (task_id, agent, extra) =>
    post('/api/tasks/redeliver', { task_id, agent, ...(extra || {}) })),
  taskUncertain: trackedAction('retry', (task_id, action) =>
    post('/api/tasks/uncertain', { task_id, action }), (task_id, action) => action),
  confirmTask: trackedAction('confirm', (id, ok) => post('/api/tasks/confirm', { id, ok }),
    (id, ok) => (ok ? 'confirm' : 'reject')),
  dispatch: (text, agent, effort, model, attachments, skill, mode, tiers) =>
    post('/api/tasks/dispatch', { text, agent, effort, model,
                                  attachments: attachments || [],
                                  skill: skill || undefined,
                                  mode: mode || undefined,
                                  ...(tiers || {}) }),
  upload: async (file) => {
    const name = encodeURIComponent(file.name || 'attachment.bin')
    const r = await fetch('/api/uploads?name=' + name, {
      method: 'POST',
      headers: { 'Content-Type': 'application/octet-stream',
                 'X-Requested-With': 'xiaozhi-local' },
      body: file
    })
    if (!r.ok) throw new Error(`HTTP ${r.status}: upload`)
    return r.json()
  },
  capabilities: () => get('/api/capabilities'),
  // 首次配置: 扫描本机已安装的执行体(注册表+常见目录, 只读)
  discovery: () => get('/api/discovery'),
  // 首次启动引导(beta.2): 状态/环境与执行体扫描 + 状态推进
  onboardingSummary: () => get('/api/onboarding/summary'),
  onboardingUpdate: (payload) => post('/api/onboarding/update', payload || {}),
  // 站内反馈: 脱敏诊断摘要(不含任务内容/路径/令牌)
  feedbackDiagnostics: () => get('/api/feedback/diagnostics'),
  // 本地失败账本(beta.3 B3-02): 只读摘要 / 清空本地记录
  failureLedger: () => get('/api/failure-ledger'),
  failureLedgerClear: () => post('/api/failure-ledger/clear', {}),
  failureLedgerPrefs: (anonymous_upload) =>
    post('/api/failure-ledger/prefs', { anonymous_upload: !!anonymous_upload }),
  failureLedgerFlush: () => post('/api/failure-ledger/flush', {}),
  // 首次启动匿名统计明确同意（只读状态 / 保存 accept|decline）
  privacyConsent: () => get('/api/privacy/consent'),
  privacyConsentSet: (choice) => post('/api/privacy/consent', { choice }),
  // beta.5 B5-P1/P2/P7: 本地隐私防火墙（默认关闭，仅本机加密仓库）
  privacyStatus: () => get('/api/privacy/status'),
  privacyAudit: (limit = 50) => get('/api/privacy/audit?limit=' + limit),
  privacyPrefsSet: (payload) => post('/api/privacy/prefs', payload || {}),
  privacyPreview: (payload) => post('/api/privacy/preview', payload || {}),
  privacyVaultTerms: (payload) => post('/api/privacy/vault/terms', payload || {}),
  // 更新后「本版更新了什么」轻提示
  whatsNew: () => get('/api/whats-new'),
  whatsNewSeen: () => post('/api/whats-new/seen', {}),
  // 斜杠命令(2026-12-13): 本地命令表 / 执行一条本地命令(不进任务队列)
  consoleCommands: () => get('/api/console/commands'),
  consoleCommand: (line) => post('/api/console/command', { line }),
  // 产品档位(2026-12-13): 读当前档位 / 切上下文档位 / 切思考强度 / 开 Max
  agentTiers: (agent, payload) => post(`/api/agent-tiers/${agent}`, payload),
  // 控制面 (2026-11-30)
  stopTask: trackedAction('stop', (task_id) => post('/api/tasks/control', { op: 'stop', task_id })),
  stopAllTasks: trackedAction('stop', (payload) => post('/api/tasks/control', { op: 'stop_all', ...(payload || {}) })),
  pauseTask: trackedAction('pause', (task_id) => post('/api/tasks/control', { op: 'pause', task_id })),
  resumeTask: trackedAction('resume', (task_id) => post('/api/tasks/control', { op: 'resume', task_id })),
  // 执行体
  agentsOverview: () => get('/api/agents-overview'),
  agentRoster: () => get('/api/agent-roster'),
  // 需要用户处理(2026-12-14): 任务分叉/确认/权限失败 + 执行体异常
  attention: () => get('/api/attention'),
  // 决策账本(2026-12-14): 待选择/待确认的处置记录 + 学到的选择偏好
  decisions: (limit = 50, days = 7) =>
    get('/api/decisions?limit=' + limit + '&days=' + days),
  decisionForget: (key) => post('/api/decisions/forget', { key }),
  agentEnabled: (agent, enabled) => post('/api/agents/enabled', { agent, enabled }),
  agentSetDefault: (agent) => post('/api/agents/default', { agent }),
  agentStart: (agent) => post(`/api/agents/${agent}/start`),
  agentStop: (agent) => post(`/api/agents/${agent}/stop`),
  checkin: (agent) => post(`/api/checkin/${agent}`, {}),
  checkinManual: (agent) => post('/api/checkin/manual', { agent }),
  recurring: () => get('/api/recurring'),
  recurringToggle: (id, enabled) => post('/api/recurring/toggle', { id, enabled }),
  recurringSave: (payload) => post('/api/recurring/save', payload || {}),
  recurringDelete: (id) => post('/api/recurring/delete', { id }),
  checkinPrefs: () => get('/api/checkin-prefs'),
  checkinPrefsSet: (items) => post('/api/checkin-prefs', { items }),
  checkinPolicySet: (policy) => post('/api/checkin-prefs', { policy }),
  agentHealth: () => get('/api/agent_health'),
  watchdog: () => get('/api/watchdog'),
  models: () => get('/api/models'),
  // 软件更新(2026-12-14 Phase 2): 检查/下载(幂等)/进度轮询/安装并重启
  updateCheck: () => get('/api/update/check'),
  updateDownload: (info) => post('/api/update/download', info || {}),
  updateStatus: () => get('/api/update/status'),
  updateInstall: () => post('/api/update/install', {}),
  // 会话与用量
  usage: (days = 7) => get(`/api/usage?days=${days}`),
  insights: (days = 7) => get(`/api/insights?days=${days}`),
  sessions: (params = {}) => {
    const q = new URLSearchParams(params).toString()
    return get('/api/sessions' + (q ? '?' + q : ''))
  },
  // 插件
  plugins: () => get('/api/plugins'),
  pluginImport: (manifest) => post('/api/plugins/import', { manifest }),
  pluginToggle: (name, enabled) => post('/api/plugins/toggle', { name, enabled }),
  pluginScan: (extraExes) => post('/api/plugins/scan', extraExes ? { extra_exes: extraExes } : {}),
  pluginImportBatch: (manifests) => post('/api/plugins/import_batch', { manifests }),
  // 本机 Agent 支持表自动扫描(2026-12-17): 只读发现 + 可选刷新云端支持表
  agentCatalog: () => get('/api/agent-catalog'),
  agentCatalogRefresh: () => post('/api/agent-catalog/refresh', {}),
  // onboard
  onboardReport: () => get('/api/onboard/report'),
  onboardRun: (full = false) => post('/api/onboard/run', { full }),
  // 设置/接入(2026-12-04 设置页真实化)
  status: () => get('/api/status'),
  pair: (code) => post('/api/pair', { code }),
  startDaemon: () => post('/api/start', {}),
  autostart: (enabled) => post('/api/autostart', { enabled }),
  // 桌面壳偏好：关窗驻留托盘（纯本地文件）
  shellPrefs: () => get('/api/shell-prefs'),
  shellPrefsSet: (payload) => post('/api/shell-prefs', payload || {}),
  // 手动接入点(ws/wss, 或纯 token): 服务端会做一次真实握手测试
  saveEndpoint: (endpoint) => post('/api/save', { endpoint }),
  // 远程接入(2026-12-14): 监听状态 / 令牌轮换(明文只回一次) / 撤销
  remoteStatus: () => get('/api/remote/status'),
  remoteRotate: (name, scopes) => post('/api/remote/rotate', { name, scopes }),
  remoteRevoke: (name) => post('/api/remote/revoke', { name }),
  // P0-2 / P0-4 / P1-A / P1-B: 动态调度、推荐规划、Git Worktree 对比与有界异构编排流水线
  schedulerRank: (params = {}) => {
    const q = new URLSearchParams(params).toString()
    return get('/api/scheduler/rank' + (q ? '?' + q : ''))
  },
  schedulerPlan: (payload = {}) => post('/api/scheduler/plan', payload),
  schedulerPrefs: () => get('/api/scheduler/prefs'),
  schedulerSetPrefs: (prefs) => post('/api/scheduler/prefs', prefs || {}),
  worktrees: () => get('/api/worktrees'),
  worktreeInspect: (taskId) => get('/api/worktrees/inspect?task_id=' + encodeURIComponent(taskId)),
  worktreeCompare: (taskA, taskB, blind = false) => post('/api/worktrees/compare', { task_a: taskA, task_b: taskB, blind: !!blind }),
  worktreeArenaVote: (taskA, taskB, winner) => post('/api/worktrees/arena-vote', { task_a: taskA, task_b: taskB, winner }),
  worktreeApply: (taskId, dryRun = false) => post('/api/worktrees/apply', { task_id: taskId, dry_run: !!dryRun }),
  worktreeRemove: (taskId, deleteBranch = true) => post('/api/worktrees/remove', { task_id: taskId, delete_branch: !!deleteBranch }),
  pipelines: (limit = 20) => get('/api/pipelines?limit=' + limit),
  pipelineStatus: (runId) => get('/api/pipelines/status?run_id=' + encodeURIComponent(runId)),
  pipelineRun: (payload) => post('/api/pipelines/run', payload || {}),
  pipelineSave: (payload) => post('/api/pipelines/save', payload || {}),
  pipelineDelete: (id) => post('/api/pipelines/delete', { id }),
  // beta.5 核心 1: 可接管任务计划（草稿/确认/审批/停止/验收/重跑/模板）
  plans: () => get('/api/plans'),
  planGet: (planId) => get('/api/plan?plan_id=' + encodeURIComponent(planId || '')),
  planDraft: (payload) => post('/api/plans/draft', payload || {}),
  planConfirm: (payload) => post('/api/plans/confirm', payload || {}),
  planApprove: (payload) => post('/api/plans/approve', payload || {}),
  planStop: (planId) => post('/api/plans/stop', { plan_id: planId }),
  planAccept: (planId) => post('/api/plans/accept', { plan_id: planId }),
  planRetry: (planId, stepId, agent) => post('/api/plans/retry', {
    plan_id: planId, step_id: stepId, ...(agent ? { agent } : {})
  }),
  planReassign: (planId, stepId, agent, note = '') => post('/api/plans/reassign', { plan_id: planId, step_id: stepId, agent, note }),
  planSaveTemplate: (payload) => post('/api/plans/templates/save', payload || {}),
  planDeleteTemplate: (id) => post('/api/plans/templates/delete', { id }),
  // 诊断
  netdiag: () => get('/api/netdiag'),
  installVerify: () => get('/api/install_verify'),
  logsTail: (n = 200) => get(`/api/logs/tail?n=${n}`),
  // beta.5 Pack C: 项目记忆库与异常告警聚合
  memoryList: (projectKey = '') => {
    const pk = String(projectKey || '').trim()
    return get('/api/project-memory' + (pk ? '?project_key=' + encodeURIComponent(pk) : ''))
  },
  memorySave: (payload) => post('/api/project-memory/save', payload || {}),
  memoryDelete: (id, clearProject = false, projectKey = '') => post('/api/project-memory/delete',
    clearProject ? { clear_project: true, project_key: projectKey } : { id }),
  memoryContext: (projectKey, budget = 1200) => post('/api/project-memory/context', {
    project_key: projectKey, budget_chars: budget
  }),
  insightsAlerts: (days = 7) => get('/api/insights/alerts?days=' + encodeURIComponent(days)),
  a2aPrefs: () => get('/api/a2a-prefs'),
  a2aPrefsSet: (payload) => post('/api/a2a-prefs', payload || {}),
  a2aRemotes: () => get('/api/a2a-remotes'),
  a2aRemoteAdd: (payload) => post('/api/a2a-remotes/add', payload || {}),
  a2aRemoteRemove: (id) => post('/api/a2a-remotes/remove', { id }),
  a2aRemoteToggle: (id, enabled) => post('/api/a2a-remotes/toggle', { id, enabled }),
  a2aRemoteSend: (id, text) => post('/api/a2a-remotes/send', { id, text }),
}

// NF-04 本地项目工作区（路径仅本机保存，不上传外部）
Object.assign(api, {
  workspaces: () => get('/api/workspaces'),
  workspaceSave: (payload) => post('/api/workspaces/save', payload || {}),
  workspaceDelete: (id) => post('/api/workspaces/delete', { id }),
  workspaceLink: (taskId, workspaceId) => post('/api/workspaces/link', { task_id: taskId, workspace_id: workspaceId }),
  workspaceContext: (id) => post('/api/workspaces/context', { id })
})
