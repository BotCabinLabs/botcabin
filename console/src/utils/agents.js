// 执行体显示名单一来源：接口/路由仍用机器名，界面统一成人话名称。
export const AGENT_LABELS = {
  workbuddy: 'WorkBuddy',
  'workbuddy-ai': 'WorkBuddy AI',
  codebuddy: 'CodeBuddy',
  trae: 'Trae CN',
  'trae-cn': 'Trae CN',
  qwenwork: '千问办公',
  'qwenwork-cli': '千问办公 CLI',
  doubao: '豆包',
  doubaowork: '豆包工作',
  'doubao-cli': '豆包 CLI',
  zcode: 'ZCode',
  'openai-compat': 'OpenAI 兼容',
  'deepseek-harness': 'DeepSeek Harness',
  opencode: 'OpenCode',
  'opencode-aidesktop': 'OpenCode'
}

export function agentLabel(name) {
  if (!name) return '—'
  return AGENT_LABELS[String(name).toLowerCase()] || name
}
