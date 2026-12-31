<template>
  <div class="page help">
    <PageHeader icon="info" eyebrow="System · 帮助"
                title="帮助与反馈"
                subtitle="第一次使用、常见失败处理，以及把问题反馈给我们。">
      <template #meta>
        <button type="button" class="hp-btn primary" title="重新运行新手引导"
                @click="rerunOnboarding">
          {{ busy ? '准备中…' : '重跑引导' }}</button>
        <button type="button" class="hp-btn" title="反馈问题 / 提建议"
                @click="openFeedback">反馈建议</button>
      </template>
    </PageHeader>

    <section class="panel hp-panel">
      <div class="panel-head">
        <div class="ph-l"><span class="panel-title">三步开始使用</span></div>
      </div>
      <div class="panel-body">
        <div class="hp-step">
          <span class="hp-no">1</span>
          <div>
            <b>准备好一个 AI 应用</b>
            <p>
              安装并打开任一已支持的 AI 应用（WorkBuddy、CodeBuddy、Trae CN、千问办公、豆包等），在应用里登录自己的账号。
              BotCabin 不代你登录，也不保存密码。
            </p>
            <router-link to="/agents" class="hp-link">去执行体页查看与扫描 →</router-link>
          </div>
        </div>
        <div class="hp-step">
          <span class="hp-no">2</span>
          <div>
            <b>在 BotCabin 里确认它已启用</b>
            <p>
              执行体页会显示每个应用的运行状态。打开要用的应用并勾选「参与路由」即可。
            </p>
          </div>
        </div>
        <div class="hp-step">
          <span class="hp-no">3</span>
          <div>
            <b>回首页发第一个任务</b>
            <p>
              在首页输入框描述任务，Enter 发送；可用 <code>@</code> 指定执行体，并在输入框里选模型、推理档、技能或附件。
              结果会出现在任务中心和首页「最近结果」。
            </p>
            <router-link to="/home" class="hp-link">去首页发任务 →</router-link>
          </div>
        </div>
      </div>
    </section>

    <section id="input-keys" class="panel hp-panel" :class="{ 'is-hit': keysHit }"
             aria-label="输入语法与快捷键">
      <div class="panel-head">
        <div class="ph-l"><span class="panel-title">输入语法与快捷键</span></div>
      </div>
      <div class="panel-body hp-keys">
        <div class="hp-key-row">
          <span class="hp-kbd">Ctrl K</span>
          <div>
            <b>全局搜索与命令</b>
            <p>按 <span class="hp-kbd">Ctrl</span> + <span class="hp-kbd">K</span>（macOS 为 <span class="hp-kbd">⌘</span> + <span class="hp-kbd">K</span>）或点侧栏「搜索」，
              快速搜索页面、任务、执行体、模板与最近计划；<span class="hp-kbd">↑</span><span class="hp-kbd">↓</span> 选择，
              <span class="hp-kbd">Enter</span> 打开，<span class="hp-kbd">Esc</span> 关闭。</p>
          </div>
        </div>
        <div class="hp-key-row">
          <span class="hp-kbd">@</span>
          <div>
            <b>指定执行体</b>
            <p>在输入框任意位置输入 <code>@</code>（或全角 <code>＠</code>），弹出已安装/支持的执行体列表；继续输入可按中文名或英文名筛选，
              <span class="hp-kbd">↑</span><span class="hp-kbd">↓</span> 选择，<span class="hp-kbd">Enter</span> 或点击选定。
              列表会显示在线/离线状态并把最近用过的执行体置顶。首页/新建任务里选定后，本单直接交给该执行体；任务跟进里选别的执行体会先确认，再把任务上下文交给它接力。</p>
          </div>
        </div>
        <div class="hp-key-row">
          <span class="hp-kbd">/</span>
          <div>
            <b>命令与技能</b>
            <p>在输入框行首输入 <code>/</code>，列出本地命令与当前执行体的技能；同样可用
              <span class="hp-kbd">↑</span><span class="hp-kbd">↓</span> 选择和 <span class="hp-kbd">Enter</span> 执行或选中。</p>
          </div>
        </div>
        <div class="hp-key-row">
          <span class="hp-kbd">Enter</span>
          <div>
            <b>发送 / 换行 / 关闭浮层</b>
            <p><span class="hp-kbd">Enter</span> 发送；<span class="hp-kbd">Shift</span> + <span class="hp-kbd">Enter</span> 换行；
              <span class="hp-kbd">Esc</span> 关闭弹出的候选列表或参数浮层。</p>
          </div>
        </div>
        <div class="hp-key-row">
          <span class="hp-kbd">j / k</span>
          <div>
            <b>任务中心键盘浏览</b>
            <p>在任务中心（非输入框状态）按 <span class="hp-kbd">j</span> / <span class="hp-kbd">k</span> 逐条选择任务，
              <span class="hp-kbd">Enter</span> 打开对话详情；搜索框等输入区域不会拦截按键。</p>
          </div>
        </div>
        <div class="hp-key-row">
          <span class="hp-kbd">?</span>
          <div>
            <b>打开语法与快捷键帮助</b>
            <p>不在输入框、没有打开弹窗时按 <span class="hp-kbd">?</span>，直接跳到本页的「输入语法与快捷键」；
              也可以点输入框底部的「快捷键 ?」链接。</p>
          </div>
        </div>
        <div class="hp-key-row">
          <span class="hp-kbd">＋</span>
          <div>
            <b>附件</b>
            <p>点「＋ 附件」、把文件拖进输入框，或直接粘贴截图/图片；支持的附件类型以「执行体」页显示的能力为准。</p>
          </div>
        </div>
        <div class="hp-key-row">
          <span class="hp-kbd">⇄</span>
          <div>
            <b>多执行体：复核 / 接力 / 对比（任务跟进页）</b>
            <p>打开已完成的任务，点输入框上方的「＋ 多执行体」，选一个其他执行体：
              <strong>复核</strong>让它只读检查当前结果是否满足原任务；
              <strong>接力</strong>把当前任务上下文交给它继续；<strong>对比</strong>让两个执行体各答一次，再点「采用此答」选定结论。
              当前任务就是作者，所选执行体就是复核者，不需要先配置角色。</p>
          </div>
        </div>
      </div>
    </section>

    <section class="panel hp-panel">
      <div class="panel-head">
        <div class="ph-l"><span class="panel-title">常见失败处理</span></div>
      </div>
      <div class="panel-body">
        <details v-for="f in failures" :key="f.title" class="hp-faq">
          <summary>{{ f.title }}</summary>
          <div class="hp-faq-body">
            <p v-for="(line, i) in f.lines" :key="i">{{ line }}</p>
            <router-link v-if="f.to" :to="f.to" class="hp-link">{{ f.toText || '去查看 →' }}</router-link>
          </div>
        </details>
      </div>
    </section>

    <section class="panel hp-panel">
      <div class="panel-head">
        <div class="ph-l"><span class="panel-title">隐私与反馈</span></div>
      </div>
      <div class="panel-body hp-privacy">
        <p>
          BotCabin 在本机运行，扫描和任务默认只留在这台电脑。站内反馈不会自动上传：
          点「反馈建议」会生成一段<strong>已脱敏</strong>的诊断摘要（版本、系统、执行体名称、任务总数、错误码），由你自行提交。
        </p>
        <p>
          请不要在反馈里填写密码、任务内容或私人路径；清理数据或排查环境可到「设置 → 诊断」。
        </p>
        <div class="hp-actions">
          <button type="button" class="hp-btn primary" @click="openFeedback">反馈问题</button>
          <router-link to="/diag" class="hp-btn">去诊断页体检</router-link>
          <router-link to="/settings" class="hp-btn">去设置接入其它入口</router-link>
        </div>
      </div>
    </section>
  </div>
