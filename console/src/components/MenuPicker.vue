<template>
  <div class="mp" ref="root">
    <button ref="btn" type="button" class="mp-btn" :class="{ active: !!modelValue, open }"
            :title="title" aria-haspopup="listbox" :aria-expanded="open"
            @click="toggle" @keydown.down.prevent="openAt(0)"
            @keydown.enter.prevent="toggle" @keydown.up.prevent="openAt(-1)">
      <slot name="icon" />
      <span class="mp-label">{{ currentLabel }}</span>
      <span class="mp-caret" aria-hidden="true">⌄</span>
    </button>

    <transition name="pop">
      <div v-if="open" ref="pop" class="mp-pop" :class="[align, dir]"
           :style="popStyle"
           role="listbox" tabindex="-1" @keydown="onKey" @mousedown.stop>
        <div v-if="searchable" class="mp-search">
          <input ref="qEl" v-model="q" type="text" placeholder="筛选…"
                 aria-label="筛选选项"
                 autocomplete="off" spellcheck="false" @keydown="onKey">
        </div>
        <div class="mp-list">
          <div v-if="!visible.length" class="mp-empty">{{ emptyText }}</div>
          <template v-for="g in groups" :key="g.key">
            <div v-if="g.label" class="mp-group" role="presentation">{{ g.label }}</div>
            <button v-for="it in g.items" :key="it.o.value || '∅'"
                    type="button" class="mp-opt"
                    :class="{ on: it.i === sel, cur: it.o.value === modelValue, off: it.o.disabled }"
                    role="option" :aria-selected="it.o.value === modelValue"
                    :disabled="it.o.disabled" :title="it.o.title || ''"
                    @mousedown.prevent="pick(it.o)" @mousemove="sel = it.i">
              <span class="mp-opt-main">
                <span class="mp-opt-label">
                  {{ it.o.label }}
                  <span v-if="it.o.custom" class="mp-badge">Enter 使用</span>
                </span>
                <span v-if="it.o.desc" class="mp-opt-desc">{{ it.o.desc }}</span>
              </span>
              <span v-if="it.o.hint" class="mp-opt-hint">{{ it.o.hint }}</span>
              <span v-if="it.o.value === modelValue" class="mp-check" aria-hidden="true">✓</span>
            </button>
          </template>
        </div>
        <div v-if="clearable && modelValue || actions.length" class="mp-foot">
          <button v-for="a in actions" :key="a.key" type="button"
                  class="mp-act" :disabled="a.disabled" :title="a.title || ''"
                  @mousedown.prevent="runAction(a)">{{ a.label }}</button>
          <button v-if="clearable && modelValue" type="button" class="mp-clear"
                  @mousedown.prevent="clear">清除选择</button>
        </div>
      </div>
    </transition>
  </div>
</template>

<script setup>
// MenuPicker(2026-12-13): 底部栏的统一选择器 —— 替代原生 <select>。
// 原生下拉在深色控制台里是系统画的灰盒子, 选项只有一行字、没有说明、不能搜,
// 一排放 6 个就特别"死"。这里做成 Cursor / Claude 那种弹层:
//   · 输入即筛选(可关), ↑↓/Enter/Esc, 选中打勾, 当前项高亮;
//   · 每项两行: 名字 + 一句说明, 右侧一个短标签(倍率/档位数);
//   · 向上弹(底栏在最下方), 不会把页面顶下去;
//   · allowCustom 时, 搜不到也能"按名称使用"(技能目录外的名字仍可调)。
import { computed, nextTick, onBeforeUnmount, onUnmounted, ref, watch } from 'vue'

const props = defineProps({
  modelValue: { type: String, default: '' },
  options: { type: Array, default: () => [] },
  label: { type: String, default: '选择' },
  title: { type: String, default: '' },
  searchable: { type: Boolean, default: false },
  allowCustom: { type: Boolean, default: false },
  customLabel: { type: Function, default: null },
  clearable: { type: Boolean, default: false },
  align: { type: String, default: 'left' },
  width: { type: String, default: '260px' },
  emptyText: { type: String, default: '没有匹配项' },
  // 菜单级动作（如“管理模板…”）：不占用主底栏，打开选择器后一步进入
  actions: { type: Array, default: () => [] },
  // 输入框内嵌 chip 选完后直接回输入框继续打字；独立筛选器可保留触发按钮焦点
  returnFocusToTrigger: { type: Boolean, default: true }
})
const emit = defineEmits(['update:modelValue', 'pick', 'open', 'action', 'filter'])

