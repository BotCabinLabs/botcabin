// 执行体状态的统一显示口径（2026-12-18 面向普通用户改版）
// 所有页面（首页派发器 / 执行体页 / 新手引导 / 设置页）都从这里取文案：
// · 状态用「在线 / 离线 / 未安装 / 已停用」直说，不再显示 CDP/进程 等技术探针名。
// · 接入方式只分「桌面应用 / 命令行工具」，不暴露内部驱动名、模块名或本地路径。

export function agentKind(a) {
  if (a && a.kind) return a.kind
  const d = String((a && a.driver) || '')
  if (d === 'cli' || d === 'openai_compat'
      || d.startsWith('module:')) return 'cli'
  return 'gui'
}

export function agentPhase(a) {
  if (!a) return 'missing'
  if (a.phase) return a.phase
  if (a.installed === false) return 'missing'
  if (a.enabled === false) return 'disabled'
  if (agentKind(a) === 'cli') return 'ready'
  if (a.status && typeof a.status === 'object') {
    if (a.status.running) return 'ready'
    return a.installed === true ? 'stopped' : 'missing'
  }
  if (a.running) return 'ready'
  if (a.installed) return 'stopped'
  return 'missing'
}

export function isGuiAgent(a) {
  return agentKind(a) === 'gui'
}

export function isAgentReady(a) {
  return agentPhase(a) === 'ready'
}

export function agentKindText(a) {
  return agentKind(a) === 'cli' ? '命令行工具' : '桌面应用'
}

// 主状态文案：在线 / 离线 一眼可见
export function agentStatusText(a) {
  const phase = agentPhase(a)
  if (phase === 'missing') return '未安装'
  if (phase === 'disabled') return '已停用'
  if (phase === 'ready') return '在线'
  return '离线'
}

// 用一句人话说明状态含义
export function agentStatusHint(a) {
  const phase = agentPhase(a)
  if (phase === 'missing') return '没有在这台电脑上检测到安装'
  if (phase === 'disabled') return '路由已停用；在执行体页打开「参与路由」后可用'
  if (agentKind(a) === 'cli') return '已安装，后台按需运行，不需要打开窗口'
  if (phase === 'ready') {
    if (a.status && typeof a.status === 'object'
        && a.status.running && a.status.cdp === false) {
      return '应用正在运行，但未开启自动连接；请手动完全退出后重新打开（不会自动结束进程）'
    }
    return '应用已打开并连接，可以接收任务'
  }
  return '已安装但还没打开；发送任务时会自动帮你打开'
}

// 派发器下拉里的短说明
export function agentMenuDesc(a) {
  const phase = agentPhase(a)
  if (phase === 'missing') return '未安装'
  if (phase === 'disabled') return '已停用 · 到执行体页开启'
  if (agentKind(a) === 'cli') return '在线 · 后台运行'
  if (phase === 'ready') return '在线'
  return '离线 · 未打开'
}

export function agentPhaseClass(a) {
  return agentPhase(a) === 'ready' ? 'on' : 'off'
}

// 通用文案清洗：万一遇到旧接口/插件描述里的技术词，也转成人话
export function friendlyText(raw) {
  let s = String(raw || '').trim()
  if (!s) return ''
  s = s
    .replace(/module:[a-z0-9_\-]+/gi, '扩展接入')
    .replace(/generic[_ ]?cdp/gi, '通用接入')
    .replace(/ProseMirror/gi, '输入框')
    .replace(/headless\s*CLI/gi, '后台运行')
    .replace(/Electron\s*应用/gi, '桌面应用')
    .replace(/CDP\s*\d*/gi, '自动连接')
    .replace(/CDP/gi, '自动连接')
    .replace(/\bCLI\b/gi, '命令行工具')
    .replace(/IPC\s*通道/g, '客户端通道')
    .replace(/use\s*CDP/gi, '')
    .replace(/\s{2,}/g, ' ')
    .trim()
  return s
}

const FRIENDLY_DESC = {
  workbuddy: '日常桌面助手：写文档、查资料、整理文件，默认优先使用。',
  'workbuddy-ai': 'WorkBuddy 国际版客户端：独立账号与桌面助手。',
  codebuddy: '编程与开发助手，适合写代码、改项目、排查问题。',
  trae: '编程协作助手，适合代码任务和项目开发。',
  qwenwork: '办公助手：长文写作、文档处理、技能与资料整理。',
  doubao: '通用对话助手：问答、写作、日常任务，也能操作本机电脑。',
  doubaowork: '工作任务助手：文档处理、资料整理与多步骤办公任务。',
  'deepseek-harness': '本机 AI 助手，可从模型目录选模型与推理档，会话可续接。',
  opencode: '开源编程助手，内置免费模型可选，适合写代码与工程任务。',
  'doubao-cli': '豆包命令行助手（历史接入项）。',
  'openai-compat': '兼容常见 AI 接口的自建服务（实验功能）。',
}

export function agentFriendlyDescription(a) {
  if (!a) return ''
  const key = String(a.name || '').toLowerCase()
  if (FRIENDLY_DESC[key]) return FRIENDLY_DESC[key]
  return friendlyText(a.description) || '本机可用的 AI 执行体。'
}

// 支持表里只显示是否已发现/可用，不展示注册表、命令、路径等来源细节
export function agentCatalogStateText(a) {
  if (!a) return ''
  return a.status === 'supported' ? '本机已发现 · 可使用' : '本机已发现 · 暂未适配'
}
