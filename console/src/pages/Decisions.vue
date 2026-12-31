<template>
  <div class="page">
    <PageHeader v-if="!embedded" icon="branch" eyebrow="Memory · 决策记忆"
                title="决策记忆"
                subtitle="你处理过的选择，下次同一张卡自动照此选。">
      <template #meta>
        <span class="chip" :class="error ? 'chip-bad' : 'chip-ok'">
          {{ error ? '读取失败' : '自动处置 ' + autoRate + '%' }}
        </span>
      </template>
    </PageHeader>

    <div class="dc-tools">
      <span v-if="embedded" class="chip" :class="error ? 'chip-bad' : 'chip-ok'">
        {{ error ? '读取失败' : '自动处置 ' + autoRate + '%' }}
      </span>
      <button @click="load" :disabled="loading" class="dc-refresh">
        {{ loading ? '刷新中…' : '刷新' }}</button>
      <span class="dc-note">近 {{ days }} 天 · 只存本机</span>
    </div>

    <div v-if="error" class="glass p-5">
      <InlineNotice type="error" title="决策账本没有读到" :message="error"
                    action-text="重试" @action="load" />
    </div>

    <template v-else>
      <!-- 四个处置口径 -->
      <div class="dc-stats">
        <div class="dc-stat">
          <span>自动处置</span>
          <b class="dc-num ok">{{ n('auto') }}</b>
          <small>规则直接答了</small>
        </div>
        <div class="dc-stat">
          <span>按你的习惯</span>
          <b class="dc-num accent">{{ n('learned') }}</b>
          <small>沿用你上次的选择</small>
        </div>
        <div class="dc-stat">
          <span>你处理的</span>
          <b>{{ n('user') }}</b>
          <small>在任务卡上答复</small>
        </div>
        <div class="dc-stat">
          <span>转给你的</span>
          <b class="dc-num warn">{{ n('deferred') }}</b>
          <small>规则不敢替你答</small>
        </div>
      </div>

      <!-- 学到的偏好 -->
      <section class="panel dc-panel">
        <div class="panel-head">
          <div class="ph-l">
            <span class="panel-title">已学会的选择偏好</span>
            <span class="count">{{ prefs.length }}</span>
          </div>
          <span class="panel-link" style="cursor: default">下次遇到同一张选择卡自动照此选</span>
        </div>
        <div class="panel-body">
          <div v-for="p in prefs" :key="p.key" class="dc-pref">
            <span class="dc-agent">{{ p.agent }}</span>
            <span class="dc-q" :title="maskPaths(p.question)">{{ maskPaths(p.question) || '(无问句)' }}</span>
            <span class="dc-arrow">→</span>
            <span class="dc-choice" :title="maskPaths(p.choice)">{{ maskPaths(p.choice) }}</span>
            <span class="dc-n">{{ p.count }} 次</span>
            <button type="button" class="dc-forget" @click="forget(p)">忘记</button>
          </div>
          <div v-if="!prefs.length" class="dc-empty">
            还没有学到偏好。遇到选择卡时你处理一次，同一张卡下次就会自动照此选。
          </div>
        </div>
      </section>

      <!-- 规则边界 -->
      <section class="panel dc-panel" style="margin-top: 14px;">
        <div class="panel-head">
          <div class="ph-l"><span class="panel-title">什么会自动答，什么不会</span></div>
        </div>
        <div class="panel-body dc-rules">
          <div class="dc-rule"><span class="dc-tag ok">自动</span>
            选择卡：任务文本里点名了某个选项 / 任务带了路径 / 产品标「推荐」/ 你上次选过。</div>
          <div class="dc-rule"><span class="dc-tag ok">自动</span>
            确认卡：待确认的路径全部在 wb_tasks、wb_automation、Desktop 之内。</div>
          <div class="dc-rule"><span class="dc-tag warn">问你</span>
            白名单外的删除 / 覆盖 / 格式化，说不清操作目标的确认，读取不存在的文件 —— 不猜。</div>
          <div class="dc-rule"><span class="dc-tag warn">不学</span>
            确认类不学习自动放行：你对同一类确认点过几次，也不会变成自动批准。</div>
        </div>
      </section>

      <!-- 最近决策 -->
      <section class="panel dc-panel" style="margin-top: 14px;">
        <div class="panel-head">
          <div class="ph-l">
            <span class="panel-title">最近决策</span>
            <span class="count">{{ items.length }}</span>
          </div>
          <span class="panel-link" style="cursor: default">data/decisions.jsonl</span>
        </div>
        <div class="panel-body">
          <button v-for="(d, i) in items" :key="d.ts + '-' + i" type="button"
                  class="dc-row" :class="{ link: !!d.task_id }"
                  :disabled="!d.task_id" @click="openTask(d.task_id)">
            <span class="dc-time">{{ fmtClock(d.ts) }}</span>
            <span class="dc-agent">{{ d.agent || '—' }}</span>
            <span class="dc-kind">{{ d.kind_label }}</span>
            <span class="dc-dec" :class="'dec-' + d.decision">{{ d.decision_label }}</span>
            <span class="dc-main" :title="maskPaths(d.question)">
              {{ maskPaths(d.question) || maskPaths(d.reason) || '—' }}
              <small v-if="d.answer">{{ maskPaths(d.answer) }}</small>
            </span>
          </button>
          <div v-if="!items.length" class="dc-empty">
            近 {{ days }} 天没有待选择 / 待确认的记录。
          </div>
        </div>
      </section>
    </template>
  </div>
