// beta.4 M5: 全局概览单一数据源。
// App 负责唯一一轮轮询（任务/需处理/执行体/用量/决策），Home 只读这份响应式状态，
// 避免首页和壳层各拉一份 /api/tasks、/api/attention 造成重复请求与状态不一致。
import { reactive } from 'vue'

export const overview = reactive({
  tasks: [],
  tasksReady: false,
  needs: [],
  digest: {},
  agents: [],
  attention: [],
  usage: {},
  stats: {},
  decisions: {},
  onboarding: null,
  online: false
})

export function requestOverviewRefresh() {
  try {
    window.dispatchEvent(new CustomEvent('bc-overview-refresh'))
  } catch { /* 非浏览器环境 */ }
}