</template>

<script setup>
import { ref, nextTick, onMounted, onUnmounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import PageHeader from '../components/PageHeader.vue'
import { api } from '../api.js'
import { showError } from '../feedback.js'
import { explainError } from '../utils/errors.js'

const route = useRoute()
const router = useRouter()
const busy = ref(false)
const keysHit = ref(false)
let hitTimer = null
function scrollToKeys() {
  nextTick(() => {
    const el = document.getElementById('input-keys')
    if (!el) return
    try { el.scrollIntoView({ behavior: 'smooth', block: 'start' }) } catch { el.scrollIntoView() }
    keysHit.value = true
    if (hitTimer) clearTimeout(hitTimer)
    hitTimer = setTimeout(() => { keysHit.value = false }, 1800)
  })
}
function onFocusKeys() { scrollToKeys() }
onMounted(() => {
  window.addEventListener('bc-focus-keys', onFocusKeys)
  if (route.query.section === 'keys') scrollToKeys()
})
onUnmounted(() => {
  window.removeEventListener('bc-focus-keys', onFocusKeys)
  if (hitTimer) clearTimeout(hitTimer)
})
const failures = [
  {
    title: '任务提示需要登录，或执行体显示无响应',
    lines: [
      '先在电脑上打开对应的 AI 应用，确认已经登录且能正常对话，再回到「执行体」页刷新状态。',
      '如果应用被最小化或被其它窗口完全挡住，请切到前台稍等几秒；BotCabin 不会替你点击应用内的权限/登录弹窗。',
      '若任务卡提示权限被拦截：在应用里点「允许」后，再回任务卡点「重派」。',
    ],
    to: '/agents', toText: '去执行体页 →',
  },
  {
    title: '提示模型暂不可用 / 一直在排队',
    lines: [
      '这是客户端那边的模型或队列状态，不是任务内容出错。',
      '在任务卡上点「换个执行体继续」，可以把任务上下文交给另一个已启用的 AI 应用接着做；或者在输入框里换一个模型再重派。',
    ],
    to: '/tasks', toText: '去任务中心 →',
  },
  {
    title: '提示额度/积分不足',
    lines: [
      'BotCabin 不提供额度；每个 AI 应用使用你自己的账号。',
      '可以在对应应用里查看积分/套餐，或在 BotCabin 输入框里选择免费/低成本模型。付费额度耗尽时，BotCabin 会自动改用该执行体目录里的免费档（如果有），并在任务上记录模型降级；充值或签到后重试即可恢复。',
    ],
  },
  {
    title: '附件没有发出去，或档位没有生效',
    lines: [
      '附件是否支持、支持哪些类型，以及能切换哪些产品档位，取决于客户端。',
      '如果当前执行体不支持所选档位，BotCabin 会明确拒绝或提示，而不是悄悄换成默认档；可以换一个执行体或去掉不支持项后重试。',
    ],
    to: '/agents', toText: '查看各执行体能力 →',
  },
  {
    title: '软件更新 / 启动异常',
    lines: [
      '在「设置 → 软件更新」中检查更新；更新只从官网地址下载并校验完整性，替换失败会自动回滚旧版本。',
      'Windows 首次运行可能提示“未知发布者”，核对官网给出的校验值后选择仍要运行即可。',
      '若服务异常，到「诊断」页做一键体检并修复本地可修复项。',
    ],
    to: '/diag', toText: '去诊断页 →',
  },
]

async function rerunOnboarding() {
  if (busy.value) return
  busy.value = true
  try {
    const r = await api.onboardingUpdate({ action: 'reset' })
    if (r && r.ok === false) throw new Error(r.message || '无法重置引导')
    router.push('/welcome')
  } catch (e) {
    showError({ ...explainError(e, '重新运行引导失败'), retry: rerunOnboarding })
  } finally {
    busy.value = false
  }
}
function openFeedback() {
  window.dispatchEvent(new CustomEvent('bc-open-feedback'))
}
</script>

<style scoped>
.help { max-width: 860px; }
.hp-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  padding: 6px 11px;
  border-radius: 8px;
  border: 1px solid var(--border-strong);
  background: var(--bg-elev);
  color: var(--fg);
  font-size: 11.5px;
  cursor: pointer;
  text-decoration: none;
}
.hp-btn:hover { border-color: var(--accent); color: var(--accent); }
.hp-btn.primary { background: var(--accent); border-color: var(--accent); color: var(--on-accent); font-weight: 600; }
.hp-btn.primary:hover { background: var(--accent-hover); color: var(--on-accent); }
.hp-panel { margin-bottom: 14px; transition: border-color .2s, box-shadow .2s; }
.hp-panel.is-hit {
  border-color: var(--accent-line);
}
.hp-step { display: flex; gap: 11px; padding: 10px 0; border-bottom: 1px solid var(--border-faint); }
.hp-step:last-child { border-bottom: 0; padding-bottom: 0; }
.hp-no {
  flex: none; width: 22px; height: 22px; border-radius: 50%;
  display: grid; place-items: center;
  background: var(--accent-soft); color: var(--accent);
  border: 1px solid var(--accent-line); font-size: 11px; font-weight: 600;
}
.hp-step b { font-size: 12.5px; color: var(--fg); }
.hp-step p { margin: 4px 0 5px; font-size: 11.5px; line-height: 1.75; color: var(--fg-dim); }
.hp-link { color: var(--accent); font-size: 11.5px; text-decoration: none; }
.hp-link:hover { text-decoration: underline; }
.hp-faq {
  border: 1px solid var(--border-faint);
  border-radius: 9px;
  background: var(--bg-elev);
  padding: 8px 11px;
  margin-bottom: 7px;
}
.hp-faq summary { cursor: pointer; font-size: 12px; color: var(--fg); font-weight: 550; }
.hp-faq-body { margin-top: 7px; }
.hp-faq-body p { margin: 0 0 5px; font-size: 11.5px; line-height: 1.75; color: var(--fg-dim); }
.hp-privacy p { margin: 0 0 8px; font-size: 11.5px; line-height: 1.8; color: var(--fg-dim); }
.hp-privacy strong { color: var(--fg-muted); font-weight: 600; }
.hp-actions { display: flex; gap: 8px; flex-wrap: wrap; margin-top: 4px; }
.hp-key-row {
  display: flex; gap: 11px; align-items: flex-start;
  padding: 9px 0; border-bottom: 1px solid var(--border-faint);
}
.hp-key-row:last-child { border-bottom: 0; padding-bottom: 0; }
.hp-key-row > .hp-kbd:first-child { flex: none; min-width: 48px; text-align: center; }
.hp-key-row b { font-size: 12.5px; color: var(--fg); }
.hp-key-row p { margin: 4px 0 0; font-size: 11.5px; line-height: 1.8; color: var(--fg-dim); }
.hp-kbd {
  display: inline-block; padding: 1px 6px; margin: 0 1px;
  border: 1px solid var(--border); border-radius: 5px;
  background: var(--bg-elev); color: var(--fg-muted);
  font-family: var(--mono, ui-monospace, Consolas, monospace);
  font-size: 10.5px; line-height: 1.6; vertical-align: 1px;
}
.hp-key-row code {
  font-family: var(--mono, ui-monospace, Consolas, monospace);
  font-size: 11px; color: var(--accent);
  background: var(--accent-fill, var(--bg-elev));
  padding: 0 4px; border-radius: 4px;
}
</style>
