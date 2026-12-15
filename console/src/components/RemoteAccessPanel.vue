<template>
  <section class="panel remote-panel">
    <div class="panel-head">
      <div class="ph-l">
        <span class="panel-title">远程接入（令牌 / 限流 / 审计）</span>
        <span class="count">{{ principals.length }}</span>
      </div>
      <span class="panel-link" style="cursor: default">/api/remote/status</span>
    </div>
    <div class="panel-body">

      <div class="kv"><span>监听状态</span>
        <span :class="st.listening ? 'ok-text' : 'dim'">
          {{ listeningText }}</span>
      </div>
      <div class="kv"><span>最近心跳</span><span class="dim">{{ hbText }}</span></div>
      <div class="kv"><span>活动连接</span><span class="dim">{{ st.active_connections || 0 }}</span></div>
      <div class="kv"><span>限流上限</span>
        <span class="dim">并发 ≤ {{ lim.max_connections }} · {{ lim.per_min }} 次/分钟 · {{ lim.per_hour }} 次/小时</span>
      </div>

      <table v-if="principals.length" class="plist">
        <thead>
          <tr><th>主体</th><th>权限</th><th>创建时间</th><th></th></tr>
        </thead>
        <tbody>
          <tr v-for="p in principals" :key="p.name">
            <td class="mono">{{ p.name }}</td>
            <td>
              <span v-for="s in (p.scopes || [])" :key="s" class="scope">{{ s }}</span>
            </td>
            <td class="dim">{{ fmtTs(p.created_ts) }}</td>
            <td class="ta-r">
              <button class="btn-p small" :disabled="revoking[p.name]"
                      @click="revoke(p)">
                {{ revoking[p.name] ? '撤销中…' : '撤销' }}</button>
            </td>
          </tr>
        </tbody>
      </table>
      <p v-else class="dim note">
        还没有登记任何令牌主体。非环回监听（relay --listen）必须先在这里生成令牌。
      </p>

      <div class="gen-box">
        <div class="box-title">生成新令牌</div>
        <div class="gen-row">
          <input v-model="newName" class="gen-input" maxlength="32"
                 placeholder="主体名，如 phone / ops" @keyup.enter="rotate" />
          <label class="mini-check">
            <input type="checkbox" v-model="scSubmit" /> submit（派发任务）
          </label>
          <label class="mini-check">
            <input type="checkbox" v-model="scRead" /> read（读结果）
          </label>
          <button class="btn-p" :disabled="rotating || !newName.trim() || (!scSubmit && !scRead)"
                  @click="rotate">
            {{ rotating ? '生成中…' : '生成' }}</button>
        </div>
        <div v-if="plain" class="plain-box">
          <div class="plain-warn">只显示一次，请立即保存</div>
          <div class="plain-row">
            <code class="plain">{{ plain }}</code>
            <button class="btn-p" @click="copyPlain">{{ copied ? '已复制' : '复制' }}</button>
          </div>
        </div>
        <div v-if="msg" class="rmsg" :class="msgOk ? 'ok' : 'bad'">{{ msg }}</div>
      </div>

      <div class="audit-box">
        <div class="box-title">审计（最近 {{ auditTail.length }} 条）</div>
        <div v-if="auditTail.length" class="audit-list">
          <div v-for="(e, i) in auditTail" :key="i" class="audit-row">
            <span class="mono dim ts">{{ fmtTs(e.ts) }}</span>
            <span class="ev" :class="e.event">{{ e.event }}</span>
            <span class="mono who">{{ e.principal || '—' }}</span>
            <span class="dim what">{{ e.tool || '' }}{{ e.task_id ? ' #' + e.task_id : '' }} {{ e.message || '' }}</span>
          </div>
        </div>
        <p v-else class="dim note">暂无审计记录（监听模式产生连接/派发后写入 data/remote_audit.jsonl）。</p>
      </div>

    </div>
  </section>
</template>

<script setup>
// 远程接入面板(2026-12-14): 监听状态 / 令牌主体 / 限流 / 审计一览。
// 数据契约: GET /api/remote/status (remote_gateway.status());
// 令牌明文只在 rotate 的响应里出现一次, 前端不做任何持久化。
import { ref, reactive, computed, onMounted, onUnmounted } from 'vue'
import { api } from '../api.js'
import { toast, confirmAction } from '../feedback.js'
import { explainError } from '../utils/errors.js'

