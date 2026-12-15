import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import tailwindcss from '@tailwindcss/vite'

// base=/console/:生产构建由桥(8877)托管在 /console/ 路径下
export default defineConfig({
  plugins: [vue(), tailwindcss()],
  base: '/console/',
  server: {
    port: 5173,
    proxy: {
      // 开发期直连本地桥 API
      '/api': 'http://127.0.0.1:8877'
    }
  },
  build: {
    outDir: 'dist',
    chunkSizeWarningLimit: 1200
  }
})
