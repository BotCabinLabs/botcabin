<template>
  <!-- 首页挂件区(2026-12-14): 只放在主任务栏下方, 不抢输入。
       默认只开 3 个, 自定义里可显示/隐藏、拖拽排序, 选择存本机 localStorage。 -->
  <section class="widgets" aria-label="工作台挂件">
    <div class="wg-head">
      <span class="wg-title">工作台</span>
      <button type="button" class="wg-edit" @click="editing = !editing">
        {{ editing ? '完成编辑' : '自定义' }}
      </button>
    </div>

    <div class="wg-grid" :class="{ editing }">
      <div v-for="w in visible" :key="w.id" class="wg-card" :class="w.tone"
           :draggable="editing"
           @dragstart="onDragStart(w.id)" @dragover.prevent
           @drop.prevent="onDrop(w.id)" @dragend="dragId = ''"
           @click="open(w)">
        <div class="wg-top">
          <span class="wg-label">{{ w.label }}</span>
          <span v-if="editing" class="wg-grip" title="拖拽排序">⠿</span>
          <button v-if="editing" type="button" class="wg-x"
                  :aria-label="'隐藏 ' + w.label" @click.stop="hide(w.id)">×</button>
        </div>
        <div class="wg-value">{{ w.value }}</div>
        <div class="wg-sub">{{ w.sub }}</div>
      </div>
      <button v-if="!visible.length" type="button" class="wg-empty" @click="editing = true">
        工作台没有挂件，点这里添加
      </button>
    </div>

    <div v-if="editing" class="wg-avail">
      <span class="wg-avail-label">隐藏的</span>
      <button v-for="w in hiddenDefs" :key="w.id" type="button" class="wg-chip"
              @click="show(w.id)">＋ {{ w.label }}</button>
      <span v-if="!hiddenDefs.length" class="wg-none">都显示着</span>
      <button type="button" class="wg-reset" @click="reset">恢复默认</button>
    </div>
  </section>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { agentPhase } from '../utils/agentStatus.js'

const props = defineProps({
  agents: { type: Array, default: () => [] },
  attention: { type: Array, default: () => [] },
  usage: { type: Object, default: () => ({}) },
  // 决策账本(2026-12-14): {auto, learned, user, deferred, prefs}
  decisions: { type: Object, default: () => ({}) }
})

const router = useRouter()
const KEY = 'bc.widgets.v1'
const ALL = ['checkin', 'agents', 'today', 'decisions', 'fail', 'attention']
const DEFAULT_ORDER = ['checkin', 'agents', 'today', 'decisions', 'fail', 'attention']
const DEFAULT_HIDDEN = ['fail', 'attention']

function load() {
  try {
    const raw = JSON.parse(localStorage.getItem(KEY) || 'null') || {}
    const order = Array.isArray(raw.order)
      ? raw.order.filter(id => ALL.includes(id)) : []
    for (const id of ALL) if (!order.includes(id)) order.push(id)
    const hidden = Array.isArray(raw.hidden)
      ? raw.hidden.filter(id => ALL.includes(id)) : DEFAULT_HIDDEN.slice()
    return { order, hidden }
  } catch {
    return { order: DEFAULT_ORDER.slice(), hidden: DEFAULT_HIDDEN.slice() }
  }
}

const state = ref(load())
const editing = ref(false)
const dragId = ref('')

watch(state, (v) => {
  try { localStorage.setItem(KEY, JSON.stringify(v)) } catch { /* 隐私模式 */ }
}, { deep: true })

const checkinTotal = computed(() =>
  props.agents.filter(a => a.checkin).length || 4)
const checkinOk = computed(() =>
  props.agents.filter(a => a.checkin && a.checkin.ok).length)
const readyCount = computed(() =>
  props.agents.filter(a => agentPhase(a) === 'ready').length)
const failCount = computed(() =>
  (props.usage.agents || []).reduce((n, a) => n + (a.fail || 0), 0))

const defs = computed(() => {
  const total = checkinTotal.value
  const ok = checkinOk.value
  const usageTotal = Number(props.usage.total)
  const attn = props.attention.length
  return {
    checkin: {
      id: 'checkin', label: '今日签到', to: '/agents',
      value: `${ok}/${total}`, sub: ok >= total ? '全部完成' : '已签执行体',
      tone: ok >= total ? 'ok' : (ok ? 'warn' : '')
    },
    agents: {
      id: 'agents', label: '执行体', to: '/agents',
      value: `${readyCount.value}/${props.agents.length || '—'}`,
      sub: '可用', tone: readyCount.value ? 'ok' : ''
    },
    today: {
      id: 'today', label: '近 24h 任务', to: '/usage',
      value: Number.isFinite(usageTotal) ? usageTotal : '—',
      sub: '已落账', tone: ''
    },
    fail: {
      id: 'fail', label: '近 24h 失败', to: '/tasks',
      value: failCount.value, sub: failCount.value ? '点开看任务' : '没有失败',
      tone: failCount.value ? 'bad' : 'ok'
    },
    attention: {
      id: 'attention', label: '待处理', to: '/agents',
      value: attn, sub: attn ? '登录 / 启动 / 签到' : '都正常',
      tone: attn ? 'warn' : 'ok'
    },
    decisions: {
      id: 'decisions', label: '决策记忆', to: '/decisions',
      value: (props.decisions.auto || 0) + (props.decisions.learned || 0),
      sub: '自动答了 · 已学 ' + (props.decisions.prefs || 0) + ' 条偏好',
      tone: (props.decisions.learned || 0) ? 'ok' : ''
    }
  }
})

