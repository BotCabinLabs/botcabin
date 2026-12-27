// Bundled 64x64 agent icons in console/public/agent-icons.
const AGENT_ICONS = {
  workbuddy: '/console/agent-icons/workbuddy.png',
  'workbuddy-ai': '/console/agent-icons/workbuddy.png',
  codebuddy: '/console/agent-icons/codebuddy.png',
  trae: '/console/agent-icons/trae.png',
  qwenwork: '/console/agent-icons/qwenwork.png',
  doubao: '/console/agent-icons/doubao.png',
  doubaowork: '/console/agent-icons/doubaowork.png',
  'deepseek-harness': '/console/agent-icons/deepseek-harness.png',
  opencode: '/console/agent-icons/opencode.png'
}

export function agentIconSrc(name) {
  return AGENT_ICONS[String(name || '').toLowerCase()] || ''
}
