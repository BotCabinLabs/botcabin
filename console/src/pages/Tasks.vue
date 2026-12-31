<template>
  <div class="page">
    <PageHeader icon="tasks" eyebrow="Operations · 任务" title="任务中心"
                subtitle="确认、查看进度，或重新处理失败任务。">
      <template #meta>
        <router-link to="/home" class="tc-hbtn">＋ 新建</router-link>
        <button type="button" @click="openPipelines" class="tc-hbtn">编排流水线</button>
        <button type="button" @click="planOpen = true" data-testid="task-plan-open"
                class="tc-hbtn primary">任务计划</button>
      </template>
    </PageHeader>
    <div class="tc-tabs">
      <button v-for="t in tabs" :key="t.key" @click="pickTab(t.key)"
              class="tc-tab" :class="{ on: cur === t.key }">
        {{ t.label }} <span>{{ counts[t.key] || 0 }}</span>
      </button>
      <button type="button" @click="load()" class="tc-tab tc-refresh">↻ 刷新</button>
    </div>
    <!-- 「需要你」并入任务中心：复用 Needs 视图（含执行体级阻塞与结构化 Ask），不再单独占侧栏 -->
    <Needs v-if="cur === 'action'" embedded />
    <template v-if="cur !== 'action'">
    <div class="tc-tools">
      <div class="tc-search">
        <input v-model="search" type="search"
               placeholder="搜索任务：标题 / 编号 / 执行体 / 模型 / 回复…"
               aria-describedby="tc-search-meta"
               aria-label="搜索任务" @keydown.esc="search = ''" />
        <button v-if="search" type="button" class="tc-search-x"
                aria-label="清空搜索" @click="search = ''">×</button>
      </div>
      <select v-model="wsFilter" class="ws-filter" data-testid="workspace-filter" aria-label="按工作区筛选">
        <option value="">全部工作区</option>
        <option v-for="w in workspaces" :key="w.id" :value="w.id">{{ w.name }}</option>
      </select>
      <span id="tc-search-meta" class="tc-search-meta">{{ search.trim()
        ? `当前页匹配 ${filtered.length} 条` : '' }}</span>
      <span class="tc-kb-hint">j / k 选择 · Enter 打开 · ? 快捷键</span>
    </div>


    <div v-if="loading" class="glass p-5"><SkeletonBlock :rows="5" /></div>
    <div v-else-if="error" class="glass p-5">
      <InlineNotice type="error" title="无法加载任务" :message="error"
                    action-text="重试" @action="load" />
    </div>
    <div v-else-if="!filtered.length" class="empty-state">
      <template v-if="!search.trim() && !tasks.length">
        <FirstTaskGuide :guidance="firstRunGuideData" class="ftg-empty" />
      </template>
      <template v-else>
        <b>{{ search.trim() ? `没有匹配「${search.trim()}」的任务` : emptyText[cur] }}</b>
        <p>{{ search.trim() ? '换个关键词，或清空搜索查看当前分类下的全部任务。' : emptyHint[cur] }}</p>
        <div class="empty-actions">
          <button v-if="search.trim()" class="empty-primary" @click="search = ''">清空搜索</button>
          <button v-else class="empty-primary" @click="focusComposer">发一个任务</button>
          <button v-if="cur !== 'done' && counts.done" class="empty-ghost"
                  @click="cur = 'done'">查看历史 {{ counts.done }}</button>
          <button v-if="cur !== 'running' && counts.running" class="empty-ghost"
                  @click="cur = 'running'">进行中 {{ counts.running }}</button>
        </div>
      </template>
    </div>
    <div v-else class="space-y-2">
      <div v-for="(t, i) in filtered" :key="t.task_id + t.ts"
           class="task-card glass" :class="{ 'kb-on': i === kbIndex }"
           :data-kb-idx="i"
           role="button" tabindex="0"
           :aria-expanded="!!convOpen[t.task_id]"
           @click="onCardClick(t, i)"
           @keydown.enter.self.prevent="openConv(t)"
           @keydown.space.self.prevent="openConv(t)">
        <!-- 头行: 状态胶囊 + 自动标题 + agent/时间 -->
        <div class="tc-head">
          <span class="st-pill" :class="'st-' + t.status">
            <i v-if="['running','dispatching'].includes(t.status)" class="st-dot"></i>
            {{ statusLabel(t.status) }}</span>
          <span class="tc-title" :title="maskPaths(t.prompt)">{{ taskTitle(t) }}</span>
          <!-- C2 内联审批: 仅 confirm 卡需要裁决; pending 为待领取/排队 -->
          <template v-if="t.status === 'confirm' && (t.lifecycle || 'open') !== 'closed'">
            <span class="tc-confirm-ops">
              <button @click.stop="doConfirm(t.task_id, true)" title="确认执行"
                      class="tc-act ok">✓ 执行</button>
              <button @click.stop="doConfirm(t.task_id, false)" title="拒绝关闭"
                      class="tc-act bad">✖ 拒绝</button>
            </span>
          </template>
          <span class="tc-meta">
            <span class="agent-chip2">{{ agentLabel(t.agent) }}</span>
            <span v-if="(t.meta && t.meta.workspace_id) || t.workspace_id"
                  class="effort-chip ws-chip">{{ wsNameOf((t.meta && t.meta.workspace_id) || t.workspace_id) }}</span>
            <span v-if="['running','dispatching'].includes(t.status) && t.phase"
                  class="phase-chip">{{ phaseLabel(t) }}</span>
            <span v-if="t.effort" class="effort-chip"
                  :title="'推理强度 ' + t.effort">{{ effortLabel(t.effort) }}</span>
            <!-- 实际生效的产品档位(2026-12-13): 这单用了哪一档, 悬停看完整说明 -->
            <span v-for="tg in (t.tiers || [])" :key="tg.kind" class="effort-chip tier-chip"
                  :title="tierTitle(tg)">
              {{ tierLabel(tg) }}
            </span>
            <span v-if="['running','dispatching'].includes(t.status)"
                  class="tc-elapsed" :title="'开单 ' + fmtClock(t.ts)">
              {{ liveElapsed(t.ts) }}</span>
            <span v-else>{{ fmtTs(t.ts) }}</span>
            <span v-if="t.lifecycle === 'closed'" class="effort-chip">已归档</span>
            <span v-if="t.version_untested" class="effort-chip"
                  :title="t.version_untested.note || '执行体版本未验证'">版本待验证</span>
            <span v-if="t.budget && (t.budget.max_turns || t.budget.max_credits != null)"
                  class="effort-chip" :title="budgetTitle(t)">预算 {{ budgetLabel(t) }}</span>
            <span v-if="t.schedule && t.schedule.enabled"
                  class="effort-chip" :title="scheduleTitle(t)">定时 {{ scheduleLabel(t) }}</span>
            <span v-if="t.forked_from" class="effort-chip"
                  :title="'来源任务 ' + t.forked_from.task_id + ' 第 ' + t.forked_from.turn + ' 轮'">
              分叉 · 第{{ t.forked_from.turn }}轮</span>
          </span>
        </div>
        <!-- 需处理提示(2026-12-14): 不只靠状态色, 卡上直接说清要用户做什么 -->
        <div v-if="needsAction(t)" class="tc-need" @click.stop>
          <span class="tc-need-badge">{{ needLabel(t) }}</span>
          <span class="tc-need-text" :title="maskPaths(needReason(t))">{{ maskPaths(needReason(t)) }}</span>
          <span class="tc-need-guide">{{ needGuide(t) }}</span>
          <div v-if="isUncertain(t)" class="tc-need-ops">
            <button type="button" class="tc-btn ok" :disabled="!!uncertainBusy[t.task_id]"
                    @click="doUncertain(t, 'accept')">✓ 按完成处理</button>
            <button type="button" class="tc-btn" :disabled="!!uncertainBusy[t.task_id]"
                    @click="doUncertain(t, 'recollect')">↻ 重新采集</button>
            <button type="button" class="tc-btn" :disabled="!!uncertainBusy[t.task_id]"
                    @click="doUncertain(t, 'retry')">↺ 重试</button>
          </div>
          <details v-if="isUncertain(t) && t.keep_partial" class="tc-partial"
                   @click.stop>
            <summary>已采集的部分正文（{{ t.keep_partial.length }} 字）</summary>
            <pre>{{ maskPaths(t.keep_partial) }}</pre>
          </details>
        </div>
        <!-- 等你选择: 选项直接列在卡上, 回复序号即可(2026-12-14) -->
        <div v-if="needsAction(t) && (t.fork_options || []).length"
             class="tc-opts" @click.stop>
          <span v-for="(o, i) in t.fork_options" :key="i" class="tc-opt">
            <b>{{ i + 1 }}</b>{{ maskPaths(o) }}
          </span>
        </div>
        <!-- 次要行: 最近回复预览(单行) / 错误码 + 人话指引 -->
        <div v-if="t.error_code" class="tc-sub">
          <span class="tc-err-code">{{ t.error_code }}<template v-if="t.error_label"> · {{ t.error_label }}</template></span>
          <span class="text-white/30">·</span>
          <span class="truncate" :title="maskPaths(t.error_hint || t.reply)">
            {{ maskPaths(t.error_hint) || maskPaths(t.reply).slice(0, 100) }}</span>
        </div>
        <div v-if="showFirstAid(t)" class="tc-aid" @click.stop>
          <FirstTaskGuide compact :task="t" :show-actions="!errorActions(t).length"
                          @action="(k, meta) => onFirstAidAction(t, k, meta)" />
        </div>
        <div v-if="!isUncertain(t) && errorActions(t).length" class="tc-need-ops" @click.stop>
          <button v-for="(act, ai) in errorActions(t)" :key="act.action + ai"
                  type="button" class="tc-btn" :class="{ ok: act.primary }"
                  @click="doErrorAction(t, act)">{{ act.label }}</button>
        </div>
        <div v-else-if="t.reply" class="tc-sub"
             @click.stop="expanded[t.task_id] = !expanded[t.task_id]">
          {{ maskPaths(t.reply).slice(0, 110) }}
          <span v-if="t.reply.length > 110 && !expanded[t.task_id]"
                class="tc-more">…</span>
        </div>
        <div v-if="t.reply_artifact || (t.reply_chars && t.reply_chars > (t.reply || '').length)"
             class="tc-sub tc-art-link" @click.stop>
          <router-link :to="'/tasks/' + t.task_id" class="tc-btn tf-link">
            查看完整结果（{{ t.reply_chars || '全文' }} 字）→
          </router-link>
        </div>
        <div v-if="t.route_reason" class="tc-sub tc-route" :title="maskPaths(t.route_reason)">
          <span>{{ maskPaths(t.route_reason) }}</span>
        </div>
        <!-- 次要行: task_id + 模型(最弱化) -->
        <div class="tc-id" :title="t.task_id">
          {{ t.task_id }}<span v-if="t.model"> · {{ t.model }}</span>
        </div>
        <!-- hover 操作(运行/暂停/重派) -->
        <div class="tc-ops">
          <button v-if="['running','dispatching'].includes(t.status)"
                  @click.stop="doControl(t.task_id, 'stop')"
                  class="tc-btn bad">■ 停止</button>
          <button v-if="['running','dispatching'].includes(t.status)"
                  @click.stop="doControl(t.task_id, 'pause')"
                  class="tc-btn">⏸ 暂停</button>
          <button v-if="t.status === 'paused'"
                  @click.stop="doControl(t.task_id, 'resume')"
                  class="tc-btn ok">▶ 继续</button>
          <button v-if="['failed','cancelled'].includes(t.status)"
                  @click.stop="doRedeliver(t)"
                  class="tc-btn">↻ 重派</button>
          <button v-if="(t.lifecycle || 'open') !== 'closed' && !['queued','dispatching','running'].includes(t.status)"
                  @click.stop="doArchive(t)"
                  class="tc-btn" :disabled="archBusy[t.task_id]">
            {{ archBusy[t.task_id] ? '归档中…' : '归档' }}</button>
        </div>
        <!-- 继续执行(2026-12-14): 未归档任务都可以继续; done/failed 也是同一任务追加回合 -->
        <div v-if="showContinue(t)" class="tc-follow" @click.stop>
          <input v-model="fuText[t.task_id]" type="text"
                 :aria-label="'继续任务：' + taskTitle(t)"
                 :placeholder="followPlaceholder(t)"
                 class="tc-follow-input"
                 @keyup.enter="doFollowUp(t.task_id)" />
          <button @click="doFollowUp(t.task_id)"
                  :disabled="!fuText[t.task_id]?.trim() || fuBusy[t.task_id]"
                  class="send-btn" style="padding: 5px 14px;">
            {{ fuBusy[t.task_id] ? '发送中…' : '继续' }}</button>
        </div>
        <!-- 换执行体接力: 会先把任务上下文发给目标执行体, 必须确认 -->
        <div v-if="canHandoff(t)" class="tc-handoff" @click.stop>
          <span class="tc-handoff-label">{{ handoffLabel(t) }}</span>
          <button v-for="a in handoffCandidates(t)" :key="a.name" type="button"
                  class="tc-btn" :disabled="hoBusy[t.task_id]"
                  @click="doHandoff(t, a.name)">
            {{ agentLabel(a.name) }}</button>
        </div>
        <!-- 展开的完整回复 -->
        <div v-if="expanded[t.task_id] && t.reply" class="tc-full"
             @click.stop>
          <div class="conv-md" v-html="renderMd(maskPaths(t.reply))"></div>
        </div>
        <!-- 任务过程工作区(参考 Manus/Devin 任务详情: 过程 stepper + 对话流) -->
        <div v-if="convOpen[t.task_id]" class="ws mt-3 rounded-xl
             bg-black/20 border border-white/10 p-4 space-y-4 max-h-[520px] overflow-y-auto"
             @click.stop>
          <div class="ws-head">
            <span class="ws-title">{{ taskTitle(t) }}</span>
            <span class="st-pill" :class="'st-' + t.status">{{ statusLabel(t.status) }}</span>
            <span v-if="['running','dispatching'].includes(t.status) && t.phase"
                  class="phase-chip">{{ phaseLabel(t) }}</span>
            <button type="button" class="ws-close" aria-label="关闭任务详情"
                    @click="convOpen[t.task_id] = false">✕</button>
            <router-link :to="`/tasks/${t.task_id}`" class="tc-btn tf-link"
                         title="打开任务跟进页（含任务侧栏切换）"
                         @click.stop>任务跟进 →</router-link>
            <button v-if="t.reply" type="button" class="tc-btn"
                    title="复制本任务最新回复"
                    @click.stop="doCopyReply(t)">
              {{ copiedId === t.task_id ? '已复制' : '复制回复' }}</button>
            <button v-if="(t.lifecycle || 'open') !== 'closed' && (t.turns || 1) >= 1"
                    type="button" class="tc-btn" :disabled="forkBusy[t.task_id]"
                    title="从当前轮复制出新的任务分支，原任务不受影响"
                    @click.stop="doFork(t, t.turns || 1)">
              {{ forkBusy[t.task_id] ? '分叉中…' : '从当前轮分叉' }}</button>
          </div>
          <!-- 对话记录(beta.2 Round1): 完整轮次气泡流, 替代只看最后一答的行内摘要 -->
          <div v-if="conversationOf(t).length" class="ws-conv">
            <div class="wc-head">
              对话记录 <span>{{ conversationOf(t).length }} 轮</span>
            </div>
            <div v-for="row in conversationOf(t)" :key="'conv-' + row.turn"
                 class="wc-turn">
              <div v-if="row.prompt" class="wc-bubble user">
                <div class="wc-role">你 · 第 {{ row.turn }} 轮</div>
                <div class="wc-text">{{ maskPaths(row.prompt) }}</div>
              </div>
              <div v-if="row.reply" class="wc-bubble ai">
                <div class="wc-role">
                  <span v-if="row.kind === 'compare'" class="effort-chip">对比轮</span>
                  {{ agentLabel(row.agent || t.active_agent || t.agent) }}<span
                    v-if="row.model"> · {{ row.model }}</span> · 第 {{ row.turn }} 轮
                </div>
                <div class="wc-text conv-md"
                     v-html="renderMd(maskPaths(row.reply))"></div>
              </div>
            </div>
          </div>
          <!-- 过程时间线(2026-12-14): 由后端事件驱动, 不再用"轮次>0"猜进度 -->
          <div class="ws-timeline">
            <div v-for="(ev, i) in (t.events || [])" :key="i"
                 class="tl-row" :class="'tl-' + (ev.kind || 'info')">
              <span class="tl-time mono">{{ fmtClock(ev.ts) }}</span>
              <span class="tl-rail"><i></i></span>
              <span class="tl-main">
                <b>{{ ev.label }}</b>
                <small v-if="ev.detail">{{ maskPaths(ev.detail) }}</small>
              </span>
            </div>
            <div v-if="!(t.events || []).length" class="tl-empty">
              旧任务没有过程事件；新任务会从受理开始逐条记录。
            </div>
          </div>
          <!-- 任务记忆(2026-12-14): 链路/会话/项目 memory.md/轮次/排队跟进 -->
          <div class="ws-memory">
            <div class="wm-head">任务记忆 <span>累积上下文</span></div>
            <div class="wm-grid">
              <div class="wm-cell">
                <span>任务链</span>
                <b :title="t.chain_id || ''">{{ chainLabel(t) }}</b>
              </div>
              <div class="wm-cell">
                <span>会话</span>
                <b :title="t.session_title || ''">{{ t.session_title || '尚未记录' }}</b>
              </div>
              <div class="wm-cell">
                <span>项目记忆</span>
                <b>{{ memoryLabel(t) }}</b>
              </div>
              <div class="wm-cell">
                <span>轮次 / 跟进</span>
                <b>{{ t.turns || 1 }} 轮 · {{ t.followups_queued || 0 }} 条排队</b>
              </div>
            </div>
            <div v-if="t.memory && t.memory.path" class="wm-path mono"
                 :title="t.memory.path">{{ maskPaths(t.memory.path) }}</div>
            <!-- 决策记录(2026-12-14): 这单经历过哪些待选择/待确认, 各自怎么处置 -->
            <div v-if="(t.decisions || []).length" class="wm-extra">
              <div v-for="(d, i) in t.decisions.slice(-5)" :key="i" class="wm-line">
                <span class="wm-dec" :class="'dec-' + d.decision">{{ d.decision_label }}</span>
                · {{ d.kind_label }} · {{ maskPaths(d.question).slice(0, 70) }}
                <small v-if="d.answer">{{ maskPaths(d.answer).slice(0, 60) }}</small>
              </div>
            </div>
            <div v-if="(t.follow_ups || []).length" class="wm-extra">
              <div v-for="(f, i) in t.follow_ups" :key="i" class="wm-line">
                ↳ 待续发：{{ maskPaths(f) }}
              </div>
            </div>
            <div v-if="(t.turns_detail || []).length" class="wm-extra">
              <div v-for="td in t.turns_detail.slice(-5)" :key="td.turn" class="wm-line">
                第 {{ td.turn }} 轮 · {{ td.seconds }}s · {{ maskPaths(td.reply).slice(0, 70) }}
                <button type="button" class="tc-btn plan-mini"
                        :disabled="forkBusy[t.task_id]"
                        title="从这一轮分叉出新任务"
                        @click.stop="doFork(t, td.turn)">从此轮分叉</button>
              </div>
            </div>
          </div>
          <!-- 持续执行(2026-12-15): 任务级预算 + 定时续跑 -->
          <div class="ws-plan">
            <div class="wm-head">持续执行 <span>预算 · 定时续跑</span></div>
            <div class="plan-row">
              <label>最大轮次
                <input type="number" min="1" v-model="budgetForms[t.task_id].max_turns"
                       placeholder="不限" class="plan-input" />
              </label>
              <label>积分上限
                <input type="number" min="0" step="0.1" v-model="budgetForms[t.task_id].max_credits"
                       placeholder="不限" class="plan-input" />
              </label>
              <button type="button" class="tc-btn" :disabled="planBusy[t.task_id]"
                      @click.stop="saveBudget(t)">保存预算</button>
              <span class="plan-meta">已用 {{ Number(t.credits_used || 0).toFixed(2) }} 积分 · {{ t.turns || 1 }} 轮</span>
              <span v-if="t.budget_blocked" class="plan-warn">{{ t.budget_blocked }}</span>
            </div>
            <div class="plan-row plan-nl-row">
              <input type="text" v-model="scheduleForms[t.task_id].natural"
                     aria-label="自然语言定时"
                     class="plan-input plan-text"
                     placeholder="一句话定时：每天 9:30 检查构建 / 每 2 小时 / 每周一 09:30"
                     @keyup.enter.stop="saveNaturalSchedule(t)" />
              <button type="button" class="tc-btn" :disabled="planBusy[t.task_id]"
                      @click.stop="saveNaturalSchedule(t)">设置定时</button>
            </div>
            <div class="plan-row">
              <label>每隔(分钟)
                <input type="number" min="1" v-model="scheduleForms[t.task_id].interval_min"
                       class="plan-input plan-num" />
              </label>
              <label>最多(次)
                <input type="number" min="1" v-model="scheduleForms[t.task_id].max_runs"
                       placeholder="不限" class="plan-input plan-num" />
              </label>
              <input type="text" v-model="scheduleForms[t.task_id].text"
                     aria-label="定时续跑指令"
                     class="plan-input plan-text" placeholder="续跑指令" />
              <button type="button" class="tc-btn" :disabled="planBusy[t.task_id]"
                      @click.stop="saveSchedule(t, true)">
                {{ (t.schedule && t.schedule.enabled) ? '更新计划' : '启用定时续跑' }}</button>
              <button v-if="t.schedule && t.schedule.enabled" type="button"
                      class="tc-btn" :disabled="planBusy[t.task_id]"
                      @click.stop="saveSchedule(t, false)">暂停计划</button>
              <span v-if="t.schedule && t.schedule.runs" class="plan-meta">
                已续跑 {{ t.schedule.runs }}{{ t.schedule.max_runs ? '/' + t.schedule.max_runs : '' }} 次
              </span>
            </div>
          </div>
          <!-- 对话流 -->
          <div class="ws-chat">
            <div class="flex justify-end">
              <div class="ws-user-msg">{{ maskPaths(t.prompt) || '(无文本)' }}</div>
            </div>
            <div class="flex justify-start">
              <div v-if="t.reply" class="max-w-[85%] px-3 py-2 rounded-2xl rounded-bl-sm
                          bg-white/5 border border-white/10 text-sm text-white/75
                          conv-md" v-html="renderMd(maskPaths(t.reply))"></div>
              <div v-else class="px-3 py-2 text-xs text-white/30">
                {{ ['done'].includes(t.status) ? '(无回复文本)'
                  : ['failed', 'cancelled', 'paused', 'awaiting_input'].includes(t.status)
                    ? '(本轮未产生正文)' : '执行中…' }}
              </div>
            </div>
            <div v-if="t.follow_ups_queued" class="tc-queued-note">
              ↳ {{ t.follow_ups_queued }} 条跟进指令排队中,将自动续发
            </div>
          </div>
        </div>
      </div>
    </div>
    </template>
    <!-- P1-D: 有界两阶段编排流水线弹窗（最多 2 步，人工拍板，绝不死循环） -->
    <Teleport to="body">
    <div v-if="pipeOpen" class="pipe-mask" @click.self="pipeOpen = false">
      <div class="pipe-modal" role="dialog" aria-modal="true" aria-label="多执行体编排流水线">
        <div class="pipe-head">
          <div>
            <b>多执行体有界编排流水线</b>
            <p class="pipe-sub">严格最多 2 步，执行完自动停在「待你拍板」，绝不死循环或静默改代码。</p>
          </div>
          <button type="button" class="pipe-x" aria-label="关闭流水线弹窗" @click="pipeOpen = false">×</button>
        </div>
        <InlineNotice v-if="pipeErr" type="warn" title="流水线暂不可用" :message="pipeErr" />
        <div v-else class="pipe-body">
          <div class="pipe-presets">
            <button v-for="p in pipeList" :key="p.id" type="button"
                    class="pipe-preset" :class="{ on: pipeForm.preset_id === p.id }"
                    @click="pipeForm.preset_id = p.id">
              <b>{{ p.name }}</b>
              <small>{{ p.description }}</small>
            </button>
          </div>
          <textarea v-model="pipeForm.text" rows="3" class="pipe-input"
                    placeholder="描述你要交给多执行体协作完成的任务（例如：重构某模块并做异构代码审查）…"></textarea>
          <div class="pipe-row">
            <div class="pipe-field">
              <label>主执行体</label>
              <MenuPicker v-model="pipeForm.primary_agent" :options="pipeAgentOptions"
                          label="自动择优" searchable align="left" width="260px" />
            </div>
            <div class="pipe-field">
              <label>复核/对比执行体</label>
              <MenuPicker v-model="pipeForm.reviewer_agent" :options="pipeAgentOptions"
                          label="自动避开主执行体" searchable align="left" width="260px" />
            </div>
          </div>
          <div class="pipe-row">
            <input v-model="pipeForm.repo_path" type="text" class="pipe-repo"
                   placeholder="可选：本机 Git 仓库路径（填写后仅无头 CLI 自动启用独立 Worktree 隔离）" />
          </div>
          <div class="pipe-foot">
            <span class="pipe-hint">确认启动即同意将必要上下文交由两个执行体依次或并行处理（仍经隐私防火墙）。</span>
            <button type="button" class="pipe-go" :disabled="pipeBusy || !pipeForm.text.trim()"
                    @click="runPipeline">
              {{ pipeBusy ? '启动中…' : '启动流水线' }}
            </button>
          </div>
          <div v-if="pipeRuns.length" class="pipe-runs">
            <div class="pipe-runs-title">最近运行（{{ pipeRuns.length }}）</div>
            <div v-for="r in pipeRuns.slice(0, 6)" :key="r.run_id" class="pipe-run-row">
              <span class="pipe-badge" :class="r.status">{{ pipeStatusText(r.status) }}</span>
              <b>{{ r.pipeline_name || r.pipeline_id }}</b>
              <span class="pipe-meta">{{ agentLabel(r.primary_agent) }} → {{ agentLabel(r.secondary_agent) }}</span>
              <span v-if="r.verdict && r.verdict.verdict" class="pipe-verdict" :class="r.verdict.verdict">
                {{ r.verdict.verdict }}
              </span>
            </div>
          </div>
        </div>
      </div>
    </div>
    </Teleport>
    <TaskPlannerModal :open="planOpen" @close="planOpen = false" @changed="load()" />
  </div>