</template>

<script setup>
// 决策记忆(2026-12-14): 待处理/待确认是一种状态收集 —— 这里是它的展示面,
// 也是后续"决策舱"(基于历史帮用户自动决策)的入口。
import { ref, computed, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import PageHeader from '../components/PageHeader.vue'
import InlineNotice from '../components/InlineNotice.vue'
import { api } from '../api.js'
import { explainError } from '../utils/errors.js'
import { maskPaths } from '../utils/text.js'
import { fmtClock } from '../utils/fmt.js'
import { toast, showError } from '../feedback.js'

// embedded：作为「记忆 → 决策记忆」页内视图时，隐藏自带页头（状态胶囊移到工具行）
defineProps({ embedded: { type: Boolean, default: false } })

const router = useRouter()
const days = 7
const stats = ref({})
const items = ref([])
const prefs = ref([])
const loading = ref(false)
const error = ref('')

const autoRate = computed(() => stats.value.auto_rate ?? 0)
function n(k) {
  return (stats.value.by_decision || {})[k] ?? 0
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    const r = await api.decisions(80, days)
    stats.value = r.stats || {}
    items.value = r.items || []
    prefs.value = r.prefs || []
  } catch (e) {
    error.value = explainError(e, '决策账本读取失败').message
  }
  loading.value = false
}

async function forget(p) {
  try {
    const r = await api.decisionForget(p.key)
    prefs.value = r.prefs || []
    toast(r.ok ? '已忘记这条偏好' : (r.message || '没有这条偏好'))
  } catch (e) {
    showError({ title: '忘记偏好失败',
                message: explainError(e, '忘记偏好失败').message,
                retry: () => forget(p) })
  }
}

function openTask(taskId) {
  if (!taskId) return
  router.push({ path: '/tasks', query: { open: taskId } })
}

onMounted(load)
</script>

<style scoped>
.dc-tools { display: flex; align-items: center; gap: 10px; margin-bottom: 12px; }
.dc-refresh {
  height: 28px; padding: 0 9px; border: 0; border-radius: 7px;
  background: transparent; color: var(--fg-dim); font: inherit; font-size: 12px; cursor: pointer;
}
.dc-refresh:hover:not(:disabled) { background: var(--bg-hover); color: var(--fg); }
.dc-refresh:disabled { opacity: .5; cursor: default; }
.dc-note { font-size: 11px; color: var(--fg-faint); }
.dc-stats {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 0;
  max-width: 780px;
  margin-bottom: 14px;
  border-top: 1px solid var(--border-faint);
  border-bottom: 1px solid var(--border-faint);
}
.dc-stat {
  padding: 12px 14px 11px 0;
  border: 0;
  border-radius: 0;
  background: transparent;
}
.dc-num.ok { color: var(--ok); }
.dc-num.accent { color: var(--accent); }
.dc-num.warn { color: var(--warn); }
.dc-stat span {
  display: block;
  font-size: 10.5px;
  letter-spacing: .06em;
  color: var(--fg-faint);
}
.dc-stat b {
  display: block;
  margin-top: 4px;
  font-family: var(--mono);
  font-size: 21px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}
