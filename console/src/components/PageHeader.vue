<template>
  <header class="page-head">
    <div class="head-main">
      <div class="eyebrow">
        <span v-if="icon" class="eb-ic"><AppIcon :name="icon" :size="12" /></span>
        <span class="eb-lat">{{ parts[0] }}</span>
        <template v-if="parts[1]">
          <span class="eb-dot">·</span>
          <span class="eb-cjk">{{ parts[1] }}</span>
        </template>
      </div>
      <h1>{{ title }}</h1>
      <p v-if="subtitle" class="page-sub">{{ subtitle }}</p>
    </div>
    <div v-if="$slots.meta" class="head-meta">
      <slot name="meta" />
    </div>
  </header>
</template>

<script setup>
import { computed } from 'vue'
import AppIcon from './AppIcon.vue'

// 页面头部只负责标题 + 说明 + 右侧操作;
// 时钟与服务状态统一收到 App 顶部工具条,避免两处重复。
// v2(2026-12-05): 眉标前置图标瓦片(竞品页面头通用元素)。
const props = defineProps({
  eyebrow: { type: String, default: 'CONSOLE' },
  title: { type: String, required: true },
  subtitle: { type: String, default: '' },
  icon: { type: String, default: '' }
})

// 眉标拆成「英文微大写 + 中文短标签」两段,中文不再套用大写宽字距
const parts = computed(() =>
  props.eyebrow.split('·').map(s => s.trim()).filter(Boolean)
)
</script>

<style scoped>
.eb-ic {
  display: inline-flex;
  align-items: center;
  color: var(--accent);
  opacity: 0.95;
}
@media (max-width: 720px) {
  .page-head {
    flex-direction: column;
    align-items: flex-start;
    gap: 10px;
  }
  .head-meta {
    justify-content: flex-start;
  }
}
</style>