let filterTimer = null
function scheduleFilterEmit() {
  if (filterTimer) clearTimeout(filterTimer)
  filterTimer = setTimeout(() => {
    filterTimer = null
    if (open.value && q.value.trim()) emit('filter')
  }, 300)
}

const root = ref(null)
const btn = ref(null)
const pop = ref(null)
const qEl = ref(null)
const open = ref(false)
const q = ref('')
const sel = ref(0)
// 面板默认向上弹(底栏贴底)。输入框长高/窗口变矮时上方可能放不下:
// 量一下上下空间, 不够就翻到下方, 同时把列表高度压到剩余空间里。
const dir = ref('up')
const listMax = ref(300)
const popLeft = ref(null)
const popMaxW = ref(null)
const popStyle = computed(() => ({
  width: props.width,
  '--lm': listMax.value + 'px',
  ...(popLeft.value !== null ? { left: popLeft.value + 'px', right: 'auto' } : {}),
  ...(popMaxW.value ? { maxWidth: popMaxW.value } : {})
}))

function topInset() {
  // 顶栏/主内容区上沿的安全边距：避免菜单向上弹时遮住筛选框
  const tb = document.querySelector('.topbar')
  const main = document.querySelector('.main') || document.querySelector('.work')
  const tbBottom = tb ? tb.getBoundingClientRect().bottom : 0
  const mainTop = main ? main.getBoundingClientRect().top : 0
  return Math.max(8, Math.round(Math.max(tbBottom, mainTop)) + 8)
}
function measure() {
  const el = btn.value
  if (!el) return
  const r = el.getBoundingClientRect()
  const inset = topInset()
  const above = Math.max(120, Math.round(r.top - 8 - inset))
  const below = Math.max(0, Math.round(window.innerHeight - r.bottom - 16))
  const down = above < 240 && below > above
  dir.value = down ? 'down' : 'up'
  const chrome = props.searchable ? 104 : 58
  listMax.value = Math.max(120, Math.min(300, (down ? below : above) - chrome))
}
// 菜单较宽/按钮靠边（尤其手机）时，把弹层水平夹回视口内
function clampX() {
  if (!open.value) return
  nextTick(() => {
    const rootEl = root.value
    const popEl = pop.value
    if (!rootEl || !popEl) return
    const rr = rootEl.getBoundingClientRect()
    const pr = popEl.getBoundingClientRect()
    const vw = window.innerWidth
    const pad = 8
    // 手机端左侧有图标窄栏：夹到主内容区里，避免弹层钻到侧栏下面
    const mainEl = document.querySelector('.main') || document.querySelector('.work')
    const mainR = mainEl ? mainEl.getBoundingClientRect() : null
    const minLeft = mainR && mainR.width > 0
      ? Math.max(8, Math.round(mainR.left) + 8) : pad
    const maxW = Math.max(200, vw - minLeft - pad)
    popMaxW.value = maxW + 'px'
    const width = Math.min(pr.width, maxW)
    let want = props.align === 'right' ? rr.right - width : rr.left
    const natural = want
    if (want + width > vw - pad) want = vw - pad - width
    if (want < minLeft) want = minLeft
    popLeft.value = Math.abs(want - natural) < 0.5 ? null : Math.round(want - rr.left)
  })
}

const currentLabel = computed(() => {
  const o = props.options.find(x => x.value === props.modelValue)
  return (o && o.label) || props.modelValue || props.label
})

const visible = computed(() => {
  const needle = q.value.trim().toLowerCase()
  const list = props.options.filter(o => !needle ||
    (o.label || '').toLowerCase().includes(needle) ||
    (o.value || '').toLowerCase().includes(needle) ||
    (o.desc || '').toLowerCase().includes(needle) ||
    (o.hint || '').toLowerCase().includes(needle) ||
    (o.groupLabel || '').toLowerCase().includes(needle) ||
    (o.group || '').toLowerCase().includes(needle))
  if (props.allowCustom && needle) {
    const exact = props.options.some(o =>
      (o.value || '').toLowerCase() === needle)
    if (!exact) {
      list.unshift({
        value: q.value.trim(), custom: true,
        label: props.customLabel ? props.customLabel(q.value.trim()) : q.value.trim(),
        desc: '不在目录里，仍会按名称尝试调用'
      })
    }
  }
  return list
})

