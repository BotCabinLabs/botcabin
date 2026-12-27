<template>
  <section class="panel pf-panel" aria-label="出站隐私防火墙">
    <div class="panel-head">
      <div class="ph-l">
        <span class="panel-title">出站隐私防火墙</span>
        <span class="count">{{ stateBadge }}</span>
      </div>
      <span class="panel-link" style="cursor: default">
        {{ pf.backend ? ('加密：' + pf.backend.toUpperCase()) : '仅本机' }} · 默认关闭
      </span>
    </div>

    <div class="panel-body pf-body">
      <div v-if="loadError || pf.vault_error" class="pf-res bad" role="alert">
        <b>隐私防火墙异常：{{ pf.vault_error || loadError }}</b>
      </div>

      <div class="pf-row">
        <div class="pf-text">
          <b>启用出站脱敏与凭据阻断（实验）</b>
          <p>
            开启后，密码/密钥/令牌/银行卡会自动阻断外发；邮箱、手机号、路径、金额和自定义敏感词会替换为稳定占位符再发送，
            执行体回复后仅在本机界面还原，磁盘日志与遥测不留原文。
          </p>
        </div>
        <button type="button" class="set-switch" role="switch"
                :aria-checked="prefs.enabled" aria-label="启用出站隐私防火墙"
                :disabled="busy" @click="togglePref('enabled', !prefs.enabled)">
          <span class="set-knob" aria-hidden="true"></span>
        </button>
      </div>

      <div class="pf-row">
        <div class="pf-text">
          <b>仅本地模式（禁止外发云端执行体）</b>
          <p>开启后只放行明确登记的本机执行体，阻止将任务发送到云端 AI 应用。</p>
        </div>
        <button type="button" class="set-switch" role="switch"
                :aria-checked="prefs.local_only" aria-label="仅本地模式"
                :disabled="busy" @click="togglePref('local_only', !prefs.local_only)">
          <span class="set-knob" aria-hidden="true"></span>
        </button>
      </div>

      <details class="pf-details">
        <summary>
          自定义敏感词典（{{ terms.length }}）与发送前脱敏预览
          <span v-if="pf.recent_blocked_count" class="pf-stat">
            · 近期阻断 {{ pf.recent_blocked_count }} / 脱敏 {{ pf.recent_redacted_count || 0 }}
          </span>
        </summary>

        <div class="pf-sub">
          <div class="pf-form">
            <input v-model="termVal" type="text" class="pf-input"
                   placeholder="输入客户名/项目代号（加密保存在本机）" maxlength="120" />
            <select v-model="termTag" class="pf-select" aria-label="占位符标签">
              <option value="CUSTOMER">客户</option>
              <option value="PROJECT">项目</option>
              <option value="COMPANY">公司</option>
              <option value="ENTITY">敏感词</option>
            </select>
            <button type="button" class="btn-p" :disabled="busy || !termVal.trim()"
                    @click="addTerm">添加</button>
          </div>

          <div v-if="terms.length" class="pf-tags">
            <span v-for="t in terms" :key="t.id" class="pf-tag">
              {{ t.tag }} · {{ t.masked_value }}
              <button type="button" class="pf-x" aria-label="删除词条"
                      @click="deleteTerm(t.id)">×</button>
            </span>
          </div>

          <div class="pf-preview-box">
            <div class="pf-form">
              <input v-model="previewInput" type="text" class="pf-input"
                     placeholder="粘贴示例文本测试脱敏/阻断效果（不落盘、不外发）" />
              <button type="button" class="btn-p" :disabled="busy || !previewInput.trim()"
                      @click="runPreview">预览脱敏</button>
            </div>
            <div v-if="previewRes" class="pf-res" :class="previewRes.blocked ? 'bad' : (previewRes.action === 'redacted' ? 'ok' : '')">
              <b v-if="previewRes.blocked">已阻断（{{ previewRes.code }}）：{{ previewRes.message }}</b>
              <template v-else>
                <div class="pf-res-meta">
                  级别：{{ previewRes.sensitivity }} · 动作：{{ previewRes.action }}
                  <span v-if="previewRes.rules_triggered && previewRes.rules_triggered.length">
                    · 命中：{{ previewRes.rules_triggered.join(', ') }}
                  </span>
                </div>
                <pre class="pf-pre">{{ previewRes.redacted_text }}</pre>
              </template>
            </div>
          </div>

          <div class="pf-foot">
            <button type="button" class="btn-p" :disabled="busy"
                    @click="clearSessions">清空任务占位符映射</button>
            <span class="pf-hint">映射仅加密存于本机 data/privacy_vault.dat，绝不上传。</span>
          </div>
        </div>
      </details>
    </div>
  </section>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { api } from '../api.js'
