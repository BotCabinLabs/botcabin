<template>
  <header class="page-head">
    <div class="head-main">
      <h1>{{ title }}</h1>
      <p v-if="subtitle" class="page-sub">{{ subtitle }}</p>
    </div>
    <div v-if="$slots.meta" class="head-meta">
      <slot name="meta" />
    </div>
  </header>
</template>

<script setup>
// 各页面仍传入 icon/eyebrow props 以保持兼容；视觉上不再渲染英文微标签，
// 标题区只保留标题 + 说明 + 右侧操作。
defineProps({
  eyebrow: { type: String, default: '' },
  title: { type: String, required: true },
  subtitle: { type: String, default: '' },
  icon: { type: String, default: '' }
})
</script>

<style scoped>
@media (max-width: 720px) {
  .page-head {
    flex-direction: column;
    align-items: flex-start;
    gap: 8px;
  }
  .head-meta {
    justify-content: flex-start;
  }
}
</style>
