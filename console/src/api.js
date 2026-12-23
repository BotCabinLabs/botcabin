// 统一 API 层:管理台全部数据来源(数据契约见 CONSOLE-UI-PRODUCT-PLAN §五)
async function get(path) {
  const r = await fetch(path)
  if (!r.ok) throw new Error(`HTTP ${r.status}: ${path}`)
  return r.json()
}

async function post(path, body) {
  const r = await fetch(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'xiaozhi-local' },
    body: JSON.stringify(body || {})
  })
  if (!r.ok) throw new Error(`HTTP ${r.status}: ${path}`)
  return r.json()
}

export const api = {
  // 状态与首页
  status: () => get('/api/status'),
  selfcheck: () => get('/api/selfcheck'),
  repair: (item) => post('/api/repair', { item }),
  // 任务
  tasks: (params = {}) => {
    const q = new URLSearchParams(params).toString()
    return get('/api/tasks' + (q ? '?' + q : ''))
  },
  taskStatus: (task_id) => post('/api/tasks/status', { task_id }),
  followUp: (task_id, text) => post('/api/follow_up', { task_id, text }),
  handoffTask: (task_id, agent, text, confirm_context) =>
    post('/api/tasks/handoff', { task_id, agent, text, confirm_context: !!confirm_context }),
  compareTask: (task_id, agent, text, include_context = true, confirm_context = true) =>
    post('/api/tasks/compare', { task_id, agent, text,
                                 include_context: !!include_context,
                                 confirm_context: !!confirm_context }),
  chooseCompare: (task_id, agent, turn) =>
    post('/api/tasks/compare/choose', { task_id, agent, turn }),
  reviewTask: (task_id, agent, confirm_context = true) =>
    post('/api/tasks/review', { task_id, agent,
                                confirm_context: !!confirm_context }),
  closeTask: (task_id) => post('/api/tasks/close', { task_id }),
  forkTask: (task_id, turn) => post('/api/tasks/fork', { task_id, turn }),
  setTaskBudget: (task_id, max_turns, max_credits) =>
    post('/api/tasks/budget', { task_id, max_turns, max_credits }),
  setTaskSchedule: (task_id, payload) =>
    post('/api/tasks/schedule', { task_id, ...(payload || {}) }),
  redeliver: (task_id, agent) => post('/api/tasks/redeliver', { task_id, agent }),
  taskUncertain: (task_id, action) => post('/api/tasks/uncertain', { task_id, action }),
  confirmTask: (id, ok) => post('/api/tasks/confirm', { id, ok }),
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
  // 更新后「本版更新了什么」轻提示
  whatsNew: () => get('/api/whats-new'),
  whatsNewSeen: () => post('/api/whats-new/seen', {}),
  // 斜杠命令(2026-12-13): 本地命令表 / 执行一条本地命令(不进任务队列)
  consoleCommands: () => get('/api/console/commands'),
  consoleCommand: (line) => post('/api/console/command', { line }),
  // 产品档位(2026-12-13): 读当前档位 / 切上下文档位 / 切思考强度 / 开 Max
  agentTiers: (agent, payload) => post(`/api/agent-tiers/${agent}`, payload),
  // 控制面 (2026-11-30)
  stopTask: (task_id) => post('/api/tasks/control', { op: 'stop', task_id }),
  stopAllTasks: () => post('/api/tasks/control', { op: 'stop_all' }),
  pauseTask: (task_id) => post('/api/tasks/control', { op: 'pause', task_id }),
  resumeTask: (task_id) => post('/api/tasks/control', { op: 'resume', task_id }),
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
  checkinPrefs: () => get('/api/checkin-prefs'),
  checkinPrefsSet: (items) => post('/api/checkin-prefs', { items }),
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
  // 手动接入点(ws/wss, 或纯 token): 服务端会做一次真实握手测试
  saveEndpoint: (endpoint) => post('/api/save', { endpoint }),
  // 远程接入(2026-12-14): 监听状态 / 令牌轮换(明文只回一次) / 撤销
  remoteStatus: () => get('/api/remote/status'),
  remoteRotate: (name, scopes) => post('/api/remote/rotate', { name, scopes }),
  remoteRevoke: (name) => post('/api/remote/revoke', { name }),
  // 诊断
  netdiag: () => get('/api/netdiag'),
  installVerify: () => get('/api/install_verify'),
  logsTail: (n = 200) => get(`/api/logs/tail?n=${n}`)
}
