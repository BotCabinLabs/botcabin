/**
 * BotCabin 控制台 i18n（beta.5：runtime bridge + 字典）。
 *
 * 设计：
 *  - 字典 key 使用当前中文源文案，en-US 提供英文映射（后续可无痛迁移到 key 常量）；
 *  - 新代码可直接用 t('中文原文')；既有 Vue 页面通过 DOM bridge 自动翻译文本/占位符/title/aria-label；
 *  - 用户任务内容、执行体回复、代码/文件内容绝不翻译（见 SKIP_SELECTOR）；
 *  - 语言切换即时生效并持久化到 localStorage('bc.locale')；
 *  - 默认跟随系统语言（zh* → zh-CN，其他 → en-US）。
 */
import { ref } from 'vue'
import EN_DICT from './locales/en-US.js'

export const LOCALES = ['zh-CN', 'en-US']
const DICT = { 'en-US': EN_DICT || {} }
const CJK_RE = /[\u4e00-\u9fff]/
const STORAGE_KEY = 'bc.locale'

function detectLocale() {
  try {
    const saved = localStorage.getItem(STORAGE_KEY)
    if (saved && LOCALES.includes(saved)) return saved
  } catch { /* ignore */ }
  try {
    const params = new URLSearchParams(window.location.search)
    const q = params.get('lang')
    if (q === 'en' || q === 'en-US') return 'en-US'
    if (q === 'zh' || q === 'zh-CN') return 'zh-CN'
    // 默认策略：中文系统（简/繁，含港澳台）→ 中文；其它语言一律 → 英文。
    const langs = [navigator.language].concat(navigator.languages || [])
    for (const l of langs) {
      if (!l) continue
      if (/^zh/i.test(l)) return 'zh-CN'
    }
  } catch { /* ignore */ }
  return 'en-US'
}

export const locale = ref(detectLocale())
export const isEnglish = () => locale.value === 'en-US'

// Template-literal patterns: keys containing ${...} become regexes so dynamic
// JS-built messages (e.g. `第 ${n} 轮`) translate too.
const PATTERNS = []
const normKey = (s) => String(s || '').replace(/\s+/g, ' ').trim()

function normalizePatternKey(key) {
  let i = 0
  // `{{}}` marks an anonymous interpolation slot; number slots left-to-right.
  return key.replace(/\{\{\s*\}\}/g, () => '{{' + (i++) + '}}')
}
function compilePatterns() {
  PATTERNS.length = 0
  const SIMPLE_TOKEN = /^\$\{[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*\}$/
  for (const [rawKey, val] of Object.entries(DICT['en-US'])) {
    if (!rawKey.includes('${') && !rawKey.includes('{')) continue
    // Skip source template-literal keys whose embedded JS expressions are complex
    // (e.g. `${Math.floor(s / 3600)} 小时前`): runtime DOM never contains the raw
    // template, and compiled patterns would hijack unrelated rendered strings.
    if (rawKey.includes('${') && !rawKey.includes('{{}}')) {
      const toks = rawKey.match(/\$\{[^}]+\}/g) || []
      if (toks.some(t => !SIMPLE_TOKEN.test(t))) continue
    }
    const key = normalizePatternKey(rawKey)
    const tokenRe = /\$\{[^}]+\}|\{[A-Za-z0-9_]+\}|\{\{\d+\}\}/g
    if (!key.match(tokenRe)) continue
    let rx = '^'
    let last = 0
    const map = []
    for (const mm of key.matchAll(tokenRe)) {
      rx += escapeRe(key.slice(last, mm.index))
      map.push(mm[0])
      rx += '(.*?)'
      last = mm.index + mm[0].length
    }
    rx += escapeRe(key.slice(last)) + '$'
    const staticLen = key.replace(/\$\{[^}]+\}|\{[A-Za-z0-9_]+\}|\{\{\d+\}\}/g, '').length
    const prefixStaticLen = key.search(/\$\{[^}]+\}|\{[A-Za-z0-9_]+\}|\{\{\d+\}\}/) >= 0
      ? key.slice(0, key.search(/\$\{[^}]+\}|\{[A-Za-z0-9_]+\}|\{\{\d+\}\}/)).length
      : staticLen
    try {
      PATTERNS.push({ re: new RegExp(rx), tokens: map, val, staticLen, prefixStaticLen })
    } catch { /* ignore malformed */ }
  }
  // Prefix-specific patterns (e.g. "上次 {{0}}", "已跑 {{0}} 次") beat suffix/unit
  // patterns ("{{0}} 小时前", "{{0}} 次") and generic separators ("{{0}} · {{1}}").
  PATTERNS.sort((a, b) => (b.prefixStaticLen - a.prefixStaticLen)
    || (b.staticLen - a.staticLen) || (b.tokens.length - a.tokens.length)
    || (b.val.length - a.val.length))
}
function escapeRe(s) {
  return String(s).replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}