const st = ref({})
const revoking = reactive({})
const rotating = ref(false)
const newName = ref('')
const scSubmit = ref(true)
const scRead = ref(true)
const plain = ref('')
const copied = ref(false)
const msg = ref('')
const msgOk = ref(false)
let timer = null

const principals = computed(() => st.value.principals || [])
const lim = computed(() => st.value.limits || {})
const auditTail = computed(() => st.value.audit_tail || [])

const listeningText = computed(() => {
  if (st.value.listening) {
    return `运行中 ws://${st.value.host || '?'}:${st.value.port || '?'}`
  }
  return st.value.stale ? '已停止（心跳超时）' : '未运行（本机-only，无监听）'
})

const hbText = computed(() => {
  const ts = Number(st.value.heartbeat_ts || 0)
  if (!ts) return '—'
  const ago = Math.max(0, Math.round(Date.now() / 1000 - ts))
  return `${new Date(ts * 1000).toLocaleTimeString('zh-CN', { hour12: false })}（${ago}s 前）`
})

function fmtTs(ts) {
  const n = Number(ts || 0)
  if (!n) return '—'
  return new Date(n * 1000).toLocaleString('zh-CN', { hour12: false })
}

async function load() {
  try { st.value = await api.remoteStatus() } catch { /* 保留旧值 */ }
}

async function rotate() {
  const name = newName.value.trim()
  if (!name || rotating.value) return
  rotating.value = true
  msg.value = ''
  const scopes = [scSubmit.value && 'submit', scRead.value && 'read'].filter(Boolean)
  try {
    const r = await api.remoteRotate(name, scopes)
    if (r && r.ok && r.token) {
      plain.value = r.token   // 明文只在此处出现一次; 不落 localStorage
      copied.value = false
      msgOk.value = true
      msg.value = `✓ 主体「${name}」已登记(只存 SHA-256)。改令牌文件/重启监听前, 新令牌对运行中的 listener 也即时生效。`
      newName.value = ''
      toast('新令牌已生成, 请立即保存', 'success')
    } else {
      msgOk.value = false
      msg.value = '✗ ' + ((r && r.message) || '生成失败')
    }
  } catch (e) {
    msgOk.value = false
    msg.value = '✗ ' + explainError(e, '生成失败').message
  }
  rotating.value = false
  setTimeout(load, 600)
}

async function revoke(p) {
  if (revoking[p.name]) return
  revoking[p.name] = true
  let acted = false
  try {
    // 控制台统一的确认弹窗(confirmAction): 原生 window.confirm 会把页面整个卡住
    const ok = await confirmAction({
      title: '撤销令牌',
      message: `撤销主体「${p.name}」？该令牌将立即失效（对运行中的 listener 也即时生效）。`,
      confirmLabel: '撤销'
    })
    if (ok) {
      acted = true
      const r = await api.remoteRevoke(p.name)
      if (r && r.ok) {
        toast(r.removed ? `已撤销「${p.name}」` : (r.message || '没有这个主体'), r.removed ? 'success' : 'warn')
      } else {
        toast((r && r.message) || '撤销失败', 'warn')
      }
    }
  } catch (e) {
    toast(explainError(e, '撤销失败').message, 'warn')
  }
  revoking[p.name] = false
  if (acted) setTimeout(load, 600)
}

async function copyPlain() {
  try {
    await navigator.clipboard.writeText(plain.value)
    copied.value = true
    toast('已复制令牌', 'success')
  } catch {
    copied.value = false
    toast('复制失败，请手动选中令牌复制', 'warn', 5000)
  }
}

onMounted(() => {
  load()
  timer = setInterval(() => { if (!document.hidden) load() }, 8000)
})
onUnmounted(() => { if (timer) clearInterval(timer) })
</script>

