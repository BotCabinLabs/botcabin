// fmt.js —— 控制台统一数据格式化层(2026-12-04)
// 规矩: 全站时间/时长/数字/百分比/积分只用这里的函数, 页面不再自写
// (参照 magpie compact 约定 + 成熟控制台通用做法, EXECUTION-PLAN §12.3)
//
// 统一口径:
//   时间戳   —— 一律秒级 epoch(API 层已保证; ms 侧在 fmt 内兼容)
//   时长     —— 一律秒; <60s 显示 "45s", <1h 显示 "2m08s", ≥1h "1h05m"
//   百分比   —— 比率输入(0-1)整数%; 额度 used_pct(0-100)保留 1 位
//   大数     —— token/调用数 ≥1e4 用 compact("1.2k"/"3.4M", magpie compact 同款)
//   积分/消耗 —— 两位小数 + 单位跟注("积分"), 不混用"点/credit/分"

// 兼容秒/毫秒 epoch 与后端常见的 ISO 时间串（额度窗口 read_at 是 ISO）
const asSec = (ts) => {
  if (typeof ts === 'string') {
    const n = Date.parse(ts)
    return Number.isFinite(n) ? n / 1000 : NaN
  }
  return ts > 1e12 ? ts / 1000 : ts
}

/** 相对时间: 刚刚 / N 分钟前 / N 小时前 / N 天前 / 具体日期 */
export function relTime(ts) {
  if (!ts) return '—'
  const sec = asSec(ts)
  if (!Number.isFinite(sec)) return '—'
  const diff = Date.now() / 1000 - sec
  if (diff < 0) return '刚刚'
  if (diff < 60) return '刚刚'
  if (diff < 3600) return Math.floor(diff / 60) + ' 分钟前'
  if (diff < 86400) return Math.floor(diff / 3600) + ' 小时前'
  if (diff < 7 * 86400) return Math.floor(diff / 86400) + ' 天前'
  const d = new Date(sec * 1000)
  return `${d.getMonth() + 1}/${d.getDate()}`
}

/** 时钟: 当日 → HH:MM; 跨日 → MM/DD HH:MM */
export function fmtClock(ts) {
  if (!ts) return '—'
  const sec = asSec(ts)
  if (!Number.isFinite(sec)) return '—'
  const d = new Date(sec * 1000)
  const hm = d.toLocaleTimeString('zh-CN',
    { hour: '2-digit', minute: '2-digit' })
  const today = new Date()
  if (d.toDateString() === today.toDateString()) return hm
  return `${d.getMonth() + 1}/${d.getDate()} ${hm}`
}

/** 时长(秒): "45s" | "2m08s" | "1h05m"; 空值 "—" */
export function dur(sec) {
  const s = Number(sec) || 0
  if (s < 60) return `${Math.round(s)}s`
  if (s < 3600) {
    const m = Math.floor(s / 60)
    return `${m}m${String(Math.round(s % 60)).padStart(2, '0')}s`
  }
  const h = Math.floor(s / 3600)
  return `${h}h${String(Math.floor((s % 3600) / 60)).padStart(2, '0')}m`
}

/** 整数千分位: 938 → "938"; 1234567 → "1,234,567" */
export function num(n) {
  return (Number(n) || 0).toLocaleString('en-US')
}

/** 大数压缩(magpie compact 同款): 12,340 → "12.3k"; 1,200,000 → "1.2M" */
export function compact(n) {
  const v = Number(n) || 0
  if (v >= 1e6) return (v / 1e6).toFixed(1).replace(/\.0$/, '') + 'M'
  if (v >= 1e4) return (v / 1e3).toFixed(1).replace(/\.0$/, '') + 'k'
  return num(Math.round(v))
}

/** 积分/消耗: 两位小数(聚合值大时自动 compact) */
export function credits(n) {
  const v = Number(n) || 0
  if (v >= 1e5) return compact(v)
  return v.toFixed(2)
}

/** 比率(0-1)→ 整数百分比, 自动夹 [0,100]; 空值 "—" */
export function pct(v) {
  if (v === undefined || v === null) return '—'
  const n = Math.round((Number(v) || 0) * 100)
  return Math.min(100, Math.max(0, n)) + '%'
}

/** 额度已用(0-100)→ 1 位小数(quotas schema used_pct 同口径) */
export function usedPct(v) {
  const n = Number(v) || 0
  return Math.min(100, Math.max(0, n)).toFixed(1)
}
