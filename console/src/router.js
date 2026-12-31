import { createRouter, createWebHashHistory } from 'vue-router'
import { brand } from './brand.js'

// 管理台 7 页(ROADMAP:CONSOLE-UI-PRODUCT-PLAN §二)
const routes = [
  { path: '/', redirect: '/home' },
  { path: '/home', name: 'home', component: () => import('./pages/Home.vue'), meta: { title: '首页' } },
  // 2026-12-14: 派发只有一个界面(首页主输入框); 旧链接一律回首页
  { path: '/new', redirect: '/home' },
  { path: '/tasks', name: 'tasks', component: () => import('./pages/Tasks.vue'), meta: { title: '任务中心' } },
  // beta.5 Needs-You 中心并入任务中心「需要你」标签；旧链接重定向
  { path: '/needs', redirect: { path: '/tasks', query: { tab: 'action' } } },
  // 2026-12-28 自动化中心：定时续跑/每日签到/任务计划/流水线/周期任务统一入口
  { path: '/automations', name: 'automations', component: () => import('./pages/Automations.vue'), meta: { title: '自动化' } },
  // 模板库并入自动化页内视图；旧链接重定向
  { path: '/templates', redirect: { path: '/automations', query: { view: 'templates' } } },
  // 单任务聚焦线程(2026-12-17 v1): 首页/新建任务提交后自动进入; 左侧任务侧栏可切换并行任务
  { path: '/tasks/:id', name: 'task-focus', component: () => import('./pages/TaskFocus.vue'), meta: { title: '任务跟进' } },
  // 决策记忆并入记忆页内视图；旧链接重定向
  { path: '/decisions', redirect: { path: '/memory', query: { view: 'decisions' } } },
  { path: '/memory', name: 'memory', component: () => import('./pages/Memory.vue'), meta: { title: '记忆' } },
  { path: '/agents', name: 'agents', component: () => import('./pages/Agents.vue'), meta: { title: '执行体' } },
  { path: '/usage', name: 'usage', component: () => import('./pages/Usage.vue'), meta: { title: '用量' } },
  // 高级接入: 仅处理支持表未识别的 AI 应用模板扫描/导入; 不再是主导航栏目
  { path: '/plugins', name: 'plugins', component: () => import('./pages/Plugins.vue'), meta: { title: '高级接入' } },
  { path: '/settings', name: 'settings', component: () => import('./pages/Settings.vue'), meta: { title: '设置' } },
  // 诊断并入设置页内视图；旧链接重定向
  { path: '/diag', redirect: { path: '/settings', query: { view: 'diag' } } },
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