import { toast, showError } from '../feedback.js'
import { explainError } from '../utils/errors.js'

const pf = ref({})
const loadError = ref('')
const busy = ref(false)
const termVal = ref('')
const termTag = ref('CUSTOMER')
const previewInput = ref('')
const previewRes = ref(null)

const prefs = computed(() => pf.value.prefs || {
  enabled: false, local_only: false, redact_paths: true, redact_amounts: true, block_secrets: true
})
const terms = computed(() => pf.value.custom_terms || [])
const stateBadge = computed(() => {
  if (loadError.value || pf.value.vault_error) return '状态异常'
  if (prefs.value.local_only) return '仅本地模式'
  if (prefs.value.enabled) return '已开启'
  return '默认关闭'
})

async function load() {
  try {
    const r = await api.privacyStatus()
    if (r && r.prefs) {
      pf.value = r
      loadError.value = ''
    } else {
      loadError.value = (r && r.message) || '隐私状态读取失败'
    }
  } catch (e) {
    loadError.value = explainError(e, '隐私状态读取失败').message
  }
}

async function togglePref(key, val) {
  if (busy.value) return
  busy.value = true
  try {
    const patch = { [key]: val }
    if (key === 'local_only' && val) patch.enabled = true
    if (key === 'enabled' && !val && prefs.value.local_only) patch.local_only = false
    const r = await api.privacyPrefsSet(patch)
    if (r && r.ok === false) throw new Error(r.message || '保存隐私设置失败')
    const next = (r && r.prefs) || patch
    const on = !!(next.enabled || next.local_only)
    toast(on ? '隐私防火墙设置已开启' : '隐私防火墙设置已关闭', 'success')
    await load()
  } catch (e) {
    showError({ ...explainError(e, '保存隐私设置失败'), retry: () => togglePref(key, val) })
  } finally { busy.value = false }
}

async function addTerm() {
  const val = termVal.value.trim()
  if (!val || busy.value) return
  busy.value = true
  try {
    const r = await api.privacyVaultTerms({ action: 'add', value: val, tag: termTag.value })
    if (r && r.ok === false) throw new Error(r.message || '添加敏感词失败')
    termVal.value = ''
    toast('已加密保存到本机敏感词典', 'success')
    await load()
  } catch (e) {
    showError({ ...explainError(e, '添加敏感词失败'), retry: addTerm })
  } finally { busy.value = false }
}

async function deleteTerm(id) {
  if (!id || busy.value) return
  busy.value = true
  try {
    const r = await api.privacyVaultTerms({ action: 'delete', id })
    if (r && r.ok === false) throw new Error(r.message || '删除失败')
    toast('已删除敏感词', 'success')
    await load()
  } catch (e) {
    showError({ ...explainError(e, '删除敏感词失败') })
  } finally { busy.value = false }
}

async function runPreview() {
  const txt = previewInput.value.trim()
  if (!txt || busy.value) return
  busy.value = true
  try {
    const r = await api.privacyPreview({ text: txt })
    if (r && r.ok === false && !r.blocked) throw new Error(r.message || '预览失败')
    previewRes.value = r
  } catch (e) {
    showError({ ...explainError(e, '脱敏预览失败') })
  } finally { busy.value = false }
}

async function clearSessions() {
  if (busy.value) return
  busy.value = true
  try {
    const r = await api.privacyVaultTerms({ action: 'clear_sessions' })
    if (r && r.ok === false) throw new Error(r.message || '清空失败')
    toast('已清空本机占位符映射', 'success')
    await load()
  } catch (e) {
    showError({ ...explainError(e, '清空映射失败') })
  } finally { busy.value = false }
}

