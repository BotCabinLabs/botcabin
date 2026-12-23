import { createRouter, createWebHashHistory } from 'vue-router'
import { brand } from './brand.js'

// 管理台 7 页(ROADMAP:CONSOLE-UI-PRODUCT-PLAN §二)
const routes = [
  { path: '/', redirect: '/home' },
  { path: '/home', name: 'home', component: () => import('./pages/Home.vue'), meta: { title: '首页' } },
  // 2026-12-14: 派发只有一个界面(首页主输入框); 旧链接一律回首页
  { path: '/new', redirect: '/home' },
  { path: '/tasks', name: 'tasks', component: () => import('./pages/Tasks.vue'), meta: { title: '任务中心' } },
  // 单任务聚焦线程(2026-12-17 v1): 首页/新建任务提交后自动进入; 左侧任务侧栏可切换并行任务
  { path: '/tasks/:id', name: 'task-focus', component: () => import('./pages/TaskFocus.vue'), meta: { title: '任务跟进' } },
  // 决策记忆(2026-12-14): 待选择/待确认的处置账本 + 学到的选择偏好
  { path: '/decisions', name: 'decisions', component: () => import('./pages/Decisions.vue'), meta: { title: '决策记忆' } },
  { path: '/agents', name: 'agents', component: () => import('./pages/Agents.vue'), meta: { title: '执行体' } },
  { path: '/usage', name: 'usage', component: () => import('./pages/Usage.vue'), meta: { title: '会话与用量' } },
  // 高级接入: 仅处理支持表未识别的 AI 应用模板扫描/导入; 不再是主导航栏目
  { path: '/plugins', name: 'plugins', component: () => import('./pages/Plugins.vue'), meta: { title: '高级接入' } },
  { path: '/settings', name: 'settings', component: () => import('./pages/Settings.vue'), meta: { title: '设置' } },
  { path: '/diag', name: 'diag', component: () => import('./pages/Diag.vue'), meta: { title: '诊断' } },
  // beta.2: 首次启动引导 + 帮助/反馈
  { path: '/welcome', name: 'welcome', component: () => import('./pages/Welcome.vue'), meta: { title: '新手引导' } },
  { path: '/help', name: 'help', component: () => import('./pages/Help.vue'), meta: { title: '帮助与反馈' } }
]

const router = createRouter({
  history: createWebHashHistory(),
  routes
})

router.afterEach(to => {
  // 品牌名单一来源(scripts/brand.py → /api/brand), 不再写死在标题里
  document.title = (to.meta.title ? to.meta.title + ' · ' : '') + brand.name
})

export default router