// beta.4 M6: 选项带 group/groupLabel 时按首次出现顺序分组渲染；组头不占键盘索引。
// 大道至简：只有多于一个来源组时才显示组头，单组菜单不额外增加一行标题。
const grouped = computed(() => {
  const keys = new Set(props.options
    .map(o => String((o && (o.group || o.groupLabel)) || ''))
    .filter(Boolean))
  return keys.size > 1
})
const groups = computed(() => {
  const out = []
  const byKey = new Map()
  visible.value.forEach((o, i) => {
    const key = grouped.value ? String(o.group || o.groupLabel || '') : ''
    let g = byKey.get(key)
    if (!g) {
      g = {
        key,
        label: grouped.value && key ? (o.groupLabel || '其他来源') : '',
        items: []
      }
      byKey.set(key, g)
      out.push(g)
    }
    g.items.push({ o, i })
  })
  return out
})

watch(open, (v) => {
  if (filterTimer) { clearTimeout(filterTimer); filterTimer = null }
  if (!v) return
  emit('open')
  q.value = ''
  const i = visible.value.findIndex(o => o.value === props.modelValue)
  sel.value = i >= 0 ? i : 0
  nextTick(() => {
    if (props.searchable && qEl.value) qEl.value.focus()
    else if (pop.value) pop.value.focus()
    clampX()
  })
})
watch(visible, () => {
  if (sel.value >= visible.value.length) sel.value = 0
})
// 输入筛选后从第一条开始, 不要沿用打开时的下标(否则 ↓ 的落点会飘)
watch(q, () => {
  sel.value = 0
  if (q.value.trim()) scheduleFilterEmit()
  else if (filterTimer) { clearTimeout(filterTimer); filterTimer = null }
})

function toggle() {
  if (open.value) { close(); return }
  measure()
  open.value = true
}
function openAt(dir0) {
  if (!open.value) { measure(); open.value = true }
  nextTick(() => {
    const n = visible.value.length
    if (!n) return
    sel.value = dir0 < 0 ? n - 1 : 0
  })
}
function close() {
  open.value = false
  nextTick(() => { if (btn.value) btn.value.focus() })
}
function pick(o) {
  if (o.disabled) return
  emit('update:modelValue', o.value)
  emit('pick', o)
  open.value = false
  if (props.returnFocusToTrigger) nextTick(() => { if (btn.value) btn.value.focus() })
}
function clear() {
  emit('update:modelValue', '')
  open.value = false
}
function runAction(a) {
  if (!a || a.disabled) return
  emit('action', a.key)
  open.value = false
}
function onKey(e) {
  const n = visible.value.length
  if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); close(); return }
  if (e.key === 'Tab') { open.value = false; return }
  if (!n) return
  if (e.key === 'ArrowDown') {
    e.preventDefault()
    sel.value = (sel.value + 1) % n
  } else if (e.key === 'ArrowUp') {
    e.preventDefault()
    sel.value = (sel.value - 1 + n) % n
  } else if (e.key === 'Enter') {
    e.preventDefault()
    const o = visible.value[sel.value]
    if (o) pick(o)
  }
}

function onDocDown(e) {
  if (root.value && !root.value.contains(e.target)) open.value = false
}
// 窗口缩放 / 输入框长高后, 重新量一次上下空间(否则按旧高度翻错方向)
function onResize() { if (open.value) { measure(); clampX() } }
watch(open, (v) => {
  if (v) {
    document.addEventListener('mousedown', onDocDown, true)
    window.addEventListener('resize', onResize)
  } else {
    document.removeEventListener('mousedown', onDocDown, true)
    window.removeEventListener('resize', onResize)
  }
})
onBeforeUnmount(() => {
  if (filterTimer) { clearTimeout(filterTimer); filterTimer = null }
  document.removeEventListener('mousedown', onDocDown, true)
  window.removeEventListener('resize', onResize)
})
</script>