onMounted(load)
</script>

<style scoped>
.pf-panel {
  max-width: 780px;
}
.pf-body { display: flex; flex-direction: column; gap: 12px; }
.pf-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 14px;
}
.pf-text { flex: 1; min-width: 0; }
.pf-text b { display: block; font-size: 12.5px; color: var(--fg); margin-bottom: 3px; }
.pf-text p { margin: 0; font-size: 11.5px; line-height: 1.55; color: var(--fg-dim); }
.set-switch {
  position: relative;
  flex: none;
  width: 44px;
  height: 24px;
  border-radius: 99px;
  border: 1px solid var(--border-strong);
  background: var(--bg-elev);
  cursor: pointer;
  padding: 0;
  transition: var(--t);
}
.set-switch .set-knob {
  position: absolute;
  top: 2px;
  left: 2px;
  width: 18px;
  height: 18px;
  border-radius: 50%;
  background: var(--fg-dim);
  transition: transform .18s ease, background .18s ease;
}
.set-switch[aria-checked="true"] {
  background: var(--accent-fill);
  border-color: var(--accent-line);
}
.set-switch[aria-checked="true"] .set-knob {
  transform: translateX(20px);
  background: var(--accent);
}
.set-switch:disabled { opacity: .5; cursor: default; }
.set-switch:focus-visible,
.btn-p:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}
.btn-p {
  padding: 6px 14px;
  border-radius: 8px;
  font-size: 12px;
  background: var(--bg-elev);
  color: var(--fg);
  border: 1px solid var(--border-strong);
  cursor: pointer;
  transition: var(--t);
}
.btn-p:hover:not(:disabled) {
  background: var(--bg-hover);
  border-color: var(--accent-line);
}
.btn-p:disabled {
  opacity: 0.4;
  cursor: default;
}
.pf-details {
  border-top: 1px solid var(--border-faint);
  padding-top: 10px;
}
.pf-details summary {
  cursor: pointer;
  font-size: 12px;
  color: var(--fg-muted);
  user-select: none;
}
.pf-stat { color: var(--fg-faint); font-family: var(--mono); font-size: 11px; }
.pf-sub { margin-top: 10px; display: flex; flex-direction: column; gap: 10px; }
.pf-form { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
.pf-input {
  flex: 1;
  min-width: 180px;
  padding: 6px 10px;
  border-radius: 8px;
  border: 1px solid var(--border);
  background: var(--bg-elev);
  color: var(--fg);
  font-size: 12px;
}
.pf-select {
  padding: 6px 8px;
  border-radius: 8px;
  border: 1px solid var(--border);
  background: var(--bg-elev);
  color: var(--fg);
  font-size: 12px;
}
.pf-tags { display: flex; flex-wrap: wrap; gap: 6px; }
.pf-tag {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 2px 8px;
  border-radius: 99px;
  border: 1px solid var(--border);
  background: var(--bg-elev);
  font-size: 11px;
  color: var(--fg-muted);
  font-family: var(--mono);
}
.pf-x {
  border: 0;
  background: transparent;
  color: var(--fg-faint);
  cursor: pointer;
  padding: 0 2px;
}
.pf-x:hover { color: var(--bad); }
.pf-res {
  margin-top: 8px;
  padding: 8px 10px;
  border-radius: 8px;
  border: 1px solid var(--border);
  background: var(--bg-elev);
  font-size: 11.5px;
}
.pf-res.bad { border-color: var(--bad-line); color: var(--bad); }
.pf-res.ok { border-color: var(--accent-line); }
.pf-res-meta { font-family: var(--mono); font-size: 10.5px; color: var(--fg-dim); margin-bottom: 4px; }
.pf-pre {
  margin: 0;
  white-space: pre-wrap;
  word-break: break-word;
  font-family: var(--mono);
  font-size: 11.5px;
  color: var(--fg);
}
.pf-foot { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.pf-hint { font-size: 11px; color: var(--fg-faint); }
</style>