.dc-stat small {
  display: block;
  margin-top: 2px;
  font-size: 10.5px;
  color: var(--fg-faint);
}
.dc-panel { max-width: 780px; }
.dc-pref {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 0;
  font-size: 12.5px;
  border-bottom: 1px solid var(--border-faint);
}
.dc-pref:last-child { border-bottom: 0; }
.dc-agent {
  flex: none;
  padding: 1px 7px;
  border: 1px solid var(--border);
  border-radius: 99px;
  font-size: 10.5px;
  color: var(--fg-dim);
}
.dc-q {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--fg-dim);
}
.dc-arrow { flex: none; color: var(--fg-faint); }
.dc-choice {
  flex: 0 1 auto;
  min-width: 0;
  max-width: 42%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--fg);
  font-weight: 600;
}
.dc-n {
  flex: none;
  font-family: var(--mono);
  font-size: 11px;
  color: var(--fg-faint);
}
.dc-forget {
  flex: none;
  border: 0;
  background: transparent;
  color: var(--fg-faint);
  font: inherit;
  font-size: 11px;
  cursor: pointer;
}
.dc-forget:hover { color: var(--bad); }
.dc-rules { font-size: 12.5px; }
.dc-rule {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 6px 0;
  color: var(--fg-dim);
  line-height: 1.6;
}
.dc-tag {
  flex: none;
  margin-top: 3px;
  padding: 0 7px;
  border: 1px solid var(--border);
  border-radius: 99px;
  font-size: 10.5px;
  line-height: 17px;
}
.dc-tag.ok { color: var(--ok); border-color: var(--ok); }
.dc-tag.warn { color: var(--warn); border-color: var(--warn); }
.dc-row {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  padding: 7px 0;
  border: 0;
  border-bottom: 1px solid var(--border-faint);
  background: transparent;
  color: inherit;
  font: inherit;
  font-size: 12.5px;
  text-align: left;
}
.dc-row:last-child { border-bottom: 0; }
.dc-row.link { cursor: pointer; }
.dc-row.link:hover .dc-main { color: var(--fg); }
.dc-time {
  flex: none;
  font-family: var(--mono);
  font-size: 11px;
  color: var(--fg-faint);
}
.dc-kind { flex: none; font-size: 11px; color: var(--fg-faint); }
.dc-dec { flex: none; font-size: 11.5px; }
.dec-auto { color: var(--ok); }
.dec-learned { color: var(--accent); }
.dec-user { color: var(--fg); }
.dec-deferred { color: var(--warn); }
.dc-main {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--fg-dim);
}
.dc-main small {
  margin-left: 8px;
  font-size: 11px;
  color: var(--fg-faint);
}
.dc-empty {
  padding: 10px 0;
  font-size: 12px;
  color: var(--fg-faint);
}
@media (max-width: 640px) {
  .dc-stats { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .dc-tools { flex-wrap: wrap; margin-bottom: 10px; }
  .dc-pref { flex-wrap: wrap; row-gap: 4px; }
  .dc-pref .dc-arrow { display: none; }
  .dc-pref .dc-q { order: 5; flex: 1 1 100%; white-space: normal; line-height: 1.5; }
  .dc-pref .dc-choice { max-width: none; flex: 1 1 80px; }
  .dc-row { flex-wrap: wrap; row-gap: 3px; }
  .dc-row .dc-main { flex: 1 1 100%; order: 5; white-space: normal; line-height: 1.5; }
  .dc-row .dc-main small { display: block; margin-left: 0; margin-top: 2px; }
  .dc-rule { line-height: 1.7; }
}
</style>