function trimSpaces(s) {
  const m = s.match(/^(\s*)([\s\S]*?)(\s*)$/)
  return m ? m[2] : String(s)
}
function translateCaptured(v, depth = 0) {
  const s = String(v == null ? '' : v)
  if (!CJK_RE.test(s) || depth > 3) return s
  const dict = DICT['en-US']
  const hit = dict[trimSpaces(s)] ?? dict[s]
  if (hit !== undefined) return hit
  return translateString(s, depth)
}
compilePatterns()

export function translateString(raw, _depth = 0) {
  if (locale.value !== 'en-US') return raw
  const s = String(raw == null ? '' : raw)
  if (!CJK_RE.test(s)) return s
  const m = s.match(/^(\s*)([\s\S]*?)(\s*)$/)
  const lead = m ? m[1] : ''
  const core = m ? m[2] : s
  const tail = m ? m[3] : ''
  const dict = DICT['en-US']
  let hit = dict[core]
  if (hit === undefined) hit = dict[normKey(core)]
  if (hit !== undefined) return lead + hit + tail
  // Exact includes internal newline variants
  if (core.includes('\n')) {
    hit = dict[core.replace(/\n+/g, ' ')]
    if (hit !== undefined) return lead + hit + tail
  }
  for (const p of PATTERNS) {
    const pm = core.match(p.re)
    if (!pm) continue
    let out = p.val
    p.tokens.forEach((tok, i) => {
      const tcap = translateCaptured(pm[i + 1], _depth + 1)
      // Positional references ({{0}}, {{1}}...) are preferred; also support
      // reusing the original source token verbatim in translations.
      out = out.split('{{' + i + '}}').join(tcap)
      if (tok !== '{{' + i + '}}') out = out.split(tok).join(tcap)
    })
    // If a translation still contains a captured CJK value, try exact lookup.
    if (CJK_RE.test(out)) {
      const sub = dict[out]
      if (sub !== undefined) out = sub
    }
    return lead + out + tail
  }
  return raw
}

/** Programmatic translation for new/refactored code. */
export function t(key, params) {
  if (locale.value !== 'en-US') {
    if (!params) return key
    return String(key).replace(/\{(\w+)\}/g, (_, k) => (k in params ? params[k] : '{' + k + '}'))
  }
  const dict = DICT['en-US']
  let out = dict[key] ?? translateString(key)
  if (params && typeof out === 'string') {
    out = out.replace(/\{(\w+)\}/g, (_, k) => (k in params ? params[k] : '{' + k + '}'))
  }
  return out
}

export function setLocale(next) {
  if (!LOCALES.includes(next)) next = 'zh-CN'
  if (locale.value === next) return
  locale.value = next
  try { localStorage.setItem(STORAGE_KEY, next) } catch { /* ignore */ }
  applyLocale()
}
export function toggleLocale() {
  setLocale(locale.value === 'en-US' ? 'zh-CN' : 'en-US')
}

// ---------------- DOM bridge ----------------
const ATTRS = ['placeholder', 'title', 'aria-label']
const SKIP_SELECTOR = [
  'script', 'style', 'noscript', 'pre', 'code', 'kbd',
  '.conv-md', '.tf-btext', '.wc-text', '.tf-art-text', '.tc-title', '.auto-title',
  '.recent-prompt', '.ws-title', '.tf-head-title h1', '.tf-info-path', '.tf-code',
  '.pipe-err', '.plan-goal', '.plan-step-desc', '.plan-step-out', '.plan-summary-box pre',
  '[data-no-i18n]', '.hp-key-row p code',
  // user content / task titles / replies / demo data
  '.active-bar .ab-main b', '.tf-rail-row b', '.recent-result',
  '.ws-user-msg', '.ws-reply', '.tf-need-guide', '.tc-prompt', '.rr-title', '.rr-text',
  '.recent-brief', '.decision-sample', '.dec-question',
  '.rt-title', '.rt-sub', '.r-title', '.r-reply', '.recent-row .r-sub',
  '.tc-need-text', '.tc-sub .truncate',
  '.dc-q', '.dc-choice', '.dc-main', '.dc-dec',
  '.needs-title', '.needs-question', '.needs-act-chip', '.needs-theme'
].join(',')
// Textarea/input carry user-typed values, so their text children are skipped — but
// their placeholder/title/aria-label attributes are UI chrome and must translate.
const SKIP_TEXT_SELECTOR = SKIP_SELECTOR + ',textarea,input'

