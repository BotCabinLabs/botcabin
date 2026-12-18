// 执行体显示名单一来源：接口/路由仍用机器名，界面统一成人话名称。
export const AGENT_LABELS = {
  workbuddy: 'WorkBuddy',
  'workbuddy-ai': 'WorkBuddy AI',
  codebuddy: 'CodeBuddy',
  trae: 'Trae CN',
  'trae-cn': 'Trae CN',
  qoder: 'Qoder',
  qwenwork: 'QwenWork',
  'qwenwork-cli': 'QwenWork CLI',
  doubao: '豆包',
  'doubao-cli': '豆包 CLI',
  doubaox: '豆包 X',
  zcode: 'ZCode',
  'openai-compat': 'OpenAI 兼容',
  'deepseek-harness': 'DeepSeek Harness',
  'opencode-aidesktop': 'OpenCode'
}

export function agentLabel(name) {
  if (!name) return '—'
  return AGENT_LABELS[String(name).toLowerCase()] || name
}
