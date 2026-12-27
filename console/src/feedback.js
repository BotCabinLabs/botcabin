import { reactive } from 'vue'
import { track, pageKind, errorCode, inferErrorMeta } from './analytics.js'

export const feedback = reactive({
  toasts: [],
  dialog: null,
})

let seq = 0

export function toast(message, type = 'success', ttl = 3200, action = null) {
  const text = String(message || '').trim()
  if (!text) return 0
  const item = { id: ++seq, message: text, type, action }
  feedback.toasts.push(item)
  if (feedback.toasts.length > 4) feedback.toasts.shift()
  if (ttl > 0) setTimeout(() => dismissToast(item.id), ttl)
  return item.id
}

export function dismissToast(id) {
  const i = feedback.toasts.findIndex(t => t.id === id)
  if (i >= 0) feedback.toasts.splice(i, 1)
}

export function showError(opts = {}) {
  try {
    const inferred = inferErrorMeta(opts.details || opts.message || '', opts.error_code || opts.code)
    const ec = (opts.error_code || opts.code) ? errorCode(opts.error_code || opts.code) : inferred.error_code
    const cat = (opts.category && opts.category !== 'unknown')
      ? opts.category
      : (inferred.category !== 'unknown' ? inferred.category : (opts.category || 'unknown'))
    track('ui_error', {
      error_code: ec,
      category: cat,
      ui_state: 'dialog',
      screen: typeof location !== 'undefined'
        ? pageKind(location.hash ? location.hash.replace(/^#/, '') : location.pathname)
        : 'other',
      retryable: typeof opts.retry === 'function',
      action: opts.action || undefined,
    })
  } catch { /* 统计失败不影响弹窗 */ }
  feedback.dialog = {
    title: opts.title || '操作失败',
    message: opts.message || '请稍后重试。',
    details: opts.details || '',
    retryLabel: opts.retryLabel || '重试',
    retry: typeof opts.retry === 'function' ? opts.retry : null,
  }
}

export function closeDialog(result = false) {
  const d = feedback.dialog
  feedback.dialog = null
  // confirmAction 的调用方在等这个结果; 失败弹窗没有 _resolve
  if (d && typeof d._resolve === 'function') d._resolve(result)
}

// 确认类弹窗(有外部副作用的技能等): resolve(true)=确认, false=取消/关闭/Esc
export function confirmAction(opts = {}) {
  return new Promise((resolve) => {
    feedback.dialog = {
      kind: 'confirm',
      title: opts.title || '确认执行',
      message: opts.message || '',
      details: opts.details || '',
      confirmLabel: opts.confirmLabel || '确认执行',
      cancelLabel: opts.cancelLabel || '取消',
      _resolve: resolve,
    }
  })
}
