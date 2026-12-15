import { createApp } from 'vue'
import './style.css'
import App from './App.vue'
import router from './router.js'

// 主题首帧无闪: 挂载前就定 data-theme(localStorage > 系统偏好)
try {
  const saved = localStorage.getItem('xzb-theme')
  const sysDark = !window.matchMedia
    || window.matchMedia('(prefers-color-scheme: dark)').matches
  document.documentElement.dataset.theme =
    saved || (sysDark ? 'dark' : 'light')
} catch { /* 隐私模式等, 保持默认深色 */ }

// 视觉层已完全自绘(无第三方组件库),Element Plus 依赖不再进入包体
createApp(App).use(router).mount('#app')
