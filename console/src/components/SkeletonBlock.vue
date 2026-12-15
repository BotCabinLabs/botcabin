<template>
  <div class="sk-block" aria-busy="true" aria-label="加载中">
    <div v-for="i in rows" :key="i" class="sk-row">
      <span class="sk" :style="{ width: widths[(i - 1) % widths.length] }"></span>
      <span class="sk sk-tail"></span>
    </div>
  </div>
</template>

<script setup>
defineProps({
  rows: { type: Number, default: 5 },
})

const widths = ['62%', '78%', '54%', '70%', '46%']
</script>

<style scoped>
.sk-block {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.sk-row {
  height: auto;
  gap: 12px;
}
.sk-tail {
  width: 22%;
  opacity: 0.6;
}
</style>
