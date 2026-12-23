<template>
  <div class="page">
    <PageHeader icon="grid" eyebrow="Agents · 高级接入" title="高级接入"
                subtitle="未识别的 AI 应用：只读扫描并生成通用接入模板；已支持的执行体请在「执行体」页统一管理。">
      <template #meta>
        <span class="chip">{{ available.length }} 个未识别候选</span>
      </template>
    </PageHeader>

    <div class="adv-bar">
      <router-link to="/agents" class="adv-back">← 返回执行体管理</router-link>
      <button type="button" class="adv-scan" :disabled="scanning" @click="doScan()">
        <AppIcon name="refresh" :size="13" /> {{ scanning ? '扫描中…' : '扫描本机 AI 应用' }}
      </button>
      <span v-if="updated" class="adv-meta">上次扫描 {{ updated }}</span>
    </div>

    <div class="adv-hint">
      这里是执行体页的补充入口：只处理<b>还没被支持列表识别</b>的桌面 AI 应用。
      核心 5 端、DeepSeek Harness、OpenCode 等已支持执行体的所有设置都在
      <router-link to="/agents">执行体</router-link> 页，不在此重复配置。
    </div>

    <section v-if="available.length" class="panel plug-panel">
      <div class="panel-head">
        <div class="ph-l">
          <span class="panel-title">发现可接入应用</span>
          <span class="count">{{ available.length }}</span>
        </div>
        <span class="panel-link" style="cursor: default">未验证模板 · 一键导入</span>
      </div>
      <div class="panel-body">
        <div v-for="c in available" :key="c.name" class="plug-row">
          <span class="plug-mark" aria-hidden="true">{{ mark(c.name) }}</span>
          <div class="plug-main">
            <div class="plug-line">
              <span class="plug-name">{{ c.display || c.name }}</span>
              <span v-if="c.verified" class="plug-state on">已验证模板</span>
              <span v-else class="plug-state">未验证</span>
              <button class="plug-import" @click="doImport(c)"
                      :disabled="ops[c.name] === 'import'">
                {{ ops[c.name] === 'import' ? '导入中…' : '导入模板' }}</button>
            </div>
            <div class="plug-desc">导入后作为实验性执行体（暂未验证）；请到执行体页实际试用后再打开路由开关。</div>
            <div class="plug-meta">
              <span>{{ c.electron ? 'Electron 应用' : '本机应用' }}</span><i></i>
              <span :title="c.exe">{{ prettyPath(c.exe) }}</span>
            </div>
          </div>
        </div>
      </div>
    </section>

    <div v-else class="panel adv-empty glass">
      <b>{{ scanning ? '正在扫描本机 AI 应用…' : '没有发现未识别的 AI 应用' }}</b>
      <p v-if="!scanning">
        已支持的核心应用与命令行工具会在执行体页自动识别和管理；只有支持列表还没收录、但看起来是 AI 的桌面应用会出现在这里。
      </p>
    </div>
  </div>
</template>

<script setup>
import { onMounted, ref } from 'vue'
import PageHeader from '../components/PageHeader.vue'
import AppIcon from '../components/AppIcon.vue'
import { api } from '../api.js'
import { toast, showError } from '../feedback.js'
import { explainError, serverError } from '../utils/errors.js'

const available = ref([])
const scanning = ref(false)
const updated = ref('')
const ops = ref({})

function mark(n) {
  const s = String(n || '?').trim()
  if (/^[A-Za-z]/.test(s)) return s.replace(/[^A-Za-z]/g, '').slice(0, 2).toUpperCase()
  return s.slice(0, 1)
}
const prettyPath = s => String(s || '').replace(/[A-Z]:\\Users\\[^\\\s]+/gi, '~')

async function doScan(showToast = true) {
  scanning.value = true
  try {
    const r = await api.pluginScan()
    if (r && r.ok === false) {
      showError({
        ...serverError('扫描失败', r.message || '扫描没有完成', JSON.stringify(r, null, 2)),
        retry: () => doScan(),
      })
      return
    }
    available.value = r.candidates || []
    updated.value = new Date().toLocaleTimeString('zh-CN',
      { hour: '2-digit', minute: '2-digit', second: '2-digit' })
    if (showToast) {
      toast(`扫描完成：发现 ${available.value.length} 个未识别候选`, 'success')
    }
  } catch (e) {
    if (showToast) showError({ ...explainError(e, '扫描失败'), retry: () => doScan() })
  } finally {
    scanning.value = false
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
      toast(`${c.display || c.name}: ${r.message || '已导入'}（可在执行体页查看）`, 'success')
      available.value = available.value.filter(x => x.name !== c.name)
    }
  } catch (e) {
    showError({
      ...explainError(e, '导入失败 · ' + c.name),
      retry: () => doImport(c),
    })
  } finally {
    ops.value[c.name] = ''
  }
}

onMounted(() => doScan(false))
</script>

<style scoped>
.adv-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
  margin-bottom: 12px;
}
.adv-back {
  color: var(--fg-muted);
  text-decoration: none;
  font-size: 12px;
  padding: 5px 9px;
  border: 1px solid var(--border);
  border-radius: 8px;
}
.adv-back:hover { color: var(--accent); border-color: var(--accent-line); }
.adv-scan {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 6px 12px;
  border-radius: 8px;
  border: 1px solid var(--accent-line);
  background: var(--accent-fill);
  color: var(--accent);
  font-size: 12px;
  cursor: pointer;
}
.adv-scan:hover:not(:disabled) { background: var(--accent-soft); }
.adv-scan:disabled { opacity: 0.45; cursor: default; }
.adv-meta { font-size: 11px; color: var(--fg-faint); }
.adv-hint {
  max-width: 860px;
  margin-bottom: 14px;
  padding: 9px 12px;
  border: 1px solid var(--border-faint);
  border-radius: 10px;
  background: var(--bg-elev);
  font-size: 11.5px;
  line-height: 1.65;
  color: var(--fg-dim);
}
.adv-hint a { color: var(--accent); text-decoration: none; }
.adv-hint a:hover { text-decoration: underline; }
.plug-panel { max-width: 860px; }
.plug-row {
  display: flex;
  gap: 12px;
  padding: 14px 2px;
  border-bottom: 1px solid var(--border-faint);
}
.plug-row:last-child { border-bottom: 0; }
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
.plug-main { flex: 1; min-width: 0; }
.plug-line { display: flex; align-items: center; gap: 8px; min-height: 22px; font-size: 12.5px; flex-wrap: wrap; }
.plug-name { font-weight: 600; color: var(--fg); font-size: 13px; }
.plug-state {
  flex: none;
  font-size: 9.5px;
  padding: 1px 6px;
  border-radius: 99px;
  color: var(--fg-faint);
  border: 1px solid var(--border-faint);
}
.plug-state.on { color: var(--ok); }
.plug-desc { margin-top: 4px; font-size: 11.5px; line-height: 1.65; color: var(--fg-dim); }
.plug-meta { display: flex; align-items: center; gap: 7px; margin-top: 5px; font-size: 10.5px; color: var(--fg-faint); }
.plug-meta i { width: 2px; height: 2px; border-radius: 50%; background: currentColor; opacity: 0.7; }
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
.plug-import:hover { background: var(--bg-hover); }
.plug-import:disabled { opacity: 0.4; cursor: default; }
.adv-empty { max-width: 860px; padding: 18px 16px; }
.adv-empty b { font-size: 13px; color: var(--fg); }
.adv-empty p { margin: 6px 0 0; font-size: 12px; line-height: 1.65; color: var(--fg-dim); }
</style>