</template>

<script setup>
import { ref, computed, nextTick, onMounted, onUnmounted, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import PageHeader from '../components/PageHeader.vue'
import InlineNotice from '../components/InlineNotice.vue'
import SkeletonBlock from '../components/SkeletonBlock.vue'
import MenuPicker from '../components/MenuPicker.vue'
import TaskPlannerModal from '../components/TaskPlannerModal.vue'
import FirstTaskGuide from '../components/FirstTaskGuide.vue'
import Needs from './Needs.vue'
import { hasFirstAid, firstRunGuide } from '../utils/firstAid.js'
import { api } from '../api.js'
import { toast, showError, confirmAction } from '../feedback.js'
import { track, errorCode } from '../analytics.js'
import { explainError, serverError } from '../utils/errors.js'
import { relTime, dur, fmtClock } from '../utils/fmt.js'
import { agentLabel } from '../utils/agents.js'
import { agentPhase } from '../utils/agentStatus.js'
import { statusLabel, phaseLabel } from '../utils/taskStatus.js'
import { maskPaths } from '../utils/text.js'

const tabs = [
  { key: 'confirm', label: '待确认' },
  { key: 'running', label: '进行中' },
  { key: 'action', label: '需要你' },
  { key: 'paused', label: '已暂停' },
  { key: 'done', label: '历史' },
]
const cur = ref('confirm')
let userPickedTab = false
function pickTab(key) {
  userPickedTab = true
  if (key === 'action' && cur.value !== 'action') track('task_action', { action: 'view_needs', result: 'ok' })
  cur.value = key
}
const tasks = ref([])
const router = useRouter()
const route = useRoute()
const pendingOpen = ref('')
const loading = ref(true)
const error = ref('')
const search = ref('')
const workspaces = ref([])
const wsFilter = ref('')
function wsNameOf(wid) {
  const w = workspaces.value.find(x => x.id === wid)
  return (w && w.name) || String(wid || '')
}
function loadWorkspaces() {
  api.workspaces().then(r => {
    workspaces.value = (r && r.ok !== false && Array.isArray(r.items)) ? r.items : []
  }).catch(() => { workspaces.value = [] })
}
const copiedId = ref('')
const fuText = ref({})
const fuBusy = ref({})
const agents = ref([])
const hoBusy = ref({})
const expanded = ref({})
const convOpen = ref({})
const archBusy = ref({})
const forkBusy = ref({})
const uncertainBusy = ref({})
const planBusy = ref({})
const budgetForms = ref({})
const scheduleForms = ref({})
const kbIndex = ref(-1)
// NF-12 首单引导（空态）：新用户没有任务时给出「装应用→发任务→看进度」闭环
const firstRunGuideData = firstRunGuide()

// P1-D: 编排流水线弹窗状态
const pipeOpen = ref(false)
const planOpen = ref(false)
const pipeBusy = ref(false)
const pipeErr = ref('')
const pipeList = ref([])
const pipeRuns = ref([])
const pipeForm = ref({
  preset_id: 'implement_and_review',
  text: '',
  primary_agent: '',
  reviewer_agent: '',
  repo_path: '',
})
function pipeStatusText(st) {
  return ({ running: '执行中', waiting_human: '待拍板', completed: '已完成',
            timeout_pending: '仍在执行', failed: '失败' })[st] || st
}
const pipeAgentOptions = computed(() => (agents.value || [])
  .filter(a => a && a.name && a.name !== 'doubaox')
  .map(a => ({
    value: a.name,
    label: agentLabel(a.name),
    desc: a.phase === 'ready' ? '就绪' : (a.notes || ''),
  })))
async function openPipelines() {
  pipeOpen.value = true
  pipeErr.value = ''
  try {
    const r = await api.pipelines(15)
    if (!r || r.ok === false) {
      pipeErr.value = (r && r.message) || '当前本机服务版本尚未加载编排流水线接口（重启本地桥后生效）'
      return
    }
    pipeList.value = r.pipelines || []
    pipeRuns.value = r.runs || []
    if (pipeList.value.length && !pipeList.value.some(x => x.id === pipeForm.value.preset_id)) {
      pipeForm.value.preset_id = pipeList.value[0].id
    }
  } catch (e) {
    pipeErr.value = '当前本机服务尚未加载编排流水线接口（重启本地桥后生效）'
  }
}
async function runPipeline() {
  if (!pipeForm.value.text.trim() || pipeBusy.value) return
  pipeBusy.value = true
  pipeErr.value = ''
  try {
    const r = await api.pipelineRun({
      preset_id: pipeForm.value.preset_id,
      text: pipeForm.value.text.trim(),
      primary_agent: pipeForm.value.primary_agent || undefined,
      reviewer_agent: pipeForm.value.reviewer_agent || undefined,
      repo_path: pipeForm.value.repo_path.trim() || undefined,
      isolation: pipeForm.value.repo_path.trim() ? 'worktree' : undefined,
      confirm_context: true,
    })
    if (!r || r.ok === false) {
      showError({
        ...serverError('启动流水线失败', (r && r.message) || '启动失败', JSON.stringify(r, null, 2)),
        retry: runPipeline,
      })
      return
    }
    toast('已启动编排流水线，完成后将停在待拍板状态', 'success')
    pipeForm.value.text = ''
    await openPipelines()
    load(true)
  } catch (e) {
    showError({ ...explainError(e, '启动流水线失败'), retry: runPipeline })
  } finally {
    pipeBusy.value = false
  }
}

// C3 自动刷新(5s, 页面不可见时暂停 — 照 EXECUTION-PLAN M2-C3)
let pollTimer = null
function startPolling() {
  if (pollTimer) return
  pollTimer = setInterval(() => {
    if (!document.hidden) load(true)
  }, 5000)
}
function stopPolling() {
  if (pollTimer) { clearInterval(pollTimer); pollTimer = null }
}
function isTypingOrControl(el) {
  if (!el) return false
  const tag = el.tagName
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || el.isContentEditable) return true
  if (el.closest && el.closest('button, a, [role="dialog"], .fb-dialog, .fm-dialog, .wn-dialog, .ws')) return true
  return false
}
function focusKbCard(i) {
  nextTick(() => {
    const card = document.querySelector(`[data-kb-idx="${i}"]`)
    if (!card) return
    if (card.scrollIntoView) card.scrollIntoView({ block: 'nearest' })
    if (card.focus) card.focus({ preventScroll: true })
  })
}
function moveKb(step) {
  const list = filtered.value
  if (!list.length) { kbIndex.value = -1; return }
  const curIdx = kbIndex.value
  const next = curIdx < 0 ? (step > 0 ? 0 : list.length - 1)
    : (curIdx + step + list.length) % list.length
  kbIndex.value = next
  focusKbCard(next)
}
// 非输入态键盘导航: j/k 逐条选择任务, Enter 打开(聚焦在卡上时由卡片自身 keydown 处理)。
function onKbKey(e) {
  if (e.key === 'Escape' && pipeOpen.value) {
    e.preventDefault()
    pipeOpen.value = false
    return
  }
  if (e.defaultPrevented || e.metaKey || e.ctrlKey || e.altKey) return
  if (isTypingOrControl(e.target)) return
  const key = String(e.key || '')
  if (key === 'j' || key === 'k') {
    e.preventDefault()
    moveKb(key === 'j' ? 1 : -1)
    return
  }
  if (key === 'Enter' && kbIndex.value >= 0 && kbIndex.value < filtered.value.length) {
    const active = document.activeElement
    // 焦点在任务卡上时交给卡片自身的 Enter 处理(@keydown.enter.self), 避免同时触发两张卡
    if (active && active.getAttribute && active.getAttribute('data-kb-idx') !== null) return
    e.preventDefault()
    const t = filtered.value[kbIndex.value]
    if (t) openConv(t)
  }
}
watch([cur, search], () => { kbIndex.value = -1 })
// 同一路由上 ?tab= 变化不会重新挂载: 旧链接重定向(#/needs)、命令面板或侧栏切换时同步页内视图
watch(() => route.query.tab, (t) => {
  const k = String(t || '')
  if (tabs.some(x => x.key === k)) {
    if (k === 'action' && cur.value !== 'action') track('task_action', { action: 'view_needs', result: 'ok' })
    userPickedTab = true
    cur.value = k
  } else {
    userPickedTab = false
    cur.value = 'confirm'
  }
})
onMounted(() => {
  const tab = String(route.query.tab || '')
  if (tabs.some(t => t.key === tab)) {
    userPickedTab = true
    cur.value = tab
  }
  pendingOpen.value = String(route.query.open || '')
  load()
  loadWorkspaces()
  loadAgents()
  startPolling()
  window.addEventListener('keydown', onKbKey)
  if (String(route.query.pipeline || '') === '1') openPipelines()
  if (String(route.query.plan || '') === '1') planOpen.value = true
})
onUnmounted(() => {
  stopPolling()
  window.removeEventListener('keydown', onKbKey)
})