<style scoped>
.mp { position: relative; display: inline-flex; max-width: 100%; }
.mp-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  max-width: 190px;
  padding: 6px 11px;
  border: 1px solid var(--border);
  border-radius: 99px;
  background: var(--bg-elev);
  color: var(--fg-muted);
  font: inherit;
  font-size: 11.5px;
  cursor: pointer;
  transition: border-color var(--t), color var(--t), background var(--t);
}
.mp-btn:hover, .mp-btn.open { border-color: var(--border-strong); color: var(--fg); }
.mp-btn.active {
  color: var(--accent);
  border-color: var(--accent-line);
  background: var(--accent-fill);
}
.mp-btn:focus-visible { outline: 2px solid var(--accent-line); outline-offset: 2px; }
.mp-label {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  min-width: 0;
}
.mp-caret { font-size: 10px; opacity: .65; line-height: 1; }

/* 向上弹: 底栏贴底, 向下会把页面顶长; 上方空间不足时由 JS 翻成向下 */
.mp-pop {
  position: absolute;
  bottom: calc(100% + 8px);
  z-index: 60;
  background: var(--bg-card);
  border: 1px solid var(--border-strong);
  border-radius: 12px;
  box-shadow: var(--shadow-pop);
  padding: 5px;
  max-width: calc(100vw - 32px);
  max-height: calc(100vh - 24px);
  display: flex;
  flex-direction: column;
  outline: none;
}
.mp-pop.down { top: calc(100% + 8px); bottom: auto; }
.mp-pop.left { left: 0; }
.mp-pop.right { right: 0; }
.mp-search { padding: 2px 2px 5px; }
.mp-search input {
  width: 100%;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--bg-elev);
  color: var(--fg);
  font: inherit;
  font-size: 12.5px;
  padding: 7px 9px;
  outline: none;
}
.mp-search input:focus { border-color: var(--accent-line); }
.mp-search input::placeholder { color: var(--fg-faint); }
.mp-list { flex: 1 1 auto; min-height: 0; max-height: var(--lm, 300px); overflow: auto; }
.mp-group {
  position: sticky;
  top: -5px;
  z-index: 1;
  padding: 7px 9px 4px;
  margin: 0 -5px;
  background: var(--bg-card);
  color: var(--fg-faint);
  font-size: 10.5px;
  font-weight: 600;
  letter-spacing: .02em;
  user-select: none;
}
.mp-group:first-child { padding-top: 3px; }
.mp-opt {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  padding: 7px 8px;
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: var(--fg);
  font: inherit;
  text-align: left;
  cursor: pointer;
}
.mp-opt.on { background: var(--accent-fill); }
.mp-opt.cur .mp-opt-label { color: var(--accent); }
.mp-opt.off { opacity: .45; cursor: default; }
.mp-opt-main { flex: 1 1 auto; min-width: 0; display: flex; flex-direction: column; gap: 1px; }
.mp-opt-label {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12.5px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.mp-badge {
  flex: none;
  font-size: 9.5px;
  padding: 1px 5px;
  border-radius: 99px;
  color: var(--accent);
  background: var(--accent-fill);
  border: 1px solid var(--accent-line);
}
.mp-opt-desc {
  font-size: 11px;
  color: var(--fg-faint);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.mp-opt-hint {
  flex: none;
  font-family: var(--mono);
  font-size: 10px;
  color: var(--fg-faint);
}
.mp-check { flex: none; font-size: 11px; color: var(--accent); }
.mp-empty { padding: 14px 10px; font-size: 12px; color: var(--fg-faint); }
.mp-foot {
  margin-top: 4px;
  padding-top: 4px;
  border-top: 1px solid var(--border-faint);
}
.mp-clear,
.mp-act {
  display: block;
  width: 100%;
  padding: 6px 8px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--fg-dim);
  font: inherit;
  font-size: 11.5px;
  text-align: left;
  cursor: pointer;
}
.mp-clear:hover,
.mp-act:hover:not(:disabled) { background: var(--bg-hover); color: var(--accent); }
.mp-act:disabled { opacity: .45; cursor: default; }
.mp-clear:hover { color: var(--bad); }

.pop-enter-active, .pop-leave-active {
  transition: opacity .13s ease, transform .13s ease;
  transform-origin: bottom center;
}
.pop-enter-from, .pop-leave-to { opacity: 0; transform: translateY(4px) scale(.985); }
/* 关闭动画期间整块不再接事件: 快速连点不会点到正在退场的旧面板 */
.pop-leave-active { pointer-events: none; }
</style>
