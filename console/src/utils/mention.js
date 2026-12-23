// @ 执行体提及(2026-12-21): 纯函数, 供 DispatchComposer / TaskFocus 共用。
// 参照各客户端的 @ 习惯(见 docs/roadmap/AGENT-SHORTCUTS-AND-MENTIONS-2026-12-21.md):
//   "@ 必须在文本开头或空白之后, 查询串不含空白/@; 邮箱 a@b、路径不会误触发。"

// 从 (text, caret) 解析当前正在输入的 @/＠ token; 没有返回 null。
// 半角 @ 与全角 ＠ 都触发(中文输入法常见全角); 返回 {query, start, end}。
export function mentionQuery(text, caret) {
  const s = String(text || '')
  const pos = caret == null ? s.length
    : Math.max(0, Math.min(Number(caret) || 0, s.length))
  const m = s.slice(0, pos).match(/(^|\s)[@＠]([^\s@＠]{0,24})$/)
  if (!m) return null
  const query = m[2]
  return { query, start: pos - query.length - 1, end: pos }
}

// 把 [start, end) 的 @token 从文本里删掉(顺带吃掉紧跟的一个空格), 返回新文本与光标位。
export function removeMention(text, start, end) {
  const s = String(text || '')
  const a = Math.max(0, Math.min(Number(start) || 0, s.length))
  const b = Math.max(a, Math.min(Number(end) || a, s.length))
  const before = s.slice(0, a)
  let after = s.slice(b)
  if (after.startsWith(' ')) after = after.slice(1)
  return { text: before + after, caret: before.length }
}

// 按 名称/机器名/别名 子串过滤候选(大小写不敏感, 中文名同样适用)。
export function filterAgentChoices(choices, query) {
  const list = Array.isArray(choices) ? choices : []
  const q = String(query || '').trim().toLowerCase()
  if (!q) return list
  return list.filter(c => {
    const hay = [c.label, c.value, c.alias].filter(Boolean).join(' ').toLowerCase()
    return hay.includes(q)
  })
}

// ---------------- 最近使用执行体(本机 localStorage, 仅界面排序, 不改名单来源) ----------------
export const RECENT_AGENTS_KEY = 'bc.recentAgents.v1'

// 纯函数: 把 value 提到最前, 去重并截断到 max(默认 5)。
export function nextRecentAgents(list, value, max = 5) {
  const cap = Math.max(1, Number(max) || 5)
  const old = (Array.isArray(list) ? list : [])
    .filter(x => typeof x === 'string' && x.trim())
  const name = String(value || '').trim()
  if (!name) return old.slice(0, cap)
  return [name, ...old.filter(x => x !== name)].slice(0, cap)
}

export function loadRecentAgents() {
  try {
    if (typeof localStorage === 'undefined') return []
    const raw = JSON.parse(localStorage.getItem(RECENT_AGENTS_KEY) || '[]')
    if (!Array.isArray(raw)) return []
    return raw.filter(x => typeof x === 'string' && x.trim()).slice(0, 8)
  } catch { return [] }
}

export function rememberAgent(value) {
  const cur = nextRecentAgents(loadRecentAgents(), value)
  try {
    if (typeof localStorage !== 'undefined') {
      localStorage.setItem(RECENT_AGENTS_KEY, JSON.stringify(cur))
    }
  } catch { /* 隐私模式 / 配额满: 仅本次会话内排序 */ }
  return cur
}

// 纯函数: 按最近使用列表排序(未用过的保持原顺序), 不改变原数组。
export function orderByRecent(choices, recent) {
  const list = Array.isArray(choices) ? choices : []
  const rank = new Map((Array.isArray(recent) ? recent : [])
    .map((n, i) => [String(n), i]))
  return list
    .map((c, i) => ({ c, i }))
    .sort((a, b) => {
      const ra = rank.has(a.c && a.c.value) ? rank.get(a.c.value) : 9999
      const rb = rank.has(b.c && b.c.value) ? rank.get(b.c.value) : 9999
      return ra !== rb ? ra - rb : a.i - b.i
    })
    .map(x => x.c)
}

// 状态徽标键: ready=在线, stopped=离线, 其它空(名单已过滤 missing/disabled)。
export function agentStateOfPhase(phase) {
  if (phase === 'ready') return 'online'
  if (phase === 'stopped') return 'offline'
  return ''
}
