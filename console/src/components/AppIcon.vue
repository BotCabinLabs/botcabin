<template>
  <svg
    class="ico"
    :width="size"
    :height="size"
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    :stroke-width="strokeWidth"
    stroke-linecap="round"
    stroke-linejoin="round"
    aria-hidden="true"
    v-html="markup"
  />
</template>

<script setup>
import { computed } from 'vue'

const props = defineProps({
  name: { type: String, default: 'dot' },
  size: { type: [Number, String], default: 16 },
  strokeWidth: { type: [Number, String], default: 1.6 }
})

// 统一线性图标集(24×24 网格,1.6 描边),避免各页面混用 emoji
const ICONS = {
  home:
    '<path d="M3.4 10.7 12 3.9l8.6 6.8"/><path d="M5.7 9.6v10.3h12.6V9.6"/><path d="M9.9 19.9v-5.4h4.2v5.4"/>',
  tasks:
    '<rect x="3.6" y="4.4" width="16.8" height="15.2" rx="2.6"/><path d="m7.6 9.6 1.4 1.4 2.4-2.4"/><path d="m7.6 15.2 1.4 1.4 2.4-2.4"/><path d="M13.9 10.3h3.3M13.9 15.9h3.3"/>',
  bot:
    '<rect x="4.2" y="7.6" width="15.6" height="10.8" rx="3"/><path d="M12 3.6v4"/><circle cx="9.1" cy="12.4" r="1.1" fill="currentColor" stroke="none"/><circle cx="14.9" cy="12.4" r="1.1" fill="currentColor" stroke="none"/><path d="M9.8 15.6h4.4"/><path d="M2.4 11.4v3.2M21.6 11.4v3.2"/>',
  chart:
    '<path d="M4.2 4.2v15.6h15.6"/><path d="m7.4 15.4 3.2-4.2 2.8 2.4 3.8-5"/><circle cx="7.4" cy="15.4" r="1" fill="currentColor" stroke="none"/><circle cx="10.6" cy="11.2" r="1" fill="currentColor" stroke="none"/><circle cx="13.4" cy="13.6" r="1" fill="currentColor" stroke="none"/><circle cx="17.2" cy="8.6" r="1" fill="currentColor" stroke="none"/>',
  grid:
    '<rect x="3.8" y="3.8" width="7" height="7" rx="2"/><rect x="13.2" y="3.8" width="7" height="7" rx="2"/><rect x="3.8" y="13.2" width="7" height="7" rx="2"/><path d="M16.7 13.4v6.4M13.5 16.6h6.4"/>',
  sliders:
    '<path d="M3.6 7.6h3.8M11.6 7.6h8.8"/><path d="M3.6 16.4h8.8M16.6 16.4h3.8"/><circle cx="9.5" cy="7.6" r="2.1"/><circle cx="14.5" cy="16.4" r="2.1"/>',
  pulse:
    '<path d="M2.6 12.4h3.6l2.1-5.6 3.3 10.8 2.3-6.6 1.4 1.4h6.1"/>',
  check:
    '<circle cx="12" cy="12" r="8.2"/><path d="m8.3 12.1 2.6 2.6 4.9-5.3"/>',
  alert:
    '<path d="M12 3.2 21 19.2H3L12 3.2Z"/><path d="M12 9.2v4.4"/><circle cx="12" cy="16.6" r=".9" fill="currentColor" stroke="none"/>',
  info:
    '<circle cx="12" cy="12" r="8.4"/><path d="M12 10.8v5.4"/><circle cx="12" cy="7.8" r=".9" fill="currentColor" stroke="none"/>',
  close:
    '<path d="m6.4 6.4 11.2 11.2M17.6 6.4 6.4 17.6"/>',
  copy:
    '<rect x="8.4" y="8.4" width="11.2" height="11.2" rx="2"/><path d="M15.6 8.4V6.8a2 2 0 0 0-2-2H6.8a2 2 0 0 0-2 2v6.8a2 2 0 0 0 2 2h1.6"/>',
  play:
    '<path d="M8.4 5.6v12.8L19 12 8.4 5.6Z"/>',
  stop:
    '<rect x="6.4" y="6.4" width="11.2" height="11.2" rx="1.6"/>',
  pause:
    '<path d="M8.4 5.6v12.8M15.6 5.6v12.8"/>',
  spark:
    '<path d="M12 3.2 13.7 8.3 18.8 10 13.7 11.7 12 16.8 10.3 11.7 5.2 10 10.3 8.3 12 3.2Z"/><path d="m18.4 15.4.7 1.9 1.9.7-1.9.7-.7 1.9-.7-1.9-1.9-.7 1.9-.7.7-1.9Z"/>',
  coins:
    '<ellipse cx="12" cy="6.6" rx="7" ry="2.9"/><path d="M5 6.6v4.9c0 1.6 3.1 2.9 7 2.9s7-1.3 7-2.9V6.6"/><path d="M5 11.5v4.9c0 1.6 3.1 2.9 7 2.9s7-1.3 7-2.9v-4.9"/>',
  arrow:
    '<path d="M4.8 12h13.4"/><path d="m12.6 6.2 5.6 5.8-5.6 5.8"/>',
  plus: '<path d="M12 5.2v13.6M5.2 12h13.6"/>',
  search:
    '<circle cx="10.8" cy="10.8" r="6.2"/><path d="m15.4 15.4 4.2 4.2"/>',
  clock: '<circle cx="12" cy="12" r="8.2"/><path d="M12 7.6V12l3 1.8"/>',
  dot: '<circle cx="12" cy="12" r="3.2" fill="currentColor" stroke="none"/>',
  bolt:
    '<path d="M13.2 3.2 5.4 13.6h5.4l-1.6 7.2 7.8-10.4h-5.4l1.6-7.2Z"/>',
  file:
    '<path d="M6.4 3.4h7.2l4 4v13.2H6.4a1.4 1.4 0 0 1-1.4-1.4V4.8a1.4 1.4 0 0 1 1.4-1.4Z"/><path d="M13.4 3.6v4.2h4"/>',
  cpu:
    '<rect x="6.6" y="6.6" width="10.8" height="10.8" rx="2"/><rect x="9.6" y="9.6" width="4.8" height="4.8" rx="1"/><path d="M9.6 2.8v3.8M14.4 2.8v3.8M9.6 17.4v3.8M14.4 17.4v3.8M2.8 9.6h3.8M2.8 14.4h3.8M17.4 9.6h3.8M17.4 14.4h3.8"/>',
  globe:
    '<circle cx="12" cy="12" r="8.4"/><path d="M3.6 12h16.8"/><path d="M12 3.6c2.6 2.2 3.9 5.1 3.9 8.4s-1.3 6.2-3.9 8.4c-2.6-2.2-3.9-5.1-3.9-8.4s1.3-6.2 3.9-8.4Z"/>',
  folder:
    '<path d="M3.8 6.4a1.6 1.6 0 0 1 1.6-1.6h3.8l2 2.4h7.2a1.6 1.6 0 0 1 1.6 1.6v9a1.6 1.6 0 0 1-1.6 1.6H5.4a1.6 1.6 0 0 1-1.6-1.6V6.4Z"/>',
  refresh:
    '<path d="M20 12a8 8 0 1 1-2.3-5.6"/><path d="M20 3.6v4.2h-4.2"/>',
  chevron: '<path d="m9.4 6 6 6-6 6"/>',
  shield:
    '<path d="M12 3.4 19 6v6c0 4.6-3 7.7-7 9-4-1.3-7-4.4-7-9V6l7-2.6Z"/><path d="m9.4 11.9 1.8 1.8 3.4-3.6"/>',
  music:
    '<path d="M9.2 18.2V6.8l9.4-2.4v11.2"/><circle cx="6.8" cy="18.2" r="2.4"/><circle cx="16.2" cy="15.6" r="2.4"/>',
  sun:
    '<circle cx="12" cy="12" r="4.2"/><path d="M12 2.8v2.4M12 18.8v2.4M2.8 12h2.4M18.8 12h2.4M5.2 5.2l1.7 1.7M17.1 17.1l1.7 1.7M18.8 5.2l-1.7 1.7M6.9 17.1l-1.7 1.7"/>',
  moon:
    '<path d="M20.4 13.8A8.4 8.4 0 0 1 10.2 3.6a8.4 8.4 0 1 0 10.2 10.2Z"/>',
  // 决策记忆(分叉: 一条路分成两条)
  branch:
    '<circle cx="6" cy="5" r="1.8"/><circle cx="6" cy="19" r="1.8"/><circle cx="18" cy="12" r="1.8"/><path d="M6 6.8v10.4M7.8 5.6c4.2 1 5.4 4.6 8.4 5.6M7.8 18.4c4.2-1 5.4-4.6 8.4-5.6"/>',
  // 帮助(摊开的书)
  book:
    '<path d="M12 6.2C10.6 4.9 8.6 4.2 5.6 4.2H4v13h1.6c3 0 5 .7 6.4 2 1.4-1.3 3.4-2 6.4-2H20v-13h-1.6c-3 0-5 .7-6.4 2Z"/><path d="M12 6.2v13"/>'
}

const markup = computed(() => ICONS[props.name] || ICONS.dot)
</script>

<style scoped>
.ico {
  display: block;
  flex: none;
}
</style>
