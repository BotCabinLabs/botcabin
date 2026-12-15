<template>
  <div class="page">
    <PageHeader icon="grid" eyebrow="Operations · 插件" title="插件中心" subtitle="扫描本机 AI 应用并批量接入,插件清单与开关集中管理。">
      <template #meta>
        <span class="chip">{{ plugins.length }} 个插件</span>
        <span class="chip" :class="nEnabled ? '' : 'chip-off'">{{ nEnabled }} 启用</span>
      </template>
    </PageHeader>

    <div class="flex gap-2 mb-4 items-center">
      <button @click="load()" :disabled="loading"
              class="px-3 py-1.5 rounded-lg text-sm
                      text-white/40 hover:text-white/70 transition-all">
        <AppIcon name="refresh" :size="13" /> 刷新</button>
      <button @click="doScan" :disabled="scanning"
              class="px-3 py-1.5 rounded-lg text-sm bg-cyan-500/10 text-cyan-400
                     border border-cyan-500/25 hover:bg-cyan-500/20
                     disabled:opacity-40 transition-all">
        {{ scanning ? '扫描中…' : '扫描本机 AI 应用' }}</button>
      <span v-if="updated" class="text-xs text-white/30">更新于 {{ updated }}</span>
    </div>

    <div v-if="loading" class="glass p-5"><SkeletonBlock :rows="4" /></div>
    <div v-else-if="error" class="glass p-5">
      <InlineNotice type="error" title="无法加载插件" :message="error"
                    action-text="重试" @action="load" />
    </div>
    <section v-else class="panel plug-panel">
      <div class="panel-head">
        <div class="ph-l">
          <span class="panel-title">插件台账</span>
          <span class="count">{{ plugins.length }}</span>
        </div>
        <span class="panel-link" style="cursor: default">/api/plugins</span>
      </div>
      <div class="panel-body">
        <div v-for="p in plugins" :key="p.name" class="plug-row">
          <span class="plug-mark" aria-hidden="true">{{ mark(p.name) }}</span>
          <div class="plug-main">
            <div class="plug-line">
              <span class="plug-name">{{ label(p.name) }}</span>
              <span class="plug-state" :class="{ on: p.enabled }">
                {{ p.enabled ? '已启用' : '已停用' }}</span>
              <label class="plug-toggle">
                <input type="checkbox" :checked="p.enabled"
                       :disabled="ops[p.name] === 'toggle'"
                       @change="doToggle(p, $event.target.checked)"
                       class="accent-cyan-500" /> 启用</label>
            </div>
            <div v-if="p.description" class="plug-desc">{{ p.description }}</div>
            <div class="plug-meta">
              <span>{{ p.driver }}</span><i></i>
              <span :title="p.source">{{ p.source }}</span>
            </div>
          </div>
        </div>
        <div v-if="!plugins.length" class="text-xs text-white/30 py-3">
          暂无插件 — 点上方「扫描本机 AI 应用」发现可接入的执行体。
        </div>
      </div>
    </section>

    <!-- 首次运行发现: 已安装但尚未接入的应用(2026-12-05) -->
    <section v-if="available.length" class="panel plug-panel" style="margin-top: 14px;">
      <div class="panel-head">
        <div class="ph-l">
          <span class="panel-title">发现可接入应用</span>
          <span class="count">{{ available.length }}</span>
        </div>
        <span class="panel-link" style="cursor: default">扫描缓存 · 一键导入模板</span>
      </div>
      <div class="panel-body">
        <div v-for="c in available" :key="c.name" class="plug-row">
          <span class="plug-mark" aria-hidden="true">{{ mark(c.name) }}</span>
          <div class="plug-main">
            <div class="plug-line">
              <span class="plug-name">{{ c.display || label(c.name) }}</span>
              <button class="plug-import" @click="doImport(c)"
                      :disabled="ops[c.name] === 'import'">
                {{ ops[c.name] === 'import' ? '导入中…' : '导入' }}</button>
            </div>
            <div class="plug-desc">未验证模板：导入后可在执行体页启动 CDP 实测，再启用。</div>
            <div class="plug-meta">
              <span>{{ c.electron ? 'electron' : '本机应用' }}</span><i></i>
              <span :title="c.exe">{{ prettyPath(c.exe) }}</span>
            </div>
          </div>
        </div>
      </div>
    </section>
  </div>
</template>

<script setup>
// v2(2026-12-04): 占位壳升级为插件台账 — /api/plugins 清单 + 开关 + 扫描
import { ref, computed, onMounted } from 'vue'
import PageHeader from '../components/PageHeader.vue'
import AppIcon from '../components/AppIcon.vue'
import InlineNotice from '../components/InlineNotice.vue'
import SkeletonBlock from '../components/SkeletonBlock.vue'
import { api } from '../api.js'
import { toast, showError } from '../feedback.js'
import { explainError, serverError } from '../utils/errors.js'

const plugins = ref([])
const available = ref([])
const loading = ref(true)
const error = ref('')
const updated = ref('')
const ops = ref({})
const scanning = ref(false)

const nEnabled = computed(() => plugins.value.filter(p => p.enabled).length)

// 插件名是扫描生成的机器标识；展示层给人话名称，内部仍用原 name 调接口。
const KNOWN = {
  'deepseek-harness': 'DeepSeek Harness',
  'opencode-aidesktop': 'OpenCode',
  doubaox: '豆包 X'
}
const label = n => KNOWN[n] || n
const mark = n => {
  const s = label(n)
  if (/^[A-Za-z]/.test(s)) return s.replace(/[^A-Za-z]/g, '').slice(0, 2).toUpperCase()
  return s.slice(0, 1)
}
const prettyPath = s => String(s || '').replace(/[A-Z]:\\Users\\[^\\\s]+/gi, '~')