const visible = computed(() =>
  state.value.order
    .filter(id => !state.value.hidden.includes(id))
    .map(id => defs.value[id])
    .filter(Boolean))
const hiddenDefs = computed(() =>
  state.value.order
    .filter(id => state.value.hidden.includes(id))
    .map(id => defs.value[id])
    .filter(Boolean))

function open(w) {
  if (editing.value) return
  if (w && w.to) router.push(w.to)
}
function hide(id) {
  if (!state.value.hidden.includes(id)) state.value.hidden.push(id)
}
function show(id) {
  state.value.hidden = state.value.hidden.filter(x => x !== id)
}
function reset() {
  state.value = { order: DEFAULT_ORDER.slice(), hidden: DEFAULT_HIDDEN.slice() }
}
function onDragStart(id) {
  if (!editing.value) return
  dragId.value = id
}
function onDrop(id) {
  if (!editing.value || !dragId.value || dragId.value === id) return
  const order = state.value.order.slice()
  const from = order.indexOf(dragId.value)
  const to = order.indexOf(id)
  if (from < 0 || to < 0) return
  order.splice(from, 1)
  order.splice(to, 0, dragId.value)
  state.value.order = order
  dragId.value = ''
}
</script>

<style scoped>
.widgets {
  width: 100%;
  max-width: 760px;
  margin-top: 34px;
  padding-top: 14px;
  border-top: 1px solid var(--border-faint);
}
.wg-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 8px;
}
.wg-title {
  font-size: 10.5px;
  letter-spacing: .08em;
  color: var(--fg-dim);
}
.wg-edit {
  border: 0;
  background: transparent;
  color: var(--fg-faint);
  font: inherit;
  font-size: 10.5px;
  cursor: pointer;
}
.wg-edit:hover { color: var(--accent); }
.wg-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 8px;
}
.wg-grid.editing .wg-card {
  border-style: dashed;
  cursor: grab;
}
.wg-card {
  position: relative;
  padding: 11px 13px 10px;
  border: 1px solid var(--border-faint);
  border-radius: 10px;
  background: var(--bg-card);
  cursor: pointer;
  transition: border-color var(--t), background var(--t), transform var(--t);
}
.wg-card:hover { border-color: var(--border-strong); background: var(--bg-hover); }
.wg-card:active { transform: translateY(1px); }
.wg-top {
  display: flex;
  align-items: center;
  gap: 6px;
}
.wg-label {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 10.5px;
  color: var(--fg-faint);
}
.wg-grip { color: var(--fg-faint); font-size: 11px; cursor: grab; }
.wg-x {
  border: 0;
  background: transparent;
  color: var(--fg-faint);
  font-size: 14px;
  line-height: 1;
  padding: 0 2px;
  cursor: pointer;
}
.wg-x:hover { color: var(--bad); }
.wg-value {
  margin-top: 6px;
  font-family: var(--mono);
  font-size: 21px;
  font-weight: 600;
  letter-spacing: -0.02em;
  color: var(--fg);
  font-variant-numeric: tabular-nums;
}
.wg-card.ok .wg-value { color: var(--ok); }
.wg-card.warn .wg-value { color: var(--warn); }
.wg-card.bad .wg-value { color: var(--bad); }
.wg-sub { margin-top: 2px; font-size: 10.5px; color: var(--fg-faint); }
.wg-empty {
  grid-column: 1 / -1;
  padding: 16px;
  border: 1px dashed var(--border);
  border-radius: 10px;
  background: transparent;
  color: var(--fg-faint);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
}
.wg-empty:hover { border-color: var(--accent-line); color: var(--accent); }
.wg-avail {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 10px;
  font-size: 10.5px;
  color: var(--fg-faint);
}
.wg-avail-label { letter-spacing: .06em; }
.wg-chip {
  padding: 4px 9px;
  border: 1px dashed var(--border);
  border-radius: 99px;
  background: transparent;
  color: var(--fg-dim);
  font: inherit;
  font-size: 10.5px;
  cursor: pointer;
}
.wg-chip:hover { border-color: var(--accent-line); color: var(--accent); }
.wg-none { color: var(--fg-faint); }
.wg-reset {
  margin-left: auto;
  border: 0;
  background: transparent;
  color: var(--fg-faint);
  font: inherit;
  font-size: 10.5px;
  cursor: pointer;
}
.wg-reset:hover { color: var(--accent); }
@media (max-width: 640px) {
  .wg-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
</style>
