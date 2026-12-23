// 任务状态/阶段的唯一显示口径（2026-12-21，依据 INTERACTION-LANGUAGE-AND-SHORTCUT-STANDARD §1.6）
// 页面（首页 / 任务中心 / 任务跟进 / 执行体页 / 顶栏活动条）统一从这里取文案：
// 完成态词：待确认 / 排队中 / 派发中 / 执行中 / 等你回复 / 已暂停 / 已完成 / 失败 / 已取消。
// 按钮动词另用：停止 / 取消（不把状态词当按钮文案）。

export const STATUS_LABEL = {
  confirm: '待确认',
  pending: '排队中',
  queued: '排队中',
  dispatching: '派发中',
  running: '执行中',
  awaiting_input: '等你回复',
  paused: '已暂停',
  done: '已完成',
  failed: '失败',
  cancelled: '已取消'
}

export const PHASE_LABEL = {
  accepted: '已受理',
  preparing: '准备执行体',
  waiting_reply: '等待回复',
  running: '执行中',
  dispatching: '派发中',
  queued: '排队中',
  awaiting_input: '等你回复',
  paused: '已暂停',
  done: '已完成',
  failed: '失败',
  cancelled: '已取消'
}

export function statusLabel(s) {
  if (!s) return ''
  return STATUS_LABEL[s] || String(s)
}

export function phaseLabel(t, fallback = '') {
  if (!t) return fallback
  if (typeof t === 'string') return PHASE_LABEL[t] || fallback
  return PHASE_LABEL[t.phase] || PHASE_LABEL[t.status] || t.phase || t.status || fallback
}

/** 按更新时间降序（ ts > updated_ts > 0 ），共享排序口径。 */
export function sortTasks(list) {
  return [...(list || [])].sort(
    (a, b) => (b.ts || b.updated_ts || 0) - (a.ts || a.updated_ts || 0))
}

/** 按创建时间降序（ created_ts > ts > 0 ），共享排序口径。 */
export function sortTasksCreated(list) {
  return [...(list || [])].sort(
    (a, b) => (b.created_ts || b.ts || 0) - (a.created_ts || a.ts || 0))
}
