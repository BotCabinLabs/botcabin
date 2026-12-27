import { maskPaths } from './text.js'
import { inferErrorMeta } from '../analytics.js'

function clean(value) {
  return maskPaths(String(value || '').replace(/^Error:\s*/, '').trim())
}

export function explainError(error, fallbackTitle = '操作失败') {
  const raw = String(error && error.message ? error.message : error || '').trim()
  const detail = clean(raw)
  const codeHint = error && typeof error === 'object' ? (error.code || error.error_code || '') : ''
  const meta = inferErrorMeta(raw || detail, codeHint)

  if (/Failed to fetch|NetworkError|Load failed|fetch failed/i.test(raw)) {
    return {
      title: fallbackTitle,
      message: '本机服务没有响应。请确认 BotCabin 正在运行，然后重试。',
      details: detail,
      category: 'network',
      error_code: 'NETWORK_ERROR',
    }
  }

  const status = raw.match(/HTTP\s+(\d{3})/i)
  if (status) {
    const code = Number(status[1])
    if (code === 401 || code === 403) {
      return {
        title: fallbackTitle,
        message: '本机服务拒绝了这次操作。请检查设置，或重新配对后再试。',
        details: detail,
        category: 'auth',
        error_code: `HTTP_${code}`,
      }
    }
    if (code === 404) {
      return {
        title: fallbackTitle,
        message: '当前控制台与本机服务版本不一致，请更新到同一版本后重试。',
        details: detail,
        category: 'http',
        error_code: 'HTTP_404',
      }
    }
    if (code >= 500) {
      return {
        title: fallbackTitle,
        message: '本机服务处理失败。可以重试，或到诊断页查看日志。',
        details: detail,
        category: 'server',
        error_code: 'HTTP_5XX',
      }
    }
  }

  return {
    title: fallbackTitle,
    message: detail ? detail.slice(0, 240) : '未知错误，请重试。',
    details: detail,
    category: meta.category,
    error_code: meta.error_code,
  }
}

export function serverError(title, message, details = '', fallback = '操作没有完成', code = '') {
  const detail = clean(details || message || '')
  const msg = clean(message) || fallback
  const meta = inferErrorMeta(msg || detail, code)
  return {
    title,
    message: msg,
    details: detail,
    category: meta.category === 'unknown' ? 'server' : meta.category,
    error_code: code ? meta.error_code : (meta.error_code === 'UNKNOWN' ? 'SERVER_ERROR' : meta.error_code),
  }
}