// C1 轻量 markdown(转义优先, 支持代码块/行内码/粗体/换行 — 零依赖)
function escapeHtml(s) {
  return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
}
function renderMd(src) {
  if (!src) return ''
  const esc = escapeHtml(src)
  const blocks = []
  // 代码块先摘出
  const withCode = esc.replace(/```(\w*)\n([\s\S]*?)```/g, (_, lang, code) => {
    blocks.push('<pre class="bg-black/40 rounded-lg p-2 my-1 overflow-x-auto'
                + ' text-xs font-mono text-cyan-200/90">'
                + code.replace(/\n$/, '') + '</pre>')
    return '\u0000CB' + (blocks.length - 1) + '\u0000'
  })
  const inline = withCode
    .replace(/`([^`\n]+)`/g,
             '<code class="bg-white/10 rounded px-1 text-cyan-200/90">$1</code>')
    .replace(/\*\*([^*\n]+)\*\*/g, '<strong class="text-white/90">$1</strong>')
    .replace(/\n/g, '<br/>')
  return inline.replace(/\u0000CB(\d+)\u0000/g, (_, i) => blocks[+i])
}

function ensureForm(t) {
  if (!t || !t.task_id) return
  if (!budgetForms.value[t.task_id]) {
    const b = t.budget || {}
    budgetForms.value[t.task_id] = {
      max_turns: b.max_turns != null ? b.max_turns : '',
      max_credits: b.max_credits != null ? b.max_credits : '',
    }
  }
  if (!scheduleForms.value[t.task_id]) {
    const s = t.schedule || {}
    scheduleForms.value[t.task_id] = {
      interval_min: s.interval_min || 60,
      max_runs: s.max_runs != null ? s.max_runs : '',
      text: s.text || '继续完成剩余部分。',
      natural: '',
    }
  }
}
function openConv(t) {
  ensureForm(t)
  convOpen.value[t.task_id] = !convOpen.value[t.task_id]
}
function onCardClick(t, i) {
  kbIndex.value = i
  openConv(t)
}
function budgetLabel(t) {
  const b = t.budget || {}
  const bits = []
  if (b.max_turns) bits.push(b.max_turns + ' 轮')
  if (b.max_credits != null) bits.push(b.max_credits + ' 积分')
  return bits.join(' / ')
}
function budgetTitle(t) {
  return '任务预算：最大轮次 ' + ((t.budget || {}).max_turns || '不限')
    + ' · 积分上限 ' + ((t.budget || {}).max_credits != null ? t.budget.max_credits : '不限')
}
const WEEKDAY_LABELS = ['一', '二', '三', '四', '五', '六', '日']
function scheduleBase(s) {
  if (!s) return '每 60 分'
  if (s.kind === 'daily') return '每天 ' + (s.time || '09:00')
  if (s.kind === 'weekdays') return '工作日 ' + (s.time || '09:00')
  if (s.kind === 'weekly') {
    const w = Number(s.weekday)
    return '每周' + (WEEKDAY_LABELS[w] || '一') + ' ' + (s.time || '09:00')
  }
  return '每' + (s.interval_min != null ? s.interval_min : 60) + '分'
}
function scheduleLabel(t) {
  const s = t.schedule || {}
  const bits = [scheduleBase(s)]
  if (s.max_runs) bits.push((s.runs || 0) + '/' + s.max_runs + '次')
  return bits.join(' · ')
}
function scheduleTitle(t) {
  const s = t.schedule || {}
  return '定时续跑：' + scheduleBase(s)
    + (s.max_runs ? '，最多 ' + s.max_runs + ' 次' : '')
    + (s.enabled ? '（已启用）' : '（已暂停）')
}
function handoffLabel(t) {
  return t && t.error_code === 'MODEL_UNAVAILABLE'
    ? '换个执行体继续' : '换执行体接力'
}

async function doArchive(t, skipConfirm = false) {
  const id = t.task_id
  if (!id || archBusy.value[id]) return
  if (!skipConfirm) {
    const yes = await confirmAction({
      title: '归档任务',
      message: '归档后不再出现在可继续列表，排队中的跟进会清空，定时续跑会停用。',
      details: '历史记录和回复仍保留在任务中心「历史」里，随时可查看。',
      confirmLabel: '归档',
    })
    if (!yes) return
  }
  archBusy.value[id] = true
  try {
    const r = await api.closeTask(id)
    if (r && r.ok === false) {
      showError({
        ...serverError('归档失败', r.message || '任务没有归档', JSON.stringify(r, null, 2)),
        retry: () => doArchive(t, true),
      })
    } else {
      toast('已归档', 'success')
    }
  } catch (e) {
    showError({ ...explainError(e, '归档失败'), retry: () => doArchive(t, true) })
  } finally {
    archBusy.value[id] = false
    setTimeout(() => load(true), 400)
  }
}

async function doFork(t, turn) {
  const id = t.task_id
  if (!id || forkBusy.value[id]) return
  forkBusy.value[id] = true
  try {
    const r = await api.forkTask(id, turn)
    if (r && r.ok === false) {
      showError({
        ...serverError('分叉失败', r.message || '没有创建新分支', JSON.stringify(r, null, 2)),
        retry: () => doFork(t, turn),
      })
      return
    }
    toast('已从第 ' + (r.turn || turn) + ' 轮分叉出新任务', 'success')
    if (r.new_task_id) {
      pendingOpen.value = r.new_task_id
      setTimeout(() => load(true), 300)
    }
  } catch (e) {
    showError({ ...explainError(e, '分叉失败'), retry: () => doFork(t, turn) })
  } finally {
    forkBusy.value[id] = false
  }
}

async function saveBudget(t) {
  const id = t.task_id
  const f = budgetForms.value[id] || {}
  if (!id || planBusy.value[id]) return
  planBusy.value[id] = true
  try {
    const r = await api.setTaskBudget(id, f.max_turns === '' ? null : f.max_turns,
      f.max_credits === '' ? null : f.max_credits)
    if (r && r.ok === false) {
      showError({ ...serverError('保存预算失败', r.message || '预算没有保存', JSON.stringify(r, null, 2)) })
      return
    }
    toast('任务预算已保存', 'success')
    setTimeout(() => load(true), 300)
  } catch (e) {
    showError({ ...explainError(e, '保存预算失败') })
  } finally {
    planBusy.value[id] = false
  }
}

async function saveNaturalSchedule(t) {
  const id = t.task_id
  const f = scheduleForms.value[id] || {}
  const raw = String(f.natural || '').trim()
  if (!id || planBusy.value[id]) return
  if (!raw) {
    showError({
      ...serverError('定时未设置', '请先写一句定时，例如：每天 09:30 检查构建', ''),
    })
    return
  }
  planBusy.value[id] = true
  try {
    const r = await api.setTaskSchedule(id, { enabled: true, natural_text: raw })
    if (r && r.ok === false) {
      showError({
        ...serverError('定时未设置', r.message || '无法识别这个定时表达',
                       JSON.stringify(r, null, 2)),
      })
      return
    }
    const s = r.schedule || {}
    if (s.interval_min != null) f.interval_min = s.interval_min
    f.max_runs = s.max_runs != null ? s.max_runs : ''
    if (s.text) f.text = s.text
    f.natural = ''
    toast('定时续跑已启用：' + (r.summary || scheduleBase(s)), 'success')
    setTimeout(() => load(true), 300)
  } catch (e) {
    showError({ ...explainError(e, '定时未设置') })
  } finally {
    planBusy.value[id] = false
  }
}

async function saveSchedule(t, enabled) {
  const id = t.task_id
  const f = scheduleForms.value[id] || {}
  if (!id || planBusy.value[id]) return
  planBusy.value[id] = true
  try {
    const payload = enabled ? {
      enabled,
      interval_min: f.interval_min,
      max_runs: f.max_runs === '' ? null : f.max_runs,
      text: f.text,
    } : { enabled: false }
    const r = await api.setTaskSchedule(id, payload)
    if (r && r.ok === false) {
      showError({ ...serverError('定时续跑失败', r.message || '计划没有保存', JSON.stringify(r, null, 2)) })
      return
    }
    toast(enabled ? '定时续跑已启用' : '定时续跑已暂停', 'success')
    setTimeout(() => load(true), 300)
  } catch (e) {
    showError({ ...explainError(e, '定时续跑失败') })
  } finally {
    planBusy.value[id] = false
  }
}

// C2 内联审批
async function doConfirm(taskId, ok) {
  try {
    const r = await api.confirmTask(taskId, ok)
    if (r && r.ok === false) {
      showError({
        ...serverError(ok ? '确认失败' : '拒绝失败',
          r.message || '操作没有生效', JSON.stringify(r, null, 2)),
        retry: () => doConfirm(taskId, ok),
      })
    } else {
      toast((r && r.message) || (ok ? '已确认执行' : '已拒绝'), ok ? 'success' : 'info')
    }
  } catch (e) {
    showError({
      ...explainError(e, ok ? '确认失败' : '拒绝失败'),
      retry: () => doConfirm(taskId, ok),
    })
  }
  setTimeout(() => load(true), 800)
}

// B3-01 T4 待确认（uncertain）处置: 按完成 / 重新采集 / 重试
async function doUncertain(t, action) {
  if (!t || uncertainBusy.value[t.task_id]) return
  const meta = {
    accept: {
      title: '按完成处理',
      message: '保留已采集的部分正文，并把任务标为已完成。',
      details: '不会再次发送任务；如果正文其实不完整，之后仍可在同一任务上继续。',
      confirmLabel: '按完成处理',
    },
    recollect: {
      title: '重新采集',
      message: '在同一会话里请执行体把刚才的结论重新输出一遍。',
      details: '只复述已有结论，不要求重做任务；仍可能消耗少量额度。',
      confirmLabel: '重新采集',
    },
    retry: {
      title: '重试为新任务',
      message: '按原任务文本和执行体创建一个新任务重新执行。',
      details: '原任务记录会保留；新任务可能再次消耗执行体额度。',
      confirmLabel: '重试',
    },
  }[action] || { title: '处理待确认任务', message: '', confirmLabel: '确认' }
  const yes = await confirmAction(meta)
  if (!yes) return
  uncertainBusy.value = { ...uncertainBusy.value, [t.task_id]: action }
  try {
    const r = await api.taskUncertain(t.task_id, action)
    if (r && r.ok === false) {
      showError({
        ...serverError(meta.title + '失败', r.message || '操作没有生效',
                       JSON.stringify(r, null, 2)),
        retry: () => doUncertain(t, action),
      })
    } else {
      toast((r && r.message) || (meta.title + '已提交'), 'success')
    }
  } catch (e) {
    showError({ ...explainError(e, meta.title + '失败'),
                retry: () => doUncertain(t, action) })
  } finally {
    uncertainBusy.value = { ...uncertainBusy.value, [t.task_id]: '' }
  }
  setTimeout(() => load(true), 1200)
}

function showErrorAction(t) {
  return !!(t && t.error_action && t.error_action.label
    && !isUncertain(t) && t.error_code !== 'UNCERTAIN')
}
function errorActions(t) {
  if (!t || !t.error_code) return []
  if ((t.lifecycle || 'open') === 'closed') return []
  if (Array.isArray(t.error_actions) && t.error_actions.length) return t.error_actions
  if (t.error_action && t.error_action.label) {
    return [{ action: t.error_action.action || 'retry',
              label: t.error_action.label, primary: true }]
  }
  return [{ action: 'copy_diag', label: '复制诊断', primary: true }]
}
// NF-12 故障自愈：仅对终态失败且未进入「需处理」条的任务补一条紧凑「怎么处理」。
// 已有 error_actions 时组件只显示原因+步骤（不重复按钮），无错误动作时显示主/次按钮。
function showFirstAid(t) {
  if (!t) return false
  if ((t.lifecycle || 'open') === 'closed') return false
  if (needsAction(t)) return false
  if (t.status !== 'failed') return false
  return hasFirstAid(t)
}
function onFirstAidAction(t, kind, meta = {}) {
  if (!t) return
  // 次按钮与主按钮共用 action 事件，附带 { secondary: true } 标记；两者动作语义一致处理。
  if (kind === 'copy-diag' || kind === 'copy_diag') { doCopyDiagnostic(t); return }
  if (kind === 'retry') { doRedeliver(t); return }
  if (kind === 'open-agents' || kind === 'open-login') { router.push('/agents'); return }
  if (kind === 'open-settings') { router.push('/settings'); return }
  if (kind === 'confirm' || kind === 'answer') { router.push('/tasks/' + t.task_id); return }
  if (meta && meta.secondary) { doCopyDiagnostic(t); return }
}
async function doCopyDiagnostic(t) {
  try {
    const r = await api.taskDiagnostic(t.task_id)
    const text = (r && r.text) || ''
    if (!text) throw new Error('诊断摘要为空')
    const ok = await copyText(text)
    if (!ok) { toast('复制失败，请手动选择诊断文本', 'error'); return false }
    toast('诊断摘要已复制（不含提示词/路径/令牌）', 'success')
    return true
  } catch (e) {
    showError({ ...explainError(e, '复制诊断失败'),
                retry: () => doCopyDiagnostic(t) })
    return false
  }
}
async function doErrorAction(t, act) {
  const a = (act && act.action) || (t && t.error_action && t.error_action.action) || 'retry'
  const ec = errorCode(t && t.error_code)
  if (a === 'copy_diag') {
    const ok = await doCopyDiagnostic(t)
    track('error_action_click', { error_code: ec, action: a, result: ok ? 'ok' : 'failed' })
    return
  }
  if (a === 'wait_retry') {
    track('error_action_click', { error_code: ec, action: a, result: 'ok' })
    const sec = Number(t.error_wait_s || 0)
    toast(sec > 0 ? `请求被限流，请约 ${sec} 秒后再试` : '请稍后重试', 'info')
    return
  }
  if (a === 'login' || a === 'check_app' || a === 'check_quota') {
    track('error_action_click', { error_code: ec, action: a, result: 'ok' })
    router.push('/agents')
    return
  }
  if (a === 'answer') {
    track('error_action_click', { error_code: ec, action: a, result: 'ok' })
    router.push('/tasks/' + t.task_id)
    return
  }
  if (a === 'handoff') {
    const cands = handoffCandidates(t).filter(
      x => !['missing', 'disabled'].includes(agentPhase(x)))
    const cand = cands.find(x => agentPhase(x) === 'ready') || cands[0]
    if (!cand) {
      track('error_action_click', { error_code: ec, action: a, result: 'cancelled' })
      toast('暂无可换执行体', 'info')
      return
    }
    const ok = await doHandoff(t, cand.name)
    track('error_action_click', { error_code: ec, action: a, result: ok === false ? 'failed' : (ok === true ? 'ok' : 'cancelled') })
    return
  }
  if (a === 'none') return
  const yes = await confirmAction({
    title: (act && act.label) || '重试任务',
    message: '按原任务文本和执行体创建一个新任务重试。',
    details: '原任务记录会保留；可能再次消耗执行体额度。',
    confirmLabel: '重试',
  })
  if (!yes) {
    track('error_action_click', { error_code: ec, action: a, result: 'cancelled' })
    return
  }
  const ok = await doRedeliver(t, { drop_tiers: !!(act && act.drop_tiers) })
  track('error_action_click', { error_code: ec, action: a, result: ok ? 'ok' : 'failed' })
}

// A13 失败重派
async function doRedeliver(t, extra) {
  try {
    const r = await api.redeliver(t.task_id, t.agent || undefined, extra)
    if (r && r.ok === false) {
      showError({
        ...serverError('重派失败', r.message || '没有创建新任务', JSON.stringify(r, null, 2)),
        retry: () => doRedeliver(t, extra),
      })
      return false
    } else {
      toast('已重派: ' + (r.new_task_id || ''), 'success')
      return true
    }
  } catch (e) {
    showError({
      ...explainError(e, '重派失败'),
      retry: () => doRedeliver(t, extra),
    })
    return false
  } finally {
    setTimeout(() => load(true), 1500)
  }
}

const openOnly = t => (t.lifecycle || 'open') !== 'closed'
const filtered = computed(() => {
  let base
  if (cur.value === 'confirm')
    base = tasks.value.filter(t => openOnly(t) && ['confirm', 'pending'].includes(t.status))
  else if (cur.value === 'action')
    base = tasks.value.filter(t => openOnly(t) && needsAction(t))
  else if (cur.value === 'paused')
    base = tasks.value.filter(t => openOnly(t) && t.status === 'paused')
  else if (cur.value === 'running')
    // v2 修复(2026-12-04): 与 counts.running 对齐, awaiting_input 也列出
    // (此前计数含 awaiting 但列表排除 → 任务"隐形", 计 19 条实际看不到)
    base = tasks.value.filter(t => openOnly(t) && ['running', 'dispatching', 'awaiting_input'].includes(t.status))
  else
    base = tasks.value.filter(t => ((t.lifecycle || 'open') === 'closed'
      || ['done', 'failed', 'cancelled'].includes(t.status)) && !needsAction(t))
  if (wsFilter.value) {
    base = base.filter(t => (((t.meta && t.meta.workspace_id) || t.workspace_id || '')) === wsFilter.value)
  }
  const q = search.value.trim().toLowerCase()
  if (!q) return base
  const words = q.split(/\s+/).filter(Boolean)
  return base.filter(t => {
    const hay = [t.prompt, t.task_id, t.model, t.agent, agentLabel(t.agent),
      t.active_agent, agentLabel(t.active_agent), t.reply, t.error_label,
      t.error_hint].join(' ').toLowerCase()
    return words.every(w => hay.includes(w))
  })
})
// filtered 定义后再监听(避免 setup 期 TDZ); 轮询刷新列表时只纠正越界索引
watch(filtered, (list) => {
  if (kbIndex.value >= list.length) kbIndex.value = -1
})

// 对话记录(beta.2 Round1): 优先用后端按任务聚合的完整会话; 旧/无会话时回退
// 到任务字段与 turns_detail, 保证新老任务都能展示。
function conversationOf(t) {
  const rows = Array.isArray(t.conversation) ? t.conversation : []
  if (rows.length) return rows
  const out = []
  if (t.prompt) {
    out.push({
      turn: 1, prompt: t.prompt,
      reply: Number(t.turns || 1) <= 1 ? (t.reply || '') : '',
      agent: t.active_agent || t.agent, model: t.model,
    })
  }
  for (const td of (t.turns_detail || [])) {
    out.push({
      turn: td.turn || (out.length + 1), prompt: td.prompt || '',
      reply: td.reply || '', seconds: td.seconds || 0,
    })
  }
  if (!out.length && t.reply) {
    out.push({
      turn: 1, prompt: '', reply: t.reply,
      agent: t.active_agent || t.agent, model: t.model,
    })
  }
  return out
}

async function copyText(text) {
  try {
    await Promise.race([
      navigator.clipboard.writeText(text),
      new Promise((_, reject) => setTimeout(() => reject(new Error('clipboard timeout')), 800)),
    ])
    return true
  } catch {
    try {
      const ta = document.createElement('textarea')
      ta.value = text
      ta.style.position = 'fixed'
      ta.style.left = '-9999px'
      document.body.appendChild(ta)
      ta.select()
      const ok = document.execCommand('copy')
      document.body.removeChild(ta)
      return !!ok
    } catch { return false }
  }
}

async function doCopyReply(t) {
  const ok = await copyText(t.reply || '')
  if (!ok) { toast('复制失败，请手动选择回复文本', 'error'); return }
  copiedId.value = t.task_id
  toast('已复制回复', 'success')
  setTimeout(() => { if (copiedId.value === t.task_id) copiedId.value = '' }, 1600)
}

const counts = computed(() => ({
  confirm: tasks.value.filter(t => openOnly(t) && ['confirm','pending'].includes(t.status)).length,
  action: tasks.value.filter(t => openOnly(t) && needsAction(t)).length,
  running: tasks.value.filter(t => openOnly(t) && ['running','dispatching','awaiting_input'].includes(t.status)).length,
  paused: tasks.value.filter(t => openOnly(t) && t.status === 'paused').length,
  done: tasks.value.filter(t => ((t.lifecycle || 'open') === 'closed'
    || ['done','failed','cancelled'].includes(t.status)) && !needsAction(t)).length,
}))

const emptyText = {
  confirm: '没有需要确认的任务', action: '没有需要你处理的任务',
  running: '没有正在执行的任务', paused: '没有暂停的任务',
  done: '还没有已完成的任务'
}
const emptyHint = {
  confirm: '新任务会先停在这里，等你确认执行；也可以直接在看板里批准。',
  action: '执行体提问、需要确认或客户端权限拦截时，会集中出现在这里。',
  running: '从首页输入框派发任务，进度会在这里实时更新。',
  paused: '暂停的任务会保留在这里，随时可以继续。',
  done: '完成、失败和取消的任务会归档在这里。'
}
function focusComposer() {
  router.push('/home')
}

function dotClass(s) {
  if (s === 'done') return 'g'
  if (s === 'failed') return 'r'
  if (['running','awaiting_input','confirm','pending','paused'].includes(s)) return 'y'
  return 'gy'
}
function needsAction(t) {
  if (!t) return false
  if ((t.lifecycle || 'open') === 'closed') return false
  if (t.error_code === 'SEND_FAIL'
      && Date.now() / 1000 - (t.ts || 0) > 2 * 3600) return false
  if (t.needs_action) return true
  if (t.status === 'awaiting_input') return true
  return ['CONFIRM_REQUIRED', 'MISSING_INFO', 'SEND_FAIL'].includes(t.error_code)
}
function needReason(t) {
  if (t.needs_action_reason) return t.needs_action_reason
  if (t.error_hint) return t.error_hint
  if (t.status === 'awaiting_input') return '执行体在等你选择或补充信息'
  return '需要你处理'
}
function isUncertain(t) {
  return !!(t && (t.uncertain
    || (t.turn_result && t.turn_result.status === 'uncertain')))
}
function needLabel(t) {
  if (isUncertain(t) || t.needs_action_kind === 'uncertain')
    return '待确认（可能已完成）'
  if (t.needs_action_kind === 'answer'
      || (t.turn_result && t.turn_result.status === 'waiting_user'))
    return '等你回答'
  if (t.needs_action_kind === 'confirm') return '需要确认'
  if (t.needs_action_kind === 'permission') return '客户端权限'
  if (t.needs_action_kind === 'info') return '缺少信息'
  if (t.needs_action_kind === 'choice') return '等你选择'
  return '需处理'
}
function needGuide(t) {
  if (isUncertain(t) || t.needs_action_kind === 'uncertain')
    return '执行超时但已采集到部分正文：按完成处理、重新采集或重试'
  if (t.needs_action_kind === 'answer'
      || (t.turn_result && t.turn_result.status === 'waiting_user'))
    return '到对应应用回答后，再在下方发一句继续'
  if (t.needs_action_kind === 'permission')
    return '到客户端点“允许”后，再点“重派”'
  if (t.needs_action_kind === 'choice')
    return (t.fork_options || []).length
      ? '在下方回复序号（如 2）或直接说明' : '在下方回复，或打开详情看选项'
  if (t.needs_action_kind === 'confirm')
    return '在下方输入“确认执行”继续，或修改后重派'
  return '在下方补充一句后继续'
}
function chainLabel(t) {
  if (t.chain && t.chain.chain_id) {
    return t.chain.chain_id + ' · ' + (t.chain.turns || 1) + ' 个任务 · '
      + (t.turns || 1) + ' 轮'
  }
  return t.chain_id || '单任务（完成后成链）'
}
function memoryLabel(t) {
  const m = t.memory || {}
  if (m.injected) return '已携带 ' + (m.chars || 0) + ' 字'
  return '未携带项目记忆'
}
// 自动标题(参考 Manus/Devin 会话卡): 剥模板前缀, 取第一行, 截 28 字
function taskTitle(t) {
  let s = maskPaths(t.prompt).trim()
  s = s.replace(/^(协助开发任务|实际任务|接力任务|快速任务)[:：]\s*/i, '')
  s = s.replace(/^(用|让)\s*\S+\s*(回答|执行)[:：]\s*/i, '')
  s = s.split('\n')[0]
  return s.length > 30 ? s.slice(0, 30) + '…' : (s || t.task_id)
}
// 统一格式化层(fmt.js): 页面不再自写时间/时长/数字口径
function fmtTs(ts) {
  return relTime(ts)
}
// 运行中任务实时已运行时长(5s 轮询刷新; 过程管理可视化, 2026-12-04)
function liveElapsed(ts) {
  if (!ts) return ''
  return dur(Date.now() / 1000 - ts)
}
// 终态判定(过程 stepper 用)
function terminal(s) {
  return ['done', 'failed', 'cancelled'].includes(s)
}
// 推理强度中文标签(M-7, 去 emoji 双主题适配)
function effortLabel(e) {
  return { low: '低', medium: '中', high: '高',
           ultra: '极高', max: '最高' }[e] || e
}

// 产品档位标签(2026-12-13): tiers = [{kind:context|thinking|max, level|on}]
function tierLabel(tg) {
  if (!tg) return ''
  if (tg.kind === 'context') return 'ctx ' + tg.level
  if (tg.kind === 'thinking') return '思考 ' + tg.level
  if (tg.kind === 'max') return tg.on ? 'Max 开' : 'Max 关'
  return ''
}
function tierTitle(tg) {
  if (!tg) return ''
  if (tg.kind === 'context') return '这单用的上下文档位 ' + tg.level + '（更高档更费积分）'
  if (tg.kind === 'thinking') return '这单用的思考强度 ' + tg.level
  if (tg.kind === 'max') return 'Trae Max ' + (tg.on ? '已开' : '已关')
  return ''
}

// 2026-12-21: 任务卡内联跟进也支持 "@执行体 内容"(与任务跟进页 @ 面板同一语义):
// 点名当前执行体 → 去掉 @token 继续跟进; 点名别的执行体 → 走接力(doHandoff 会先确认)。
function splitAtAgent(text) {
  const m = (text || '').match(/^[@＠]([^\s]+)(?:\s+([\s\S]*))?$/)
  if (!m) return { agent: '', body: text || '' }
  const q = m[1].toLowerCase()
  const hit = (agents.value || []).find(a => a && a.enabled !== false && a.name && (
    String(a.name).toLowerCase() === q
    || String(a.label || agentLabel(a.name)).toLowerCase() === q))
  if (!hit) return { agent: '', body: text || '' }
  return { agent: hit.name, body: (m[2] || '').trim() }
}
async function doFollowUp(taskId) {
  let text = (fuText.value[taskId] || '').trim()
  if (!text || fuBusy.value[taskId]) return
  const at = splitAtAgent(text)
  if (at.agent) {
    if (!at.body) { toast('在 @执行体 后面写上要继续的内容', 'info'); return }
    fuText.value[taskId] = at.body
    const t = (tasks.value || []).find(x => x.task_id === taskId) || {}
    const cur = String(t.active_agent || t.agent || '').toLowerCase()
    if (at.agent.toLowerCase() !== cur) { await doHandoff(t, at.agent); return }
    text = at.body
  }
  fuBusy.value[taskId] = true
  try {
    const r = await api.followUp(taskId, text)
    if (r && r.ok === false) {
      showError({
        ...serverError('继续失败', r.message || '指令没有发出去', JSON.stringify(r, null, 2)),
        retry: () => doFollowUp(taskId),
      })
      return
    }
    fuText.value[taskId] = ''
    toast(r && r.waiting_turn ? '已排队，本轮结束后发送' : '已发送跟进指令', 'success')
  } catch (e) {
    showError({
      ...explainError(e, '跟进失败'),
      retry: () => doFollowUp(taskId),
    })
  } finally {
    fuBusy.value[taskId] = false
    setTimeout(() => load(true), 1000)
  }
}

// 继续执行(2026-12-14): 未归档任务都能继续; done/failed 是同一任务追加回合。
function showContinue(t) {
  if (!t || !t.task_id) return false
  if ((t.lifecycle || 'open') === 'closed') return false
  return !['paused', 'confirm', 'pending'].includes(t.status)
}
function followPlaceholder(t) {
  if (['queued', 'dispatching', 'running'].includes(t.status))
    return '本轮执行中，提交后将在本轮结束后发送…（@执行体 可指定接力）'
  if (t.status === 'done') return '在这个任务上继续（输入 @ 可换执行体接力）…'
  if (t.status === 'failed') return '补充信息或继续执行…（@执行体 可指定接力）'
  return '回复它的问题，或输入跟进指令…'
}
// 接力: 本轮执行中不能换(等结束再交接); done/failed/awaiting 都可以。
function canHandoff(t) {
  return showContinue(t) && !['queued', 'dispatching', 'running'].includes(t.status)
}
function handoffCandidates(t) {
  const cur = t.active_agent || t.agent
  return agents.value.filter(a => a && a.name && a.enabled !== false && a.name !== cur)
}
async function loadAgents() {
  try {
    const r = await api.agentsOverview()
    agents.value = r.agents || []
  } catch { /* 接力选择器空着, 不影响继续 */ }
}
async function doHandoff(t, agent) {
  const id = t.task_id
  if (!agent || hoBusy.value[id]) return
  const text = (fuText.value[id] || '').trim() || '继续完成剩余部分。'
  const ok = await confirmAction({
    title: '换执行体接力',
    message: `将把任务上下文发送给 ${agentLabel(agent)}，由它接着做。`,
    details: '上下文包含原任务、上一轮回复和当时在等的问题；发送后这些内容会进入该执行体的模型服务。',
    confirmLabel: '确认接力',
  })
  if (!ok) return null
  hoBusy.value[id] = true
  try {
    const r = await api.handoffTask(id, agent, text, true)
    if (r && r.ok === false) {
      showError({
        ...serverError('接力失败', r.message || '接力没有生效', JSON.stringify(r, null, 2)),
        retry: () => doHandoff(t, agent),
      })
      return false
    }
    fuText.value[id] = ''
    toast('已接力给 ' + agentLabel(agent), 'success')
    return true
  } catch (e) {
    showError({ ...explainError(e, '接力失败'), retry: () => doHandoff(t, agent) })
    return false
  } finally {
    hoBusy.value[id] = false
    setTimeout(() => load(true), 1200)
  }
}

async function doControl(taskId, op) {
  const label = { stop: '停止', pause: '暂停', resume: '继续' }[op] || '操作'
  try {
    let r
    if (op === 'stop') r = await api.stopTask(taskId)
    else if (op === 'pause') r = await api.pauseTask(taskId)
    else if (op === 'resume') r = await api.resumeTask(taskId)
    if (r && r.ok === false) {
      showError({
        ...serverError(label + '失败', r.message || '操作没有生效', JSON.stringify(r, null, 2)),
        retry: () => doControl(taskId, op),
      })
    } else {
      const msg = (r && r.message) || (op === 'stop' ? '停止指令已发' : op === 'pause' ? '已暂停' : '已继续')
      toast(msg, op === 'stop' && r && !r.stopped ? 'info' : 'success')
    }
  } catch (e) {
    showError({
      ...explainError(e, label + '失败'),
      retry: () => doControl(taskId, op),
    })
  }
  setTimeout(() => load(true), 1500)
}

let tasksLoadBusy = false
let tasksLoadPending = null
let tasksLoadWaiters = []
async function load(silent = false) {
  // 单飞 + 排队：动作后的 load(true) 不被在飞轮询丢弃
  if (tasksLoadBusy) {
    if (silent) { if (!tasksLoadPending) tasksLoadPending = 'silent' }
    else tasksLoadPending = 'full'
    return new Promise(resolve => tasksLoadWaiters.push(resolve))
  }
  tasksLoadBusy = true
  if (!silent) { loading.value = true; error.value = '' }
  try {
    const r = await api.tasks()
    if (r && r.ok === false) throw new Error(r.message || '无法加载任务')
    tasks.value = (r.tasks || []).sort((a, b) => (b.ts || 0) - (a.ts || 0))
    tasks.value.forEach(ensureForm)
    error.value = ''
    // 首次打开且未指定 ?tab= 时，自动落到第一个非空优先级 Tab（需处理 → 进行中 → 待确认 → 历史），
    // 避免顶栏亮着「需处理」点进来却满屏空白「待确认 0」。
    if (!userPickedTab && !pendingOpen.value) {
      const openList = tasks.value.filter(openOnly)
      if (openList.some(needsAction)) cur.value = 'action'
      else if (openList.some(t => ['running', 'dispatching', 'awaiting_input'].includes(t.status))) cur.value = 'running'
      else if (openList.some(t => ['confirm', 'pending'].includes(t.status))) cur.value = 'confirm'
      else if (openList.some(t => t.status === 'paused')) cur.value = 'paused'
      else if (tasks.value.length) cur.value = 'done'
    }
    if (pendingOpen.value) {
      const t = tasks.value.find(x => x.task_id === pendingOpen.value)
      if (t) {
        if (needsAction(t)) cur.value = 'action'
        else if (['confirm', 'pending'].includes(t.status)) cur.value = 'confirm'
        else if (['running', 'dispatching', 'awaiting_input'].includes(t.status)) cur.value = 'running'
        else if (t.status === 'paused') cur.value = 'paused'
        else cur.value = 'done'
        convOpen.value[t.task_id] = true
        pendingOpen.value = ''
      }
    }
  } catch(e) { if (!silent) error.value = explainError(e, '无法加载任务').message }
  finally {
    tasksLoadBusy = false
    if (!silent) loading.value = false
    const next = tasksLoadPending
    tasksLoadPending = null
    const waiters = tasksLoadWaiters
    tasksLoadWaiters = []
    if (next) {
      try { await load(next === 'silent') } catch { /* 已由 load 内处理 */ }
    }
    for (const r of waiters) r()
  }
}
</script>

<style scoped>
/* ---- 会话卡(参考 Manus/Devin 任务列表, 2026-12-04) ---- */
.task-card {
  padding: 12px 16px;
  cursor: pointer;
  transition: border-color 0.15s ease, background 0.15s ease;
}
.task-card:hover {
  border-color: var(--border-strong);
  background: rgb(var(--ink) / 0.03);
}
.task-card.kb-on {
  border-color: var(--accent);
  background: var(--accent-fill);
  box-shadow: 0 0 0 2px var(--accent-line);
  outline: none;
}
.tc-head {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}
/* 需处理提示条: 琥珀色, 卡上第一眼就能看到 */
.tc-need {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 8px;
  padding: 7px 10px;
  border: 1px solid var(--warn-line);
  border-left: 3px solid var(--warn);
  border-radius: 8px;
  background: var(--warn-soft);
  font-size: 11px;
  color: var(--fg-muted);
}
.tc-need-badge {
  flex: none;
  padding: 1px 7px;
  border-radius: 99px;
  background: var(--warn);
  color: var(--bg);
  font-size: 9.5px;
  font-weight: 650;
}
.tc-need-text {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--fg);
}
.tc-need-guide {
  flex: none;
  font-size: 10px;
  color: var(--warn);
}
.tc-need-ops { display: flex; gap: 6px; flex-wrap: wrap; margin-top: 6px; }
.tc-partial { margin-top: 6px; font-size: 11px; color: var(--fg-dim); }
.tc-partial summary { cursor: pointer; color: var(--accent); }
.tc-partial pre {
  margin: 5px 0 0; padding: 7px 9px; max-height: 180px; overflow: auto;
  white-space: pre-wrap; word-break: break-word;
  background: var(--bg-elev); border: 1px solid var(--border);
  border-radius: 8px;
}
.tc-opts {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 6px;
}
.tc-opt {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  max-width: 100%;
  padding: 3px 9px;
  border: 1px solid var(--border-faint);
  border-radius: 99px;
  font-size: 11px;
  color: var(--fg-dim);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.tc-opt b {
  font-family: var(--mono);
  font-size: 10.5px;
  color: var(--accent);
}
.st-pill {
  flex: none;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 10.5px;
  padding: 2px 9px;
  border-radius: 99px;
  border: 1px solid var(--border-faint);
  color: var(--fg-dim);
  font-family: var(--mono);
}
.st-dot {
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: var(--fg);
  animation: stpulse 1.2s ease-in-out infinite;
}
@keyframes stpulse {
  0%, 100% { opacity: 1; }
  50% { opacity: 0.3; }
}
.st-running, .st-dispatching {
  color: var(--fg);
  border-color: var(--border-strong);
  background: var(--bg-active);
}
.st-awaiting_input {
  color: var(--warn);
  border-color: var(--border);
  background: var(--warn-soft);
}
.st-done {
  color: var(--ok);
  border-color: var(--border);
  background: var(--ok-soft);
}
.st-failed {
  color: var(--bad);
  border-color: var(--border);
  background: var(--bad-soft);
}
.st-cancelled, .st-paused, .st-pending, .st-confirm {
  color: rgb(var(--ink) / 0.45);
}
.tc-title {
  flex: 1;
  min-width: 0;
  font-size: 13.5px;
  color: var(--fg);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.tc-meta {
  flex: none;
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 11px;
  color: rgb(var(--ink) / 0.35);
}
.tc-elapsed {
  font-family: var(--mono);
  color: var(--fg);
  background: var(--bg-hover);
  border: 1px solid var(--border-strong);
  border-radius: 99px;
  padding: 1px 8px;
  font-size: 10px;
}
.agent-chip2 {
  font-family: var(--mono);
  font-size: 10px;
  padding: 1px 8px;
  border-radius: 99px;
  border: 1px solid var(--border-faint);
  color: var(--fg-dim);
}
.effort-chip {
  font-size: 10px;
  padding: 1px 8px;
  border-radius: 99px;
  border: 1px solid var(--border);
  background: var(--bg-hover);
  color: var(--fg-muted);
}
.tc-sub {
  margin-top: 6px;
  padding-left: 2px;
  font-size: 11.5px;
  line-height: 1.6;
  color: rgb(var(--ink) / 0.4);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.tc-id {
  margin-top: 4px;
  font-family: var(--mono);
  font-size: 9.5px;
  color: rgb(var(--ink) / 0.22);
  cursor: default;
}
.tc-ops {
  position: absolute;
  right: 14px;
  bottom: 12px;
  display: none;
  gap: 6px;
}
.task-card {
  position: relative;
}
.task-card:hover .tc-ops,
.task-card:focus-within .tc-ops {
  display: flex;
}
@media (hover: none) {
  .tc-ops { display: flex; }
}
.tc-btn {
  font-size: 10.5px;
  padding: 3px 10px;
  border-radius: 7px;
  background: rgb(var(--ink) / 0.05);
  border: 1px solid var(--border-faint);
  color: rgb(var(--ink) / 0.6);
}
.tc-btn:hover { color: var(--fg); }
.tc-btn.tf-link { text-decoration: none; display: inline-flex; align-items: center; color: var(--accent); }
.tc-btn.bad:hover { color: var(--bad); border-color: var(--border); }
.tc-btn.ok:hover { color: var(--ok); border-color: var(--border); }
.tc-act {
  flex: none;
  font-size: 10.5px;
  padding: 3px 10px;
  border-radius: 7px;
}
.tc-act.ok {
  background: var(--ok-soft);
  color: var(--ok);
  border: 1px solid var(--border);
}
.tc-act.bad {
  background: var(--bad-soft);
  color: var(--bad);
  border: 1px solid var(--border);
}
.tc-follow {
  margin-top: 9px;
  display: flex;
  gap: 8px;
}
.tc-handoff {
  margin-top: 7px;
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
}
.tc-handoff-label {
  font-size: 10.5px;
  color: var(--fg-faint);
  margin-right: 2px;
}
.ws-plan {
  border: 1px solid var(--border-faint);
  border-radius: 10px;
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.plan-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  font-size: 11px;
  color: var(--fg-dim);
}
.plan-row label { display: inline-flex; align-items: center; gap: 5px; }
.plan-input {
  width: 78px;
  padding: 4px 7px;
  border-radius: 6px;
  border: 1px solid var(--border);
  background: transparent;
  color: var(--fg);
  font-size: 11px;
}
.plan-input.plan-text { width: 190px; }
.plan-input.plan-num { width: 68px; }
.plan-meta { color: var(--fg-faint); font-size: 10.5px; }
.plan-warn { color: var(--warn); font-size: 10.5px; }
.plan-mini { padding: 2px 7px; margin-left: 6px; font-size: 10px; }
.tc-follow-input {
  flex: 1;
  padding: 6px 12px;
  border-radius: 9px;
  border: 1px solid var(--border);
  background: var(--warn-soft);
  color: var(--fg);
  font-size: 12px;
  outline: none;
}
.tc-follow-input:focus {
  border-color: var(--border-strong);
}
.tc-full {
  margin-top: 9px;
  padding: 10px 12px;
  border-radius: 10px;
  background: rgb(var(--shade) / 0.22);
  border: 1px solid var(--border-faint);
  font-size: 12px;
  line-height: 1.7;
  color: rgb(var(--ink) / 0.7);
  max-height: 320px;
  overflow-y: auto;
}

/* ---- 任务过程工作区(Manus/Devin 式 stepper + 对话流) ---- */
.ws-head {
  display: flex;
  align-items: center;
  gap: 10px;
}
.ws-title {
  flex: 1;
  min-width: 0;
  font-size: 13.5px;
  color: var(--fg);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.ws-close {
  cursor: pointer;
  color: rgb(var(--ink) / 0.35);
  padding: 2px 6px;
  border: 0;
  border-radius: 5px;
  background: transparent;
  font-size: 12px;
}
.ws-close:hover { color: var(--fg); }
.ws-steps {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 10px 12px;
  border-radius: 10px;
  background: rgb(var(--shade) / 0.18);
  border: 1px solid var(--border-faint);
  overflow-x: auto;
}
.ws-step {
  display: flex;
  align-items: center;
  gap: 7px;
  flex: none;
}
.ws-node {
  width: 20px;
  height: 20px;
  border-radius: 50%;
  border: 1px solid var(--border);
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 10px;
  color: var(--fg-faint);
  flex: none;
}
.ws-step.done .ws-node {
  background: var(--ok-soft);
  border-color: var(--border);
  color: var(--ok);
}
.ws-step.active .ws-node {
  border-color: var(--border-strong);
  color: var(--fg);
  animation: stpulse 1.2s ease-in-out infinite;
}
.ws-step.bad .ws-node {
  background: var(--bad-soft);
  border-color: var(--border);
  color: var(--bad);
}
.ws-label {
  display: flex;
  flex-direction: column;
  font-size: 11px;
  color: var(--fg-muted);
  line-height: 1.3;
}
.ws-label small {
  font-size: 9.5px;
  color: var(--fg-faint);
  font-family: var(--mono);
}
.ws-line {
  flex: 1;
  min-width: 14px;
  height: 1px;
  background: var(--border-faint);
}
.ws-line.done { background: var(--border); }
/* 过程时间线(2026-12-14): 事件驱动, 逐条显示时间/阶段/说明 */
.ws-timeline {
  padding: 8px 10px;
  border-radius: 10px;
  background: rgb(var(--shade) / 0.14);
  border: 1px solid var(--border-faint);
  max-height: 230px;
  overflow-y: auto;
}
.tl-row {
  display: grid;
  grid-template-columns: 48px 12px minmax(0, 1fr);
  gap: 6px;
  align-items: start;
  padding: 3px 0;
}
.tl-time {
  font-size: 9.5px;
  color: var(--fg-faint);
  padding-top: 1px;
}
.tl-rail {
  position: relative;
  display: flex;
  justify-content: center;
}
.tl-rail::before {
  content: "";
  position: absolute;
  top: 0;
  bottom: -7px;
  width: 1px;
  background: var(--border-faint);
}
.tl-row:last-child .tl-rail::before { display: none; }
.tl-rail i {
  position: relative;
  z-index: 1;
  width: 6px;
  height: 6px;
  margin-top: 4px;
  border-radius: 50%;
  background: var(--fg-faint);
  border: 1px solid var(--bg-card);
}
.tl-status i { background: var(--accent); }
.tl-phase i { background: var(--warn); }
.tl-turn i { background: var(--ok); }
.tl-main {
  display: flex;
  flex-direction: column;
  gap: 1px;
  min-width: 0;
  font-size: 11px;
}
.tl-main b { font-weight: 550; color: var(--fg-muted); }
.tl-main small {
  font-size: 10px;
  color: var(--fg-faint);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.tl-empty {
  padding: 6px 2px;
  font-size: 10.5px;
  color: var(--fg-faint);
}
/* 任务记忆面板 */
.ws-memory {
  padding: 9px 11px;
  border-radius: 10px;
  border: 1px solid var(--border-faint);
  background: rgb(var(--ink) / 0.02);
}
.wm-head {
  display: flex;
  align-items: baseline;
  gap: 7px;
  margin-bottom: 6px;
  font-size: 11px;
  font-weight: 550;
  color: var(--fg-muted);
}
.wm-head span { font-size: 9.5px; color: var(--fg-faint); font-weight: 400; }
.wm-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 6px;
}
.wm-cell {
  display: flex;
  flex-direction: column;
  gap: 1px;
  min-width: 0;
  padding: 5px 7px;
  border-radius: 7px;
  background: rgb(var(--shade) / 0.12);
}
.wm-cell span { font-size: 9.5px; color: var(--fg-faint); }
.wm-cell b {
  font-size: 10.5px;
  font-weight: 500;
  color: var(--fg-dim);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.wm-path {
  margin-top: 6px;
  font-size: 9.5px;
  color: var(--fg-faint);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.wm-extra {
  margin-top: 5px;
  padding-top: 5px;
  border-top: 1px solid var(--border-faint);
  font-size: 10px;
  color: var(--fg-faint);
}
.wm-line {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  line-height: 1.6;
}
.wm-dec { font-weight: 600; }
.dec-auto { color: var(--ok); }
.dec-learned { color: var(--accent); }
.dec-user { color: var(--fg); }
.dec-deferred { color: var(--warn); }
.phase-chip {
  flex: none;
  padding: 1px 7px;
  border-radius: 99px;
  border: 1px solid var(--accent-line);
  background: var(--accent-fill);
  color: var(--accent);
  font-size: 9.5px;
  font-family: var(--mono);
  animation: stpulse 1.6s ease-in-out infinite;
}
.ws-chat {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

/* ---- 对话式派发框(参考 Manus/Devin 任务框, 2026-12-04) ---- */
.composer {
  border-radius: 14px;
  padding: 12px 14px 10px;
}
.composer:focus-within {
  border-color: var(--accent-line);
  box-shadow: 0 0 0 3px var(--accent-fill);
}
.composer-row {
  display: flex;
  gap: 10px;
  align-items: flex-start;
}
.composer-spark {
  flex: none;
  color: var(--accent);
  font-size: 15px;
  margin-top: 4px;
}
.composer-input {
  flex: 1;
  min-height: 44px;
  resize: none;
  border: 0;
  outline: none;
  background: transparent;
  color: var(--fg);
  font-size: 13.5px;
  line-height: 1.6;
  font-family: inherit;
}
.composer-input::placeholder {
  color: var(--fg-faint);
}
.composer-foot {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-top: 6px;
  padding-top: 8px;
  border-top: 1px solid var(--border-faint);
}
.composer-note {
  font-size: 10.5px;
  color: var(--fg-faint);
}
.composer-more {
  font-size: 10.5px;
  color: var(--fg-faint);
  text-decoration: none;
  border-bottom: 1px dashed var(--border);
  margin-left: 4px;
  white-space: nowrap;
}
.composer-more:hover { color: var(--accent); border-color: var(--accent-line); }
.send-btn {
  margin-left: auto;
  padding: 6px 18px;
  border-radius: 10px;
  font-size: 12.5px;
  background: var(--accent);
  color: var(--on-accent);
  border: 1px solid var(--accent-line);
  font-weight: 600;
  transition: background var(--t), border-color var(--t);
}
.send-btn:hover:not(:disabled) {
  background: var(--accent-hover);
}
.send-btn:disabled {
  color: var(--fg-faint);
  background: var(--bg-elev);
  border-color: var(--border);
  font-weight: 400;
}
.composer-msg {
  margin-top: 8px;
  font-size: 11.5px;
}
.composer-msg.ok { color: var(--ok); }
.composer-msg.bad { color: var(--bad); }
/* 极简页签与页头操作: 统一中性色，不再使用旧青色 */
.tc-tabs {
  display: flex;
  align-items: center;
  gap: 4px;
  flex-wrap: wrap;
  margin-bottom: 12px;
}
.tc-tab {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 28px;
  padding: 0 9px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--fg-dim);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
  transition: background var(--t), color var(--t);
}
.tc-tab span { font-size: 10.5px; color: var(--fg-faint); }
.tc-tab:hover { background: var(--bg-hover); color: var(--fg); }
.tc-tab.on { background: var(--bg-active); color: var(--fg); font-weight: 500; }
.tc-tab.on span { color: var(--fg-muted); }
.tc-refresh { margin-left: auto; }
.tc-hbtn {
  display: inline-flex;
  align-items: center;
  height: 28px;
  padding: 0 10px;
  border: 1px solid var(--border);
  border-radius: 7px;
  background: transparent;
  color: var(--fg-muted);
  font: inherit;
  font-size: 12px;
  text-decoration: none;
  cursor: pointer;
}
.tc-hbtn:hover { background: var(--bg-hover); color: var(--fg); }
.tc-hbtn.primary { border-color: var(--accent-line); background: var(--accent-soft); color: var(--accent); font-weight: 600; }
/* beta.2 Round1: 任务搜索 + 对话记录 */
.tc-tools {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  margin-bottom: 12px;
}
.tc-search {
  position: relative;
  flex: 1;
  min-width: 220px;
  max-width: 560px;
}
.tc-search input {
  width: 100%;
  box-sizing: border-box;
  height: 34px;
  padding: 0 30px 0 11px;
  border-radius: 9px;
  border: 1px solid var(--border);
  background: var(--bg-elev);
  color: var(--fg);
  font-size: 12px;
  outline: none;
}
.tc-search input:focus { border-color: var(--accent); }
.tc-search input::placeholder { color: var(--fg-faint); }
.tc-search-x {
  position: absolute;
  right: 5px;
  top: 50%;
  transform: translateY(-50%);
  width: 24px;
  height: 24px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--fg-dim);
  font-size: 16px;
  line-height: 1;
  cursor: pointer;
}
.tc-search-x:hover { color: var(--fg); background: var(--bg-hover); }
.tc-search-meta { font-size: 11px; color: var(--fg-faint); }
.ws-filter { font-size: 12px; padding: 4px 8px; border: 1px solid var(--border-faint, #d0d7de); border-radius: 6px; background: var(--bg-card, transparent); color: inherit; }
.ws-chip { font-size: 10.5px; }
.tc-more { color: var(--fg-faint); }
.tc-err-code { color: var(--bad); }
.tc-queued-note { font-size: 10px; color: var(--warn); padding-left: 4px; }
.tc-kb-hint {
  margin-left: auto;
  font-size: 10.5px;
  color: var(--fg-faint);
  white-space: nowrap;
}
.ws-user-msg {
  max-width: 80%;
  padding: 8px 12px;
  border-radius: 14px 14px 4px 14px;
  background: var(--accent-soft);
  border: 1px solid var(--accent-line);
  font-size: 12px;
  color: var(--fg);
  white-space: pre-wrap;
}
.ws-conv {
  border: 1px solid var(--border-faint);
  border-radius: 11px;
  background: var(--bg-elev);
  padding: 10px 11px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.wc-head {
  display: flex;
  align-items: center;
  gap: 7px;
  font-size: 11.5px;
  font-weight: 600;
  color: var(--fg-muted);
}
.wc-head span { font-weight: 400; color: var(--fg-faint); font-size: 10.5px; }
.wc-turn { display: flex; flex-direction: column; gap: 6px; }
.wc-bubble {
  border: 1px solid var(--border-faint);
  border-radius: 10px;
  padding: 7px 9px;
  max-width: 96%;
}
.wc-bubble.user {
  align-self: flex-end;
  background: var(--accent-fill);
  border-color: var(--accent-line);
}
.wc-bubble.ai { align-self: flex-start; background: var(--bg-card); }
.wc-role { font-size: 10px; color: var(--fg-faint); margin-bottom: 3px; }
.wc-text { font-size: 12px; line-height: 1.7; color: var(--fg-muted); overflow-wrap: anywhere; }
.wc-bubble.user .wc-text { color: var(--fg); white-space: pre-wrap; }
.msg-link {
  color: inherit;
  text-decoration: none;
  cursor: pointer;
}
/* 快速开始示例 chips */
.quick-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.quick-label {
  font-size: 11px;
  color: rgb(var(--ink) / 0.35);
}
.quick-chip {
  font-size: 11.5px;
  padding: 4px 12px;
  border-radius: 99px;
  border: 1px dashed rgb(var(--ink) / 0.15);
  color: rgb(var(--ink) / 0.55);
  background: transparent;
  transition: all 0.15s ease;
}
.quick-chip:hover {
  border-color: var(--border-strong);
  color: var(--fg);
  border-style: solid;
}

/* 空态: 给出下一步动作, 不让页面只剩一句灰字 */
.empty-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 8px;
  padding: 56px 24px;
  text-align: center;
}
.empty-state b {
  font-size: 14px;
  font-weight: 600;
  color: var(--fg);
}
.empty-state p {
  max-width: 430px;
  margin: 0;
  font-size: 12px;
  line-height: 1.7;
  color: var(--fg-dim);
}
.empty-actions {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 8px;
  margin-top: 10px;
}
.empty-primary,
.empty-ghost {
  padding: 6px 14px;
  border-radius: 8px;
  font-size: 12px;
  cursor: pointer;
}
.empty-primary {
  color: var(--on-accent);
  background: var(--accent);
  border: 1px solid var(--accent-line);
  font-weight: 600;
}
.empty-ghost {
  color: var(--fg-muted);
  background: transparent;
  border: 1px solid var(--border);
}
.empty-ghost:hover {
  color: var(--fg);
  border-color: var(--border-strong);
}
/* NF-12 首单引导：空态里左对齐、限宽居中，不干扰其它空态按钮 */
.ftg-empty {
  max-width: 480px;
  width: 100%;
  margin: 0 auto;
  text-align: left;
}

/* P1-D: 有界编排流水线弹窗（自动适配亮/暗主题） */
.pipe-mask {
  position: fixed; inset: 0; z-index: 1200;
  background: rgb(0 0 0 / .48);
  display: flex; align-items: center; justify-content: center;
  padding: 16px;
}
.pipe-modal {
  width: 640px; max-width: 100%; max-height: 88vh; overflow: auto;
  background: var(--bg-elev); border: 1px solid var(--border-strong);
  border-radius: 14px; padding: 16px 18px;
  box-shadow: var(--shadow-pop);
  display: flex; flex-direction: column; gap: 12px;
}
.pipe-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 10px; }
.pipe-head b { font-size: 15px; color: var(--fg); }
.pipe-sub { margin: 3px 0 0; font-size: 12px; color: var(--fg-dim); }
.pipe-x {
  border: 0; background: transparent; color: var(--fg-dim);
  font-size: 20px; line-height: 1; cursor: pointer; padding: 2px 6px;
}
.pipe-x:hover { color: var(--fg); }
.pipe-body { display: flex; flex-direction: column; gap: 10px; }
.pipe-presets { display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 8px; }
.pipe-preset {
  text-align: left; padding: 10px 11px; border-radius: 10px;
  border: 1px solid var(--border); background: var(--bg-card);
  color: var(--fg); cursor: pointer; display: flex; flex-direction: column; gap: 4px;
}
.pipe-preset.on { border-color: var(--accent); background: var(--accent-soft, rgb(var(--ink) / .05)); }
.pipe-preset b { font-size: 12.5px; }
.pipe-preset small { font-size: 11px; color: var(--fg-dim); line-height: 1.45; }
.pipe-input, .pipe-repo {
  width: 100%; padding: 8px 10px; border-radius: 9px;
  border: 1px solid var(--border); background: var(--bg-card);
  color: var(--fg); font: inherit; font-size: 12.5px;
}
.pipe-row { display: flex; gap: 10px; flex-wrap: wrap; }
.pipe-field { flex: 1 1 220px; display: flex; flex-direction: column; gap: 4px; min-width: 0; }
.pipe-field label { font-size: 11.5px; color: var(--fg-dim); }
.pipe-field :deep(.mp), .pipe-field :deep(.mp-btn) { width: 100%; justify-content: space-between; }
.pipe-foot { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; }
.pipe-hint { font-size: 11px; color: var(--fg-faint); }
.pipe-go {
  border: 1px solid var(--accent-line); background: var(--accent); color: var(--on-accent);
  font-weight: 600; font-size: 12.5px; padding: 7px 14px; border-radius: 9px; cursor: pointer;
}
.pipe-go:disabled { opacity: .45; cursor: default; }
.pipe-runs { border-top: 1px solid var(--border-faint); padding-top: 10px; display: flex; flex-direction: column; gap: 6px; }
.pipe-runs-title { font-size: 11.5px; color: var(--fg-dim); font-weight: 600; }
.pipe-run-row {
  display: flex; align-items: center; gap: 8px; flex-wrap: wrap;
  padding: 6px 9px; border-radius: 8px; background: var(--bg-card);
  border: 1px solid var(--border-faint); font-size: 12px;
}
.pipe-meta { color: var(--fg-dim); font-size: 11px; }
.pipe-badge, .pipe-verdict {
  font-size: 10.5px; padding: 1px 7px; border-radius: 999px;
  border: 1px solid var(--border); font-family: var(--mono);
}
.pipe-verdict.APPROVE { color: var(--ok); border-color: var(--ok); }
.pipe-verdict.REVISE { color: var(--warn); border-color: var(--warn); }

/* 2026-12-28 小屏任务卡：标题/元信息/待处理提示换行，操作按钮不再浮在内容上 */
.tc-confirm-ops {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex: none;
}
@media (max-width: 720px) {
  .task-card {
    display: flex;
    flex-direction: column;
    padding: 11px 12px;
  }
  .tc-head {
    flex-wrap: wrap;
    align-items: flex-start;
    gap: 6px 8px;
  }
  .tc-title {
    flex: 1 1 120px;
    white-space: normal;
    overflow: visible;
    text-overflow: clip;
    line-height: 1.45;
  }
  .tc-confirm-ops {
    order: 2;
    flex: 1 1 100%;
    justify-content: flex-start;
  }
  .tc-meta {
    order: 3;
    flex: 1 1 100%;
    flex-wrap: wrap;
    gap: 4px 6px;
    line-height: 1.6;
  }
  .tc-need {
    flex-wrap: wrap;
    align-items: flex-start;
    gap: 5px 8px;
  }
  .tc-need-text {
    order: 3;
    flex: 1 1 100%;
    white-space: normal;
    line-height: 1.55;
  }
  .tc-need-guide {
    order: 1;
    margin-left: auto;
    text-align: right;
  }
  .tc-need-ops {
    order: 4;
    width: 100%;
    margin-top: 2px;
  }
  .tc-need > .tc-partial { order: 5; width: 100%; }
  .tc-follow { flex-wrap: wrap; }
  .tc-follow-input { min-width: 0; flex: 1 1 140px; }
  .tc-ops {
    position: static;
    order: 99;
    display: flex;
    justify-content: flex-end;
    flex-wrap: wrap;
    margin-top: 8px;
  }
  .tc-need, .tc-opts, .tc-sub, .tc-id, .tc-follow, .tc-handoff,
  .tc-full, .ws, .tc-partial { order: 1; }
  .tc-sub { white-space: normal; overflow-wrap: anywhere; }
  .ws { padding: 10px; }
  .ws-head { flex-wrap: wrap; }
  .tc-tabs { gap: 2px; margin-bottom: 10px; }
  .tc-tab { height: 26px; padding: 0 7px; }
  .tc-tools { margin-bottom: 10px; }
  .tc-kb-hint { display: none; }
  .tc-search { min-width: 0; max-width: none; }
}
</style>