async function load(silent = false) {
  if (!silent) {
    loading.value = true
    error.value = ''
  }
  try {
    const r = await api.plugins()
    plugins.value = r.plugins || []
    available.value = r.available || []
    updated.value = new Date().toLocaleTimeString('zh-CN',
      { hour: '2-digit', minute: '2-digit', second: '2-digit' })
    error.value = ''
  } catch (e) {
    if (!silent) error.value = explainError(e, '无法加载插件').message
  } finally {
    if (!silent) loading.value = false
  }
}

async function doToggle(p, enabled) {
  ops.value[p.name] = 'toggle'
  try {
    const r = await api.pluginToggle(p.name, enabled)
    if (r && r.ok === false) {
      showError({
        ...serverError('插件切换失败 · ' + p.name,
          r.message || '设置没有生效', JSON.stringify(r, null, 2)),
        retry: () => doToggle(p, enabled),
      })
    } else {
      toast(`${p.name} ${r.message || (enabled ? '已启用' : '已停用')}`, 'success')
    }
  } catch (e) {
    showError({
      ...explainError(e, '插件切换失败 · ' + p.name),
      retry: () => doToggle(p, enabled),
    })
  } finally {
    ops.value[p.name] = ''
    setTimeout(() => load(true), 600)
  }
}

async function doImport(c) {
  ops.value[c.name] = 'import'
  try {
    const r = await api.pluginImport(c.manifest)
    if (r && r.ok === false) {
      showError({
        ...serverError('导入失败 · ' + c.name,
          r.message || '没有导入插件', JSON.stringify(r, null, 2)),
        retry: () => doImport(c),
      })
    } else {
      toast(`${c.name}: ${r.message || '已导入'}`, 'success')
    }
  } catch (e) {
    showError({
      ...explainError(e, '导入失败 · ' + c.name),
      retry: () => doImport(c),
    })
  } finally {
    ops.value[c.name] = ''
    setTimeout(() => load(true), 600)
  }
}

async function doScan() {
  scanning.value = true
  try {
    const r = await api.pluginScan()
    if (r && r.ok === false) {
      showError({
        ...serverError('扫描失败', r.message || '扫描没有完成', JSON.stringify(r, null, 2)),
        retry: () => doScan(),
      })
    } else {
      const msg = r.message || (r.found !== undefined ? `发现 ${r.found} 个候选` : '扫描完成')
      toast(`扫描: ${msg}`, 'success')
    }
  } catch (e) {
    showError({
      ...explainError(e, '扫描失败'),
      retry: () => doScan(),
    })
  } finally {
    scanning.value = false
    setTimeout(() => load(true), 800)
  }
}

onMounted(load)
</script>

<style scoped>
.plug-panel {
  max-width: 860px;
}
.plug-row {
  display: flex;
  gap: 12px;
  padding: 14px 2px;
  border-bottom: 1px solid var(--border-faint);
}
.plug-row:last-child {
  border-bottom: 0;
}
.plug-mark {
  flex: none;
  width: 34px;
  height: 34px;
  border-radius: 9px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-family: var(--mono);
  font-size: 11px;
  font-weight: 600;
  color: var(--accent);
  background: var(--accent-fill);
  border: 1px solid var(--accent-line);
}
.plug-main {
  flex: 1;
  min-width: 0;
}
.plug-line {
  display: flex;
  align-items: center;
  gap: 8px;
  min-height: 22px;
  font-size: 12.5px;
}
.plug-name {
  font-weight: 600;
  color: var(--fg);
  font-size: 13px;
}
.plug-state {
  flex: none;
  font-size: 9.5px;
  padding: 1px 6px;
  border-radius: 99px;
  color: var(--fg-faint);
  border: 1px solid var(--border-faint);
}
.plug-state.on {
  color: var(--ok);
  border-color: rgb(var(--ink) / 0.12);
  background: rgb(var(--ink) / 0.03);
}
.plug-toggle {
  display: flex;
  align-items: center;
  gap: 5px;
  margin-left: auto;
  font-size: 11px;
  color: var(--fg-dim);
  cursor: pointer;
  flex: none;
}
.plug-desc {
  margin-top: 4px;
  font-size: 11px;
  line-height: 1.65;
  color: var(--fg-dim);
}
.plug-meta {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-top: 5px;
  min-width: 0;
  font-family: var(--mono);
  font-size: 9.5px;
  color: var(--fg-faint);
}
.plug-meta span {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.plug-meta span:last-child {
  min-width: 0;
}
.plug-meta i {
  flex: none;
  width: 2px;
  height: 2px;
  border-radius: 50%;
  background: var(--fg-faint);
  opacity: 0.7;
}
.plug-import {
  flex: none;
  margin-left: auto;
  padding: 4px 12px;
  border-radius: 7px;
  font-size: 11px;
  background: var(--bg-elev);
  color: var(--fg);
  border: 1px solid var(--border-strong);
  cursor: pointer;
}
.plug-import:hover {
  background: var(--bg-hover);
}
.plug-import:disabled {
  opacity: 0.4;
  cursor: default;
}
.chip-off {
  opacity: 0.5;
}
</style>
