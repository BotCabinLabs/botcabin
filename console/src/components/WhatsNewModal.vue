<template>
  <Teleport to="body">
    <div v-if="open" class="wn-backdrop" @click.self="close">
      <section ref="panel" class="wn-dialog" role="dialog" aria-modal="true"
               aria-labelledby="wn-title">
        <header class="wn-head">
          <div>
            <span class="wn-eyebrow">WHAT'S NEW</span>
            <h2 id="wn-title">本版更新了什么</h2>
          </div>
          <button type="button" class="wn-x" aria-label="关闭"
                  @click="close"><AppIcon name="close" :size="15" /></button>
        </header>
        <div class="wn-body">
          <div class="wn-ver">BotCabin <b>v{{ version }}</b></div>
          <ul class="wn-list">
            <li v-for="(item, i) in items" :key="i">{{ item }}</li>
          </ul>
          <p class="wn-note">关闭后可在设置 → 软件更新里随时查看或检查新版本。</p>
        </div>
        <footer class="wn-actions">
          <button ref="okBtn" type="button" class="wn-btn primary"
                  @click="close">知道了</button>
        </footer>
      </section>
    </div>
  </Teleport>
</template>

<script setup>
import { nextTick, onUnmounted, ref, watch } from 'vue'
import AppIcon from './AppIcon.vue'

const props = defineProps({
  open: { type: Boolean, default: false },
  version: { type: String, default: '' },
  items: { type: Array, default: () => [] },
})
const emit = defineEmits(['close'])
const panel = ref(null)
const okBtn = ref(null)
let lastActive = null

function close() { emit('close') }
function onKey(e) {
  if (e.key === 'Escape') { e.preventDefault(); close() }
}
watch(() => props.open, async (v) => {
  if (v) {
    lastActive = document.activeElement
    document.body.style.overflow = 'hidden'
    document.addEventListener('keydown', onKey)
    await nextTick()
    if (okBtn.value) okBtn.value.focus()
  } else {
    document.body.style.overflow = ''
    document.removeEventListener('keydown', onKey)
    if (lastActive && lastActive.focus) lastActive.focus()
    lastActive = null
  }
})
onUnmounted(() => {
  document.removeEventListener('keydown', onKey)
  document.body.style.overflow = ''
})
</script>

<style scoped>
.wn-backdrop {
  position: fixed;
  inset: 0;
  z-index: 1080;
  background: rgba(4, 6, 10, 0.62);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
}
.wn-dialog {
  width: min(560px, 100%);
  max-height: 86vh;
  display: flex;
  flex-direction: column;
  background: var(--bg-card);
  border: 1px solid var(--border-strong);
  border-radius: 16px;
  box-shadow: var(--shadow-pop);
  overflow: hidden;
}
.wn-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 16px 18px 12px;
  border-bottom: 1px solid var(--border-faint);
}
.wn-eyebrow { display: block; font-size: 10px; letter-spacing: 0.14em; color: var(--fg-faint); }
.wn-head h2 { margin: 3px 0 0; font-size: 16px; font-weight: 650; color: var(--fg); }
.wn-x {
  border: 1px solid transparent;
  background: transparent;
  color: var(--fg-dim);
  padding: 5px;
  border-radius: 8px;
  cursor: pointer;
}
.wn-x:hover { color: var(--fg); border-color: var(--border); }
.wn-body { padding: 14px 18px; overflow-y: auto; }
.wn-ver { font-size: 12px; color: var(--fg-dim); margin-bottom: 10px; }
.wn-ver b { color: var(--accent); }
.wn-list { margin: 0 0 12px; padding-left: 18px; color: var(--fg-muted); font-size: 12.5px; line-height: 1.85; }
.wn-list li { margin-bottom: 5px; }
.wn-note { margin: 0; font-size: 11px; color: var(--fg-faint); }
.wn-actions {
  display: flex;
  justify-content: flex-end;
  padding: 12px 18px 16px;
  border-top: 1px solid var(--border-faint);
}
.wn-btn {
  padding: 7px 16px;
  border-radius: 8px;
  border: 1px solid var(--border-strong);
  background: var(--bg-elev);
  color: var(--fg);
  font-size: 12px;
  cursor: pointer;
}
.wn-btn.primary { background: var(--accent); border-color: var(--accent); color: var(--on-accent); font-weight: 600; }
.wn-btn.primary:hover { background: var(--accent-hover); color: var(--on-accent); }
</style>