const textState = new WeakMap()
const attrState = new WeakMap()
let observer = null
let started = false

function skipped(el, forAttr = false) {
  try {
    return !!(el && el.closest && el.closest(forAttr ? SKIP_SELECTOR : SKIP_TEXT_SELECTOR))
  } catch { return false }
}

function applyTextNode(node) {
  if (!node || node.nodeType !== 3) return
  const raw = node.nodeValue
  if (raw == null) return
  const prev = textState.get(node)
  if (prev && prev.translated === raw) return // our own write
  if (locale.value !== 'en-US') return
  if (!CJK_RE.test(raw)) {
    if (prev && prev.raw === raw) textState.set(node, { raw, translated: null })
    return
  }
  if (skipped(node.parentElement)) return
  const out = translateString(raw)
  textState.set(node, { raw, translated: out !== raw ? out : null })
  if (out !== raw) node.nodeValue = out
}

function applyAttrs(el) {
  if (!el || el.nodeType !== 1) return
  if (skipped(el, true)) return
  let st = attrState.get(el)
  for (const name of ATTRS) {
    if (!el.hasAttribute || !el.hasAttribute(name)) continue
    const raw = el.getAttribute(name)
    if (raw == null) continue
    if (!st) { st = {}; attrState.set(el, st) }
    const prev = st[name]
    if (prev && prev.translated === raw) continue // our own write
    if (locale.value !== 'en-US') continue
    if (!CJK_RE.test(raw)) { st[name] = { raw, translated: null }; continue }
    const out = translateString(raw)
    st[name] = { raw, translated: out !== raw ? out : null }
    if (out !== raw) el.setAttribute(name, out)
  }
}

function translateSubtree(root) {
  if (!root || locale.value !== 'en-US') return
  if (root.nodeType === 3) { applyTextNode(root); return }
  if (root.nodeType === 1) applyAttrs(root)
  if (!root.querySelectorAll) return
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT | NodeFilter.SHOW_ELEMENT)
  let n = walker.currentNode
  while (n) {
    if (n.nodeType === 3) applyTextNode(n)
    else if (n.nodeType === 1) applyAttrs(n)
    n = walker.nextNode()
  }
}

function restoreSubtree(root) {
  if (!root || !root.querySelectorAll) return
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT | NodeFilter.SHOW_ELEMENT)
  let n = walker.currentNode
  while (n) {
    if (n.nodeType === 3) {
      const st = textState.get(n)
      if (st && st.translated && n.nodeValue === st.translated) n.nodeValue = st.raw
    } else if (n.nodeType === 1) {
      const st = attrState.get(n)
      if (st) {
        for (const name of ATTRS) {
          const a = st[name]
          if (a && a.translated && n.getAttribute(name) === a.translated) n.setAttribute(name, a.raw)
        }
      }
    }
    n = walker.nextNode()
  }
}

function onMutations(records) {
  if (locale.value !== 'en-US') return
  for (const rec of records) {
    if (rec.type === 'childList') {
      for (const node of rec.addedNodes || []) {
        if (node.nodeType === 3) applyTextNode(node)
        else if (node.nodeType === 1) translateSubtree(node)
      }
    } else if (rec.type === 'characterData') {
      applyTextNode(rec.target)
    } else if (rec.type === 'attributes') {
      applyAttrs(rec.target)
    }
  }
}

function observeBody() {
  if (observer || !started || locale.value !== 'en-US') return
  try {
    observer = new MutationObserver(onMutations)
    observer.observe(document.body, {
      childList: true, subtree: true, characterData: true,
      attributes: true, attributeFilter: ATTRS
    })
  } catch { /* observer unavailable: initial pass still applies */ }
}

function stopObserver() {
  if (!observer) return
  try { observer.disconnect() } catch { /* ignore */ }
  observer = null
}

export function startDomI18n() {
  if (started || typeof document === 'undefined') return
  started = true
  document.documentElement.lang = locale.value
  applyLocale()
}

function applyLocale() {
  if (typeof document === 'undefined') return
  document.documentElement.lang = locale.value
  if (!document.body) return
  if (locale.value === 'en-US') {
    translateSubtree(document.body)
    observeBody()
  } else {
    stopObserver()
    restoreSubtree(document.body)
  }
}

export function refreshDocumentTitle(title) {
  const raw = String(title || '')
  const next = raw.split(' · ').map(part => translateString(part)).join(' · ')
  if (document.title !== next) document.title = next
}

export default { locale, t, setLocale, toggleLocale, translateString, startDomI18n }