<style scoped>
.remote-panel {
  max-width: 780px;
}
.kv {
  display: flex;
  align-items: baseline;
  gap: 10px;
  padding: 6px 0;
  font-size: 11.5px;
  border-bottom: 1px solid var(--border-faint);
}
.kv > span:first-child {
  flex: none;
  width: 72px;
  color: var(--fg-dim);
}
.ok-text {
  color: var(--ok);
}
.dim {
  color: var(--fg-dim);
}
.note {
  margin: 8px 0;
  font-size: 11.5px;
  line-height: 1.7;
}
.mono {
  font-family: var(--mono);
  font-size: 10.5px;
}
.ta-r {
  text-align: right;
}
.plist {
  width: 100%;
  margin-top: 10px;
  border-collapse: collapse;
  font-size: 11.5px;
}
.plist th {
  text-align: left;
  font-weight: 500;
  font-size: 10.5px;
  color: var(--fg-faint);
  padding: 4px 8px 4px 0;
  border-bottom: 1px solid var(--border-faint);
}
.plist td {
  padding: 6px 8px 6px 0;
  border-bottom: 1px solid var(--border-faint);
  color: var(--fg-muted);
}
.scope {
  display: inline-block;
  font-family: var(--mono);
  font-size: 9.5px;
  padding: 1px 6px;
  margin-right: 4px;
  border-radius: 4px;
  border: 1px solid var(--border-faint);
  color: var(--fg-muted);
}
.gen-box,
.audit-box {
  margin-top: 14px;
  padding-top: 10px;
  border-top: 1px solid var(--border-faint);
}
.box-title {
  font-size: 12px;
  color: var(--fg);
  margin-bottom: 8px;
}
.gen-row {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}
.gen-input {
  width: 180px;
  padding: 6px 10px;
  border-radius: 8px;
  border: 1px solid var(--border);
  background: var(--bg-elev);
  color: var(--fg);
  font-family: var(--mono);
  font-size: 11.5px;
  outline: none;
}
.gen-input:focus {
  border-color: var(--border-strong);
}
.mini-check {
  display: flex;
  align-items: center;
  gap: 5px;
  font-size: 11px;
  color: var(--fg-dim);
  cursor: pointer;
}
.plain-box {
  margin-top: 10px;
  padding: 10px;
  border-radius: 8px;
  border: 1px solid var(--warn, #b7791f);
  background: var(--bg-elev);
}
.plain-warn {
  font-size: 11px;
  color: var(--warn, #b7791f);
  margin-bottom: 6px;
}
.plain-row {
  display: flex;
  align-items: center;
  gap: 10px;
}
.plain {
  flex: 1;
  min-width: 0;
  padding: 7px 10px;
  border-radius: 8px;
  background: rgb(var(--ink) / 0.05);
  border: 1px solid var(--border-faint);
  font-family: var(--mono);
  font-size: 11px;
  color: var(--fg);
  overflow-x: auto;
  white-space: nowrap;
  user-select: all;
}
.rmsg {
  margin-top: 8px;
  font-size: 11.5px;
  line-height: 1.6;
}
.rmsg.ok { color: var(--ok); }
.rmsg.bad { color: var(--bad); }
.audit-list {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.audit-row {
  display: flex;
  align-items: baseline;
  gap: 8px;
  font-size: 11px;
  color: var(--fg-dim);
  overflow: hidden;
}
.audit-row .ts {
  flex: none;
  width: 118px;
  color: var(--fg-faint);
}
.ev {
  flex: none;
  font-family: var(--mono);
  font-size: 9.5px;
  padding: 1px 6px;
  border-radius: 4px;
  border: 1px solid var(--border-faint);
  color: var(--fg-muted);
}
.ev.connect, .ev.submit { color: var(--ok); border-color: var(--border); }
.ev.auth_fail, .ev.rate_limited, .ev.conn_limit, .ev.scope_denied, .ev.gate_deny {
  color: var(--bad);
  border-color: var(--border);
}
.who {
  flex: none;
  width: 70px;
  color: var(--fg-muted);
}
.what {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.btn-p {
  padding: 6px 14px;
  border-radius: 8px;
  font-size: 12px;
  background: var(--bg-elev);
  color: var(--fg);
  border: 1px solid var(--border-strong);
  cursor: pointer;
}
.btn-p:hover {
  background: var(--bg-hover);
}
.btn-p:disabled {
  opacity: 0.4;
  cursor: default;
}
.btn-p.small {
  padding: 3px 10px;
  font-size: 11px;
}
</style>
