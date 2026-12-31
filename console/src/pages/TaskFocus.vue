<template>
  <div class="tf-page">
    <!-- 左：任务侧栏（进行中/需处理/最近） -->
    <aside class="tf-rail" aria-label="任务切换">
      <div class="tf-rail-head">
        <b>任务</b>
        <button type="button" class="tf-rail-new" title="去首页新建任务"
                @click="router.push('/home')">＋ 新建</button>
      </div>
      <div class="tf-rail-scroll">
        <section v-if="activeList.length">
          <div class="tf-rail-label">进行中 / 需处理 <span>{{ activeList.length }}</span></div>
          <button v-for="t in activeList" :key="t.task_id" type="button"
                  class="tf-rail-row" :class="{ on: t.task_id === taskId }"
                  @click="selectTask(t.task_id)">
            <span class="tf-rdot" :class="dotCls(t.status)"></span>
            <span class="tf-rmain">
              <b>{{ taskTitle(t) }}</b>
              <small>
                {{ agentLabel(t.active_agent || t.agent) }} · {{ phaseLabel(t) }}
                <template v-if="needsAction(t)"> · {{ needLabel(t) }}</template>
              </small>
            </span>
            <span v-if="isRunning(t)" class="tf-rtime">{{ liveElapsed(t.created_ts || t.ts) }}</span>
          </button>
        </section>
        <section v-if="recentList.length">
          <div class="tf-rail-label">最近</div>
          <button v-for="t in recentList" :key="t.task_id" type="button"
                  class="tf-rail-row" :class="{ on: t.task_id === taskId }"
                  @click="selectTask(t.task_id)">
            <span class="tf-rdot" :class="dotCls(t.status)"></span>
            <span class="tf-rmain">
              <b>{{ taskTitle(t) }}</b>
              <small>{{ agentLabel(t.active_agent || t.agent) }} · {{ statusLabel(t.status) }}<template v-if="(t.lifecycle || 'open') === 'closed'"> · 已归档</template></small>
            </span>
            <span class="tf-rtime">{{ relTime(t.ts || t.updated_ts) }}</span>
          </button>
        </section>
        <div v-if="!loading && !tasks.length" class="tf-rail-empty">
          还没有任务
          <button type="button" @click="router.push('/home')">去首页发一个 →</button>
        </div>
      </div>
    </aside>

    <!-- 右：单任务聚焦线程 -->
    <section class="tf-main" aria-label="任务跟进">
      <div v-if="loading && !task" class="tf-state">
        <span class="tf-spin" aria-hidden="true"></span> 正在加载任务…
      </div>
      <div v-else-if="error" class="tf-state bad">
        <b>无法加载任务</b>
        <p>{{ error }}</p>
        <button type="button" @click="load()">重试</button>
      </div>
      <div v-else-if="!task" class="tf-state">
        <b>没有找到这个任务</b>
        <p class="mono">{{ taskId }}</p>
        <button type="button" @click="router.push('/tasks')">返回任务中心</button>
      </div>

      <template v-else>
        <header class="tf-head">
          <button type="button" class="tf-back" title="返回任务中心列表"
                  @click="router.push('/tasks')">← 任务中心</button>
          <div class="tf-head-title">
            <h1 :title="maskPaths(task.prompt)">{{ taskTitle(task, 80) }}</h1>
            <div class="tf-head-sub">
              <span class="tf-agent">{{ agentLabel(task.active_agent || task.agent) }}</span>
              <span v-if="task.model" class="tf-meta-pill">{{ task.model }}</span>
              <span v-if="task.effort" class="tf-meta-pill">推理 {{ task.effort }}</span>
              <span v-if="task.version_untested" class="tf-meta-pill"
                    :title="task.version_untested.note || '执行体版本未验证'">版本待验证</span>
              <span class="tf-head-id mono" :title="task.task_id">{{ task.task_id }}</span>
            </div>
          </div>
          <div class="tf-head-status">
            <span class="tf-st-pill" :class="'st-' + task.status">
              <i v-if="isRunning(task)" class="tf-st-dot"></i>{{ statusLabel(task.status) }}
            </span>
            <span v-if="task.phase && !terminal(task.status)" class="tf-phase-pill">{{ phaseLabel(task) }}</span>
            <span v-if="!terminal(task.status)" class="tf-elapsed"
                  :title="'开始于 ' + fmtClock(task.created_ts || task.ts)">
              {{ liveElapsed(task.created_ts || task.ts) }}
            </span>
          </div>
          <div class="tf-head-ops">
            <button v-if="task.status === 'running' || task.status === 'dispatching'"
                    type="button" class="tf-op" :disabled="!!opsBusy"
                    @click="doControl('pause')">⏸ 暂停</button>
            <button v-if="task.status === 'paused'" type="button" class="tf-op ok"
                    :disabled="!!opsBusy" @click="doControl('resume')">▶ 继续</button>
            <button v-if="['queued','dispatching','running'].includes(task.status)"
                    type="button" class="tf-op bad" :disabled="!!opsBusy"
                    @click="doControl('stop')">■ 停止</button>
            <button v-if="task.reply" type="button" class="tf-op"
                    title="复制本任务最新回复" @click="copyReply">
              {{ copied ? '✓ 已复制' : '复制回复' }}
            </button>
            <button v-if="task.task_id" type="button" class="tf-op"
                    title="导出本任务 Markdown 报告（任务、回复、产物清单）"
                    :disabled="reportBusy" @click="downloadReport('md')">
              {{ reportBusy ? '导出中…' : '导出报告' }}
            </button>
            <button v-if="task.task_id" type="button" class="tf-op"
                    data-testid="tf-export-html"
                    title="导出本任务 HTML 报告（自包含、离线可看）"
                    :disabled="reportBusy" @click="downloadReport('html')">
              导出 HTML
            </button>
          </div>
        </header>

        <div ref="scrollRef" class="tf-scroll" @scroll="onScroll">
          <div class="tf-body">
            <!-- 需处理 / 错误：内联在主线程顶部 -->
            <div v-if="needsAction(task)" class="tf-need">
              <div class="tf-need-head">
                <span class="tf-need-badge">{{ needLabel(task) }}</span>
                <b>{{ needReason(task) }}</b>
              </div>
              <p class="tf-need-guide">{{ needGuide(task) }}</p>
              <div v-if="task.status === 'confirm'" class="tf-need-ops">
                <button type="button" class="tf-op ok" :disabled="confirmBusy"
                        @click="doConfirm(true)">✓ 确认执行</button>
                <button type="button" class="tf-op bad" :disabled="confirmBusy"
                        @click="doConfirm(false)">✖ 拒绝</button>
              </div>
              <div v-if="isUncertain(task)" class="tf-need-ops">
                <button type="button" class="tf-op ok" :disabled="!!uncertainBusy"
                        @click="doUncertain('accept')">✓ 按完成处理</button>
                <button type="button" class="tf-op" :disabled="!!uncertainBusy"
                        @click="doUncertain('recollect')">↻ 重新采集</button>
                <button type="button" class="tf-op" :disabled="!!uncertainBusy"
                        @click="doUncertain('retry')">↺ 重试</button>
                <span v-if="uncertainBusy" class="tf-need-guide">处理中…</span>
              </div>
              <details v-if="isUncertain(task) && task.keep_partial"
                       class="tf-partial">
                <summary>已采集的部分正文（{{ task.keep_partial.length }} 字）</summary>
                <pre>{{ maskPaths(task.keep_partial) }}</pre>
              </details>
              <div v-if="(task.fork_options || []).length" class="tf-fork-opts">
                <span v-for="(o, i) in task.fork_options" :key="i" class="tf-fork-opt">
                  <b>{{ i + 1 }}</b>{{ maskPaths(o) }}
                </span>
              </div>
            </div>
            <div v-if="task.error_code && !isUncertain(task)" class="tf-error">
              <b>{{ task.error_code }}<template v-if="task.error_label"> · {{ task.error_label }}</template></b>
              <span>{{ maskPaths(task.error_hint || task.reply || '') }}</span>
              <div v-if="errorActions(task).length" class="tf-error-ops">
                <button v-for="(act, ai) in errorActions(task)"
                        :key="act.action + ai" type="button" class="tf-op"
                        :class="{ primary: act.primary }"
                        @click="doErrorAction(task, act)">{{ act.label }}</button>
              </div>
            </div>
            <FirstTaskGuide
              v-if="showFirstAid(task)" compact :task="task"
              :show-actions="!errorActions(task).length"
              @action="(k, meta) => onFirstAidAction(k, meta)" />
            <div v-if="task.route_reason" class="tf-route" :title="maskPaths(task.route_reason)">
              {{ maskPaths(task.route_reason) }}
            </div>
            <!-- P1-D: Git Worktree 隔离改动审阅卡片（仅当本任务启用 worktree 隔离时出现） -->
            <details v-if="task.worktree && task.worktree.worktree_path"
                     class="tf-wt" @toggle="onWtToggle">
              <summary class="tf-wt-sum">
                <span>Git Worktree 隔离 · {{ task.worktree.branch || 'detached' }}</span>
                <span v-if="wtInfo && wtInfo.dirty" class="tf-wt-tag">
                  {{ (wtInfo.changed_files || []).length }} 个文件改动
                  <template v-if="wtInfo.added_lines || wtInfo.deleted_lines">
                    (+{{ wtInfo.added_lines }} / -{{ wtInfo.deleted_lines }})
                  </template>
                </span>
                <span v-else-if="wtInfo" class="tf-wt-tag clean">无未应用改动</span>
              </summary>
              <div class="tf-wt-body">
                <div v-if="wtLoading" class="tf-wt-muted">读取工作树变更中…</div>
                <div v-else-if="wtErr" class="tf-wt-err">{{ wtErr }}</div>
                <template v-else-if="wtInfo">
                  <div v-if="(wtInfo.changed_files || []).length || (wtInfo.untracked_files || []).length" class="tf-wt-files">
                    <span v-for="f in (wtInfo.changed_files || [])" :key="'c-' + f" class="tf-wt-file">{{ f }}</span>
                    <span v-for="f in (wtInfo.untracked_files || [])" :key="'u-' + f" class="tf-wt-file untracked">? {{ f }}</span>
                  </div>
                  <pre v-if="wtInfo.diff_preview" class="tf-wt-diff">{{ maskPaths(wtInfo.diff_preview) }}</pre>
                  <div class="tf-wt-ops">
                    <button type="button" class="tf-op" :disabled="!!wtBusy"
                            @click="doWtApply(true)">校验补丁（Dry-Run）</button>
                    <button type="button" class="tf-op primary" :disabled="!!wtBusy || !wtInfo.dirty"
                            @click="doWtApply(false)">应用到主仓库</button>
                    <button type="button" class="tf-op bad" :disabled="!!wtBusy"
                            @click="doWtRemove">清理工作树</button>
                  </div>
                </template>
              </div>
            </details>
            <div v-if="task.compare && task.compare.status === 'running'"
                 class="tf-compare-run">
              <b>对比轮进行中</b>
              <span>{{ compareProgress(task) }}</span>
            </div>
            <div v-else-if="task.compare && task.compare.status === 'failed'"
                 class="tf-error">
              <b>对比轮失败</b>
              <span>{{ maskPaths(task.compare.error || '两个执行体都没有返回结果') }}</span>
            </div>
            <!-- 多 Agent 复核 v1：任务完成后由另一个执行体只读复核当前结果 -->
            <div v-if="task.review" class="tf-review" :class="reviewClass(task.review)">
              <div class="tf-review-head">
                <span class="tf-review-badge">独立复核</span>
                <b>{{ agentLabel(task.review.reviewer) }}</b>
                <span class="tf-review-sub">只读检查 {{ agentLabel(task.review.primary || task.active_agent || task.agent) }} 的结果</span>
                <span v-if="task.review.seconds" class="tf-review-time">{{ task.review.seconds }}s</span>
              </div>
              <template v-if="task.review.status === 'running'">
                <div class="tf-review-body">正在复核，不改动文件…</div>
              </template>
              <template v-else-if="task.review.status === 'failed'">
                <div class="tf-review-body">复核失败：{{ maskPaths(task.review.error || '另一个执行体没有返回结果') }}</div>
                <div class="tf-review-ops">
                  <button v-if="!isArchived()" type="button" class="tf-op"
                          :disabled="reviewBusy" @click="retryReview(task.review)">重试复核</button>
                </div>
              </template>
              <template v-else>
                <div class="tf-review-verdict">{{ reviewVerdictLabel(task.review) }}</div>
                <div v-if="task.review.findings" class="tf-review-findings">{{ maskPaths(task.review.findings) }}</div>
                <div v-if="task.review.verdict === 'fail' && !isArchived()" class="tf-review-ops">
                  <button type="button" class="tf-op" title="把复核意见填入下方输入框，可编辑后发送"
                          @click="fillReviewRework(task.review)">填入回修</button>
                </div>
              </template>
            </div>

            <!-- 对话轮次 -->
            <section class="tf-section" aria-label="对话记录">
              <div class="tf-section-head">
                <span>任务对话</span>
                <small>{{ conversation.length }} 轮 · 第 {{ task.turns || 1 }} 轮</small>
              </div>
              <div v-if="conversation.length" class="tf-conv">
                <div v-for="row in conversation" :key="'c-' + row.turn" class="tf-turn">
                  <div v-if="row.prompt" class="tf-bubble user">
                    <div class="tf-role">你 · 第 {{ row.turn }} 轮</div>
                    <div class="tf-btext">{{ maskPaths(row.prompt) }}</div>
                  </div>
                  <div v-if="row.reply" class="tf-bubble ai"
                       :class="{ compare: row.kind === 'compare' }">
                    <div class="tf-role">
                      <span v-if="row.kind === 'compare'" class="tf-compare-badge"
                            title="对比轮：同一问题串行发给两个执行体，各答一次">对比轮</span>
                      {{ agentLabel(row.agent || task.active_agent || task.agent) }}<span
                        v-if="row.model"> · {{ row.model }}</span> · 第 {{ row.turn }} 轮
                      <small v-if="row.seconds"> · {{ row.seconds }}s</small>
                    </div>
                    <div class="tf-btext conv-md" v-html="renderMd(maskPaths(row.reply))"></div>
                    <div v-if="row.kind === 'compare' && (!isArchived() || isAdopted(row))"
                         class="tf-compare-ops">
                      <span v-if="isAdopted(row)" class="tf-compare-adopted"
                            title="这一轮回答已设为当前结论">已采用</span>
                      <button v-else-if="!isArchived()" type="button" class="tf-op ok"
                              title="采用这一轮回答作为当前结论"
                              @click="adoptCompare(row)">采用此答</button>
                    </div>
                  </div>
                </div>
              </div>
              <div v-else class="tf-empty-line">还没有回复文本。</div>
            </section>

            <!-- 2026-12-28 结果工作区：超长回复全文工件（按轮次查看/复制/下载） -->
            <section v-if="artifacts.length || replyTruncated" class="tf-section tf-artifacts"
                     aria-label="结果产物">
              <div class="tf-section-head">
                <span>结果产物</span>
                <small>{{ replyTruncated ? '回复超过摘要上限，完整内容已保存为本机工件' : '完整结果工件' }}</small>
              </div>
              <div v-if="replyTruncated && !artifacts.length" class="tf-art-note">
                当前只显示摘要（{{ (task.reply || '').length }} / {{ task.reply_chars }} 字），完整结果暂不可用。
              </div>
              <div v-for="a in artifacts" :key="'art-' + a.turn" class="tf-art-row">
                <button type="button" class="tf-art-head"
                        :aria-expanded="artOpen && artTurn === a.turn"
                        @click="toggleArtifact(a.turn)">
                  <span class="tf-art-title">第 {{ a.turn }} 轮完整结果</span>
                  <span class="tf-art-meta mono">{{ a.chars || '—' }} 字</span>
                  <span class="tf-art-caret">{{ artOpen && artTurn === a.turn ? '收起 ⌃' : '展开 ⌄' }}</span>
                </button>
                <div v-if="artOpen && artTurn === a.turn" class="tf-art-body">
                  <div v-if="artBusy" class="tf-art-loading">正在读取完整结果…</div>
                  <InlineNotice v-else-if="artErr" type="error" title="读取完整结果失败"
                                :message="artErr" action-text="重试" @action="loadArtifact(a.turn)" />
                  <template v-else-if="artByTurn[a.turn]">
                    <div class="tf-art-ops">
                      <span class="tf-art-chars mono">{{ artByTurn[a.turn].chars }} 字</span>
                      <button type="button" class="tf-op" @click="copyArtifact(a)">复制全文</button>
                      <button type="button" class="tf-op" @click="downloadArtifact(a)">下载 .md</button>
                    </div>
                    <pre class="tf-art-text">{{ artByTurn[a.turn].text }}</pre>
                  </template>
                </div>
              </div>
              <div class="tf-report-row">
                <span>任务报告</span>
                <button type="button" class="tf-op" :disabled="reportBusy"
                        @click="downloadReport('md')">导出 .md</button>
                <button type="button" class="tf-op" :disabled="reportBusy"
                        @click="downloadReport('json')">导出 .json</button>
              </div>
            </section>

            <!-- 排队中的跟进 -->
            <section v-if="(task.follow_ups || []).length" class="tf-section" aria-label="排队中的跟进">
              <div class="tf-section-head"><span>排队中的跟进</span><small>本轮结束后自动发送</small></div>
              <div v-for="(f, i) in task.follow_ups" :key="'f-' + i" class="tf-queued">
                <span class="tf-queued-tag">待续发</span>
                <span>{{ maskPaths(f) }}</span>
              </div>
            </section>

            <!-- 思考 / 执行状态（类 Agent thinking 可收缩行）：运行中显示动态省略号；
                 完成后自动收起成摘要，点击可展开时间线 -->
            <section v-if="showProcess(task)" class="tf-thinking"
                     :class="['is-' + thinkState(task), { open: processOpen }]"
                     aria-label="执行状态">
              <button type="button" class="tf-think-head" :aria-expanded="processOpen"
                      :title="processOpen ? '收起执行过程' : '展开执行过程'"
                      @click="processOpen = !processOpen">
                <span class="tf-think-ic" aria-hidden="true">
                  <span v-if="isThinking(task)" class="tf-think-dots"><i></i><i></i><i></i></span>
                  <span v-else>{{ thinkGlyph(task) }}</span>
                </span>
                <span class="tf-think-main">
                  <b>{{ thinkingTitle(task) }}</b>
                  <small>{{ thinkingSummary(task) }}</small>
                </span>
                <span class="tf-think-caret">{{ processOpen ? '收起 ⌃' : '展开 ⌄' }}</span>
              </button>
              <div v-if="processOpen" class="tf-think-body">
                <div v-if="(task.events || []).length" class="tf-timeline">
                  <div v-for="(ev, i) in (task.events || [])" :key="'e-' + i"
                       class="tf-tl-row" :class="'k-' + (ev.kind || 'info')">
                    <span class="tf-tl-time mono">
                      {{ fmtClock(ev.ts) }}
                      <small v-if="eventDelta(ev, i)" class="tf-tl-delta">{{ eventDelta(ev, i) }}</small>
                    </span>
                    <span class="tf-tl-rail"><i></i></span>
                    <span class="tf-tl-main">
                      <b>{{ ev.label }}</b>
                      <small v-if="ev.detail">{{ maskPaths(ev.detail) }}</small>
                    </span>
                  </div>
                </div>
                <div v-else class="tf-empty-line">
                  还没有过程记录；当前状态：{{ phaseLabel(task) }}
                </div>
              </div>
            </section>

            <details class="tf-info">
              <summary>任务信息</summary>
              <div class="tf-info-grid">
                <div><span>轮次 / 跟进</span><b>{{ task.turns || 1 }} 轮 · {{ task.followups_queued || 0 }} 条排队</b></div>
                <div><span>执行体 / 模型</span><b>{{ agentLabel(task.active_agent || task.agent) }}<template v-if="task.model"> · {{ task.model }}</template></b></div>
                <div><span>生命周期</span><b>{{ (task.lifecycle || 'open') === 'closed' ? '已归档' : '进行中/未归档' }}</b></div>
                <div><span>任务记忆</span><b>{{ memoryLabel(task) }}</b></div>
              </div>
              <div v-if="task.memory && task.memory.path" class="tf-info-path mono"
                   :title="task.memory.path">{{ maskPaths(task.memory.path) }}</div>
            </details>
          </div>
        </div>

        <button v-if="showJump" type="button" class="tf-jump" @click="scrollToBottom">↓ 最新</button>

        <!-- 底部粘性跟进输入框 -->
        <footer class="tf-composer">
          <template v-if="showContinue(task)">
            <!-- B3-05 多执行体参与 v1: 接力(现有 handoff)/对比(串行两个执行体) -->
            <div class="tf-part-bar">
              <button type="button" class="tf-op" :aria-expanded="partOpen"
                      aria-label="用另一个执行体复核、接力或对比当前任务"
                      title="复核：只读检查结果；接力：换一个执行体接着做；对比：两个执行体各答一次再选"
                      @click="partOpen = !partOpen">＋ 多执行体</button>
              <div v-if="partOpen" class="tf-part-panel" role="region"
                   aria-label="用另一个执行体复核、接力或对比当前任务">
                <div class="tf-part-head">
                  <b>其他执行体</b>
                  <button type="button" class="tf-at-x"
                          aria-label="关闭执行体面板"
                          @click="partOpen = false">×</button>
                </div>
                <p class="tf-part-help">
                  <b>复核</b>：只读检查当前结果是否满足原任务。<b>接力</b>：换它接着做当前任务。<b>对比</b>：两个执行体各答一次，再选一个继续。
                  <br />不需要先配置角色或任务类型：任务完成后点“复核”，当前任务就是作者，所选执行体就是复核者。
                </p>
                <label class="tf-part-check">
                  <input v-model="compareIncludeContext" type="checkbox" />
                  对比时附带当前任务上下文（原任务 + 上一轮摘要）
                </label>
                <div v-for="a in partCandidates" :key="a.name" class="tf-part-row">
                  <span class="tf-part-name">{{ a.label }}</span>
                  <span class="tf-part-desc">{{ a.desc }}</span>
                  <button type="button" class="tf-op"
                          title="只读复核当前结果，不改文件"
                          :disabled="reviewBusy || task.status !== 'done' || !task.reply || isArchived()"
                          @click="pickReview(a)">复核</button>
                  <button type="button" class="tf-op"
                          title="把当前任务交给它继续"
                          @click="pickRelay(a)">接力</button>
                  <button type="button" class="tf-op ok"
                          title="两个执行体各答一次"
                          :disabled="compareBusy" @click="pickCompare(a)">对比</button>
                </div>
                <p v-if="!partCandidates.length" class="tf-empty-line">
                  没有其他可用执行体
                </p>
              </div>
            </div>
            <!-- @ 执行体面板(2026-12-21): 跟进里输入 @ 可换执行体接力(发送时确认) -->
            <AgentMentionPanel v-if="atOpen" class="tf-at-panel" :items="atMatches"
                               :selected="atSel"
                               @pick="pickFuAgent" @hover="i => (atSel = i)" />
            <div v-if="mentionTarget" class="tf-at-chip">
              <span>发送时转交
                <b>{{ agentLabel(mentionTarget) }}</b> 接力（需确认）</span>
              <button type="button" class="tf-at-x" aria-label="取消接力"
                      @click="mentionTarget = ''">×</button>
            </div>
            <textarea ref="fuTa" v-model="fuText" rows="1" class="tf-input"
                      aria-label="任务跟进输入"
                      aria-describedby="tf-composer-hint"
                      :placeholder="followPlaceholder(task)"
                      :disabled="fuBusy"
                      @keydown="onFuKeydown"
                      @input="onFuInput" @click="syncFuCaret" @keyup="syncFuCaret"
                      @keydown.enter.exact="onSendKey"
                      @keydown.enter.shift.stop></textarea>
            <button type="button" class="tf-send" :disabled="!fuText.trim() || fuBusy"
                    @click="doFollowUp">{{ fuBusy ? '发送中…' : '发送 →' }}</button>
            <div id="tf-composer-hint" class="tf-composer-hint">
              继续：同执行体、同会话；执行中提交会排队，本轮结束后发送。
              输入 @ 或点「＋ 接力 / 对比」切换执行体。
              <router-link class="tf-keys-link" :to="{ path: '/help', query: { section: 'keys' } }"
                           title="打开帮助页的输入语法与快捷键（非输入态按 ?）">快捷键 ?</router-link>
            </div>
          </template>
          <div v-else class="tf-composer-off">
            <template v-if="(task.lifecycle || 'open') === 'closed'">
              任务已归档，不能继续。可在 <router-link to="/tasks">任务中心</router-link> 查看历史。
            </template>
            <template v-else>
              当前状态「{{ statusLabel(task.status) }}」，请先处理上方提示后再继续。
            </template>
          </div>
        </footer>
      </template>
    </section>
  </div>
</template>

<script setup>
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { api } from '../api.js'
import { toast, showError, confirmAction } from '../feedback.js'
import { track, errorCode } from '../analytics.js'
import AgentMentionPanel from '../components/AgentMentionPanel.vue'
import InlineNotice from '../components/InlineNotice.vue'
import FirstTaskGuide from '../components/FirstTaskGuide.vue'
import { hasFirstAid } from '../utils/firstAid.js'
import {
  mentionQuery, removeMention, filterAgentChoices,
  loadRecentAgents, rememberAgent, orderByRecent, agentStateOfPhase
} from '../utils/mention.js'
import {
  statusLabel, phaseLabel
} from '../utils/taskStatus.js'
import { explainError, serverError } from '../utils/errors.js'
import { relTime, dur, fmtClock } from '../utils/fmt.js'
import { agentLabel } from '../utils/agents.js'
import { maskPaths } from '../utils/text.js'

const route = useRoute()
const router = useRouter()
const tasks = ref([])
const loading = ref(true)
const error = ref('')
const opError = ref('')
const fuText = ref('')
const fuBusy = ref(false)
const copied = ref(false)
const opsBusy = ref('')
const confirmBusy = ref(false)
const uncertainBusy = ref('')
const nowTs = ref(Date.now() / 1000)
const scrollRef = ref(null)
const atBottom = ref(true)
const showJump = ref(false)
// 执行状态默认收缩；用户手动展开后保持，任务结束/切换任务时自动收起
const processOpen = ref(false)

const taskId = computed(() => String(route.params.id || ''))
const task = computed(() => tasks.value.find(t => t.task_id === taskId.value) || null)
// 2026-12-28 结果产物：列出全文工件，按需懒加载，不进入 3s 轮询
const artOpen = ref(false)
const artTurn = ref(null)
const artBusy = ref(false)
const artErr = ref('')
const artByTurn = ref({})
const reportBusy = ref(false)
const artifacts = computed(() => {
  const t = task.value
  if (!t) return []
  if (Array.isArray(t.reply_artifacts) && t.reply_artifacts.length) {
    return t.reply_artifacts.slice().sort((a, b) => Number(b.turn || 0) - Number(a.turn || 0))
  }
  if (t.reply_artifact) {
    return [{ turn: t.reply_artifact_turn || 1, path: t.reply_artifact, chars: t.reply_chars || 0 }]
  }
  return []
})
const replyTruncated = computed(() => {
  const t = task.value
  if (!t) return false
  return Number(t.reply_chars || 0) > String(t.reply || '').length
})
async function loadArtifact(turn) {
  if (!task.value || turn === null || turn === undefined) return
  if (artByTurn.value[turn]) return
  const tid = task.value.task_id
  artBusy.value = true
  artErr.value = ''
  try {
    const r = await api.taskArtifact(tid, turn)
    if (!task.value || task.value.task_id !== tid) return
    if (!r || r.ok === false) throw new Error((r && r.message) || '完整结果读取失败')
    artByTurn.value = { ...artByTurn.value, [turn]: { text: r.text || '', chars: r.chars || (r.text || '').length } }
  } catch (e) {
    if (task.value && task.value.task_id === tid) {
      artErr.value = explainError(e, '完整结果读取失败').message
    }
  } finally {
    if (task.value && task.value.task_id === tid) artBusy.value = false
  }
}
function toggleArtifact(turn) {
  if (artOpen.value && artTurn.value === turn) { artOpen.value = false; return }
  artOpen.value = true
  artTurn.value = turn
  loadArtifact(turn)
}
async function copyArtifact(a) {
  const item = artByTurn.value[a.turn]
  if (!item) return
  const ok = await copyText(item.text || '')
  toast(ok ? '已复制完整结果' : '复制失败，请手动选择文本', ok ? 'success' : 'error')
}
function downloadArtifact(a) {
  const item = artByTurn.value[a.turn]
  if (!item) return
  try {
    const blob = new Blob([item.text || ''], { type: 'text/markdown;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    const safeId = String(task.value.task_id || 'task').replace(/[^A-Za-z0-9._-]+/g, '_').slice(0, 40)
    link.download = `task-${safeId}-turn-${a.turn}.md`
    document.body.appendChild(link)
    link.click()
    link.remove()
    setTimeout(() => URL.revokeObjectURL(url), 1500)
  } catch {
    toast('下载失败，请复制全文', 'error')
  }
}
watch(taskId, () => {
  artOpen.value = false
  artTurn.value = null
  artBusy.value = false
  artErr.value = ''
  artByTurn.value = {}
})

const activeList = computed(() =>
  tasks.value
    .filter(t => (t.lifecycle || 'open') !== 'closed' && ['queued', 'dispatching',
      'running', 'awaiting_input', 'confirm', 'pending', 'paused'].includes(t.status))
    .sort((a, b) => (b.created_ts || b.ts || 0) - (a.created_ts || a.ts || 0)))
const recentList = computed(() =>
  tasks.value
    .filter(t => (t.lifecycle || 'open') === 'closed'
      || ['done', 'failed', 'cancelled'].includes(t.status))
    .sort((a, b) => (b.ts || b.updated_ts || 0) - (a.ts || a.updated_ts || 0))
    .slice(0, 12))

function isRunning(t) { return ['queued', 'dispatching', 'running'].includes(t.status) }
function isArchived() { return (task.value && (task.value.lifecycle || 'open')) === 'closed' }
function terminal(s) { return ['done', 'failed', 'cancelled'].includes(s) }
function showProcess(t) {
  if (!t) return false
  if ((t.events || []).length) return true
  return !terminal(t.status) || t.status === 'failed'
}
function isThinking(t) {
  if (!t || terminal(t.status) || t.status === 'paused' || needsAction(t)) return false
  return ['queued', 'pending', 'confirm', 'dispatching', 'running',
    'awaiting_input'].includes(t.status)
}
function thinkState(t) {
  if (!t) return 'idle'
  if (t.status === 'done') return 'done'
  if (t.status === 'failed') return 'failed'
  if (t.status === 'cancelled') return 'stopped'
  if (t.status === 'paused') return 'paused'
  if (needsAction(t)) return 'warn'
  return 'run'
}
function thinkGlyph(t) {
  return { done: '✓', failed: '!', stopped: '■', paused: '⏸', warn: '!' }[
    thinkState(t)] || '·'
}
function thinkingTitle(t) {
  if (!t) return ''
  if (t.status === 'done') return '已完成'
  if (t.status === 'failed') return '执行没有完成'
  if (t.status === 'cancelled') return '已取消'
  if (t.status === 'paused') return '已暂停'
  if (needsAction(t)) return '等待你处理'
  if (['queued', 'pending'].includes(t.status)) return '排队等待中'
  if (t.status === 'dispatching') return '正在准备执行'
  if (t.status === 'awaiting_input') return '等待你的回复'
  if (t.phase === 'waiting_reply' || t.phase === 'running') return '正在思考'
  return phaseLabel(t) || '正在处理'
}
// 仿可观测性 trace 的最小增量：展示相邻事件间隔，快速定位卡在哪一步
function eventDelta(ev, i) {
  const list = (task.value && task.value.events) || []
  if (!ev || i <= 0) return ''
  const prev = list[i - 1]
  const d = Number(ev.ts || 0) - Number((prev && prev.ts) || 0)
  if (!(d > 0)) return ''
  if (d < 1) return '+' + Math.max(1, Math.round(d * 1000)) + 'ms'
  if (d < 60) return '+' + (Math.round(d * 10) / 10) + 's'
  return '+' + Math.round(d) + 's'
}
function thinkingSummary(t) {
  if (!t) return ''
  const n = (t.events || []).length
  if (terminal(t.status)) {
    const parts = []
    if (n) parts.push(`共 ${n} 步`)
    const start = Number(t.created_ts || t.ts || 0)
    const end = Number(t.updated_ts || t.ts || 0)
    if (start && end > start) parts.push('用时 ' + dur(Math.max(0, end - start)))
    parts.push(processOpen.value ? '收起执行过程' : '展开查看执行过程')
    return parts.join(' · ')
  }
  if (needsAction(t)) return '先处理上面的提示，或展开查看执行过程'
  if (t.status === 'paused') return '点「继续」接着做，或展开查看执行过程'
  if (t.status === 'running') {
    const who = agentLabel(t.active_agent || t.agent)
    return `${who} 正在处理${n ? ' · 已记录 ' + n + ' 步' : ''}`
  }
  return n ? `已记录 ${n} 步 · 展开查看执行过程` : '马上开始 · 等待执行体接单'
}
function dotCls(s) {
  if (s === 'done') return 'g'
  if (s === 'failed' || s === 'cancelled') return 'r'
  return 'y'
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
  return !!(t && (t.lifecycle || 'open') !== 'closed' && (t.uncertain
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
    return '执行超时但已采集到部分正文：可直接按完成处理，或重新采集/重试'
  if (t.needs_action_kind === 'answer'
      || (t.turn_result && t.turn_result.status === 'waiting_user'))
    return '执行体在客户端里等你回答；到对应应用回答后，再在下方发一句继续'
  if (t.needs_action_kind === 'permission')
    return '到客户端点“允许”后，再点“重派”'
  if (t.needs_action_kind === 'choice')
    return (t.fork_options || []).length
      ? '在下方回复序号（如 2）或直接说明' : '在下方回复，或打开任务中心看选项'
  if (t.needs_action_kind === 'confirm')
    return '点上方确认执行，或在下方输入“确认执行”继续'
  return '在下方补充一句后继续'
}
function memoryLabel(t) {
  const m = t.memory || {}
  if (m.injected) return '已携带 ' + (m.chars || 0) + ' 字'
  return '未携带项目记忆'
}
function taskTitle(t, max = 28) {
  if (!t) return ''
  let s = maskPaths(t.prompt || '').trim()
  s = s.replace(/^(协助开发任务|实际任务|接力任务|快速任务)[:：]\s*/i, '')
  s = s.replace(/^(用|让)\s*\S+\s*(回答|执行)[:：]\s*/i, '')
  s = s.split('\n')[0]
  return s.length > max ? s.slice(0, max) + '…' : (s || t.task_id)
}
function liveElapsed(ts) {
  if (!ts) return ''
  return dur(Math.max(0, nowTs.value - Number(ts)))
}
function showContinue(t) {
  if (!t || !t.task_id) return false
  if ((t.lifecycle || 'open') === 'closed') return false
  return !['paused', 'confirm', 'pending'].includes(t.status)
}
function followPlaceholder(t) {
  if (['queued', 'dispatching', 'running'].includes(t.status))
    return '本轮执行中，提交后将在本轮结束后发送…'
  if (t.status === 'done') return '在这个任务上继续（同一执行体、同一会话）…'
  if (t.status === 'failed') return '补充信息或继续执行…'
  return '回复它的问题，或输入跟进指令…'
}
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
const conversation = computed(() => task.value ? conversationOf(task.value) : [])

// 轻量 markdown(转义优先, 与任务中心一致; 零依赖)
function escapeHtml(s) {
  return String(s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
}
function renderMd(src) {
  if (!src) return ''
  const esc = escapeHtml(src)
  const blocks = []
  const withCode = esc.replace(/```(\w*)\n([\s\S]*?)```/g, (_, lang, code) => {
    blocks.push('<pre class="tf-code">' + code.replace(/\n$/, '') + '</pre>')
    return '\u0000CB' + (blocks.length - 1) + '\u0000'
  })
  const inline = withCode
    .replace(/`([^`\n]+)`/g, '<code class="tf-inline-code">$1</code>')
    .replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>')
    .replace(/\n/g, '<br/>')
  return inline.replace(/\u0000CB(\d+)\u0000/g, (_, i) => blocks[+i])
}

function selectTask(id) {
  if (!id || id === taskId.value) return
  router.push(`/tasks/${id}`)
}

function onScroll() {
  const el = scrollRef.value
  if (!el) return
  const gap = el.scrollHeight - el.scrollTop - el.clientHeight
  atBottom.value = gap < 90
  showJump.value = gap > 180
}
function scrollToBottom(smooth = false) {
  nextTick(() => {
    const el = scrollRef.value
    if (!el) return
    el.scrollTo({ top: el.scrollHeight, behavior: smooth ? 'smooth' : 'auto' })
    atBottom.value = true
    showJump.value = false
  })
}
function needsTopLanding(t) {
  return !!(t && (t.error_code || isUncertain(t) || needsAction(t)))
}
function scrollToAlertTop() {
  nextTick(() => {
    const el = scrollRef.value
    if (!el) return
    el.scrollTo({ top: 0, behavior: 'auto' })
    atBottom.value = false
    showJump.value = true
  })
}

let wasAlert = false
let loadBusy = false
let loadPending = null
let loadWaiters = []
let lastStateRev = -1
async function load(silent = false, onlyTask = '') {
  // 单飞 + 排队：动作后的刷新不再被在飞轮询吞掉；并发调用共享下一次刷新
  if (loadBusy) {
    if (silent) { if (!loadPending) loadPending = 'silent' }
    else loadPending = 'full'
    return new Promise(resolve => loadWaiters.push(resolve))
  }
  loadBusy = true
  if (!silent) { loading.value = true; error.value = '' }
  const wasAtBottom = atBottom.value
  try {
    // B4-43: 3s 静默轮询只拉当前任务，每 5 次（15s）再做一次全量刷新侧栏。
    let r = onlyTask ? await api.tasks({ task_id: onlyTask }) : await api.tasks()
    let rows = (r && Array.isArray(r.tasks)) ? r.tasks.slice() : []
    if (onlyTask && !rows.length) {
      r = await api.tasks()
      rows = (r && Array.isArray(r.tasks)) ? r.tasks.slice() : []
      onlyTask = ''
    }
    if (r && r.ok === false) throw new Error(r.message || '无法加载任务')
    // beta.4 M7: 同快照/单调版本保护 —— 旧响应不覆盖新状态，避免复核/对比结论回退
    const rev = Number(r.state_rev)
    if (Number.isFinite(rev) && rev > 0) {
      if (rev < lastStateRev) return
      lastStateRev = rev
    }
    if (onlyTask) {
      const byId = new Map(tasks.value.map(t => [t.task_id, t]))
      for (const t of rows) if (t && t.task_id) byId.set(t.task_id, t)
      tasks.value = Array.from(byId.values())
    } else {
      tasks.value = rows.sort((a, b) =>
        (b.ts || b.updated_ts || 0) - (a.ts || a.updated_ts || 0))
    }
    error.value = ''
    const cur = task.value
    const alert = needsTopLanding(cur)
    if (!silent) {
      if (alert) scrollToAlertTop()
      else scrollToBottom()
    } else if (alert && !wasAlert) {
      // 轮询期间刚变成失败/待处理：把新出现的错误块带回首屏
      scrollToAlertTop()
    } else if (wasAtBottom && !alert) {
      scrollToBottom()
    }
    wasAlert = alert
  } catch (e) {
    if (!silent) error.value = explainError(e, '无法加载任务').message
  } finally {
    loadBusy = false
    if (!silent) loading.value = false
    const next = loadPending
    loadPending = null
    const waiters = loadWaiters
    loadWaiters = []
    if (next) {
      try { await load(next === 'silent') } catch { /* 已由 load 内处理 */ }
    }
    for (const r of waiters) r()
  }
}

// ---------------- @ 执行体提及(2026-12-21) ----------------
// 跟进输入框里输入 @ → 弹出已安装/支持的执行体; 选中的若是别的执行体, 发送时确认后走接力;
// 选中的是当前执行体则仅移除 @token, 正常继续。名单与派发输入框同源(/api/agent-roster)。
const fuTa = ref(null)
const fuCaret = ref(0)
const partOpen = ref(false)
const compareIncludeContext = ref(true)
const compareBusy = ref(false)
const reviewBusy = ref(false)
const wtInfo = ref(null)
const wtLoading = ref(false)
const wtErr = ref('')
const wtBusy = ref('')
async function loadWorktreeInfo() {
  const cur = task.value
  if (!cur || !cur.worktree || !cur.worktree.worktree_path) {
    wtInfo.value = null
    wtErr.value = ''
    return
  }
  wtLoading.value = true
  wtErr.value = ''
  try {
    const r = await api.worktreeInspect(cur.task_id)
    if (r && r.ok) wtInfo.value = r
    else wtErr.value = (r && r.message) || '无法读取工作树状态'
  } catch {
    wtErr.value = '当前本机服务暂不支持 Worktree 审阅（重启本地桥后生效）'
  } finally {
    wtLoading.value = false
  }
}
function onWtToggle(e) {
  if (e && e.target && e.target.open) loadWorktreeInfo()
}
async function doWtApply(dryRun) {
  const cur = task.value
  if (!cur || wtBusy.value) return
  if (!dryRun && !window.confirm('确认将通过冲突校验的补丁应用到主仓库？（不会自动 git commit）')) return
  wtBusy.value = dryRun ? 'dry' : 'apply'
  try {
    const r = await api.worktreeApply(cur.task_id, dryRun)
    if (!r || r.ok === false) {
      showError({
        ...serverError(dryRun ? '补丁校验未通过' : '补丁应用失败', (r && r.message) || '操作失败', JSON.stringify(r, null, 2)),
        retry: () => doWtApply(dryRun),
      })
      return
    }
    toast(r.message || (dryRun ? '校验通过' : '已应用到主仓库'), 'success')
    await loadWorktreeInfo()
  } catch (e) {
    showError({ ...explainError(e, 'Worktree 操作失败'), retry: () => doWtApply(dryRun) })
  } finally {
    wtBusy.value = ''
  }
}
async function doWtRemove() {
  const cur = task.value
  if (!cur || wtBusy.value) return
  if (!window.confirm('确认移除该任务的隔离 Worktree 目录及临时分支？')) return
  wtBusy.value = 'remove'
  try {
    const r = await api.worktreeRemove(cur.task_id, true)
    if (!r || r.ok === false) {
      showError({
        ...serverError('清理工作树失败', (r && r.message) || '清理失败', JSON.stringify(r, null, 2)),
        retry: doWtRemove,
      })
      return
    }
    toast('已清理隔离工作树', 'success')
    wtInfo.value = null
    await load(true)
  } catch (e) {
    showError({ ...explainError(e, '清理失败'), retry: doWtRemove })
  } finally {
    wtBusy.value = ''
  }
}
const atClosed = ref(false)
const atSel = ref(0)
const recentAgents = ref(loadRecentAgents())
const mentionTarget = ref('')
const roster = ref([])
const agentChoices = computed(() => {
  const hidden = new Set(['doubaox'])
  const rows = (roster.value || []).filter(a => a && a.name && !hidden.has(a.name)
    && (a.supported || a.plugin || (a.enabled && a.phase === 'ready'))
    && a.phase !== 'missing' && a.phase !== 'disabled')
  return rows.map(a => ({
    value: a.name,
    label: a.label || agentLabel(a.name),
    state: agentStateOfPhase(a.phase),
    desc: a.phase === 'ready' ? (a.busy ? '就绪 · 忙碌' : '就绪')
      : a.phase === 'stopped' ? '已安装 · 未启动（派发时自动拉起）'
        : (a.notes || a.kind || ''),
  }))
})
const atHit = computed(() => atClosed.value ? null : mentionQuery(fuText.value, fuCaret.value))
const atMatches = computed(() => {
  const h = atHit.value
  if (!h) return []
  const filtered = filterAgentChoices(agentChoices.value, h.query)
  return orderByRecent(filtered, recentAgents.value)
    .map(c => ({ ...c, recent: recentAgents.value.includes(c.value) }))
})
const partCandidates = computed(() => {
  const cur = (task.value && (task.value.active_agent || task.value.agent)) || ''
  return agentChoices.value
    .filter(c => c.value !== cur)
    .map(c => ({ name: c.value, label: c.label, state: c.state, desc: c.desc }))
})
const atOpen = computed(() => !!(atHit.value && atMatches.value.length))
// 只在 @ 查询串变化时重置选中项; 名单刷新重算 atMatches 时不跳回第一项
watch(() => (atHit.value ? atHit.value.query : null), () => { atSel.value = 0 })
watch(atMatches, (list) => { if (atSel.value >= list.length) atSel.value = 0 })
function onFuInput(e) {
  fuCaret.value = (e && e.target && e.target.selectionStart) || 0
  atClosed.value = false
}
function syncFuCaret(e) {
  fuCaret.value = (e && e.target && e.target.selectionStart) || 0
}
async function pickRelay(a) {
  if (!a || !a.name || opsBusy.value) return
  const t = task.value
  if (!t) return
  const text = fuText.value.trim() || '继续完成剩余部分。'
  const yes = await confirmAction({
    title: '换执行体接力',
    message: `将把任务上下文发送给 ${a.label || agentLabel(a.name)}，由它接着做。`,
    details: '上下文包含原任务、上一轮回复和当时在等的问题；发送后这些内容会进入该执行体的模型服务。',
    confirmLabel: '确认接力',
  })
  if (!yes) return
  opsBusy.value = 'handoff'
  try {
    const r = await api.handoffTask(taskId.value, a.name, text, true)
    if (r && r.ok === false) {
      showError({
        ...serverError('接力失败', r.message || '接力没有生效', JSON.stringify(r, null, 2)),
        retry: () => pickRelay(a),
      })
      return
    }
    partOpen.value = false
    fuText.value = ''
    toast('已接力给 ' + (a.label || agentLabel(a.name)), 'success')
    await load(true)
    scrollToBottom()
  } catch (e) {
    showError({ ...explainError(e, '接力失败'), retry: () => pickRelay(a) })
  } finally { opsBusy.value = '' }
}

async function pickCompare(a) {
  if (!a || !a.name || compareBusy.value) return
  const q = fuText.value.trim()
  if (!q && !compareIncludeContext.value) {
    toast('未附带上下文时请先输入要对比的问题', 'info')
    nextTick(() => { if (fuTa.value) fuTa.value.focus() })
    return
  }
  const cur = (task.value && (task.value.active_agent || task.value.agent)) || ''
  const yes = await confirmAction({
    title: '发起对比轮',
    message: `将把同一问题串行发给 ${agentLabel(cur)} 和 ${agentLabel(a.name)}。`,
    details: compareIncludeContext.value
      ? '两个执行体都会收到当前任务上下文摘要（原任务/上一轮回复）；串行执行，避免同时抢桌面。'
      : '不附带当前任务上下文，只发送本次问题；串行执行，避免同时抢桌面。',
    confirmLabel: '开始对比',
  })
  if (!yes) return
  compareBusy.value = true
  try {
    const r = await api.compareTask(taskId.value, a.name, q,
                                    compareIncludeContext.value, true)
    if (r && r.ok === false) {
      showError({
        ...serverError('对比失败', r.message || '对比没有开始',
                       JSON.stringify(r, null, 2)),
        retry: () => pickCompare(a),
      })
      return
    }
    partOpen.value = false
    fuText.value = ''
    toast((r && r.message) || '已开始对比轮', 'success')
    await load(true)
    scrollToBottom()
  } catch (e) {
    showError({ ...explainError(e, '对比失败'), retry: () => pickCompare(a) })
  } finally {
    compareBusy.value = false
  }
}

function reviewClass(rv) {
  if (!rv) return ''
  if (rv.status === 'done') return 'st-' + (rv.verdict || 'unclear')
  return 'st-' + (rv.status || 'running')
}
function reviewVerdictLabel(rv) {
  if (!rv) return ''
  if (rv.status === 'running') return '复核中…'
  if (rv.status === 'failed') return '复核失败'
  if (rv.verdict === 'pass') return '复核通过'
  if (rv.verdict === 'fail') return '复核未通过'
  return '复核完成，但未识别到明确结论'
}
async function pickReview(a) {
  if (!a || !a.name || reviewBusy.value) return
  const t = task.value
  if (!t) return
  if (t.status !== 'done') {
    toast('任务完成后再复核', 'info')
    return
  }
  const cur = t.active_agent || t.agent || ''
  const yes = await confirmAction({
    title: '发起独立复核',
    message: `让 ${a.label || agentLabel(a.name)} 只读复核 ${agentLabel(cur)} 的当前结果。`,
    details: '会把原任务和当前回复发送给该执行体；复核者只做检查，不修改文件，也不改变当前结论。',
    confirmLabel: '开始复核',
  })
  if (!yes) return
  reviewBusy.value = true
  try {
    const r = await api.reviewTask(taskId.value, a.name, true)
    if (r && r.ok === false) {
      showError({
        ...serverError('复核失败', r.message || '复核没有开始',
                       JSON.stringify(r, null, 2)),
        retry: () => pickReview(a),
      })
      return
    }
    partOpen.value = false
    toast((r && r.message) || '已开始独立复核', 'success')
    await load(true)
    scrollToBottom()
  } catch (e) {
    showError({ ...explainError(e, '复核失败'), retry: () => pickReview(a) })
  } finally {
    reviewBusy.value = false
  }
}
function retryReview(rv) {
  if (!rv || !rv.reviewer) return
  pickReview({ name: rv.reviewer, label: agentLabel(rv.reviewer) })
}
function fillReviewRework(rv) {
  if (!rv) return
  const text = String(rv.findings || rv.reply || '').trim()
  if (!text) {
    toast('这次复核没有可填入的具体意见', 'info')
    return
  }
  fuText.value = `请根据独立复核意见修正当前结果：\n${text}`
  nextTick(() => {
    if (fuTa.value) fuTa.value.focus()
    scrollToBottom()
  })
  toast('已填入复核意见，可编辑后发送', 'info')
}

function compareProgress(t) {
  const cm = (t && t.compare) || {}
  const res = Array.isArray(cm.results) ? cm.results : []
  const done = res.map(r => `${agentLabel(r.agent)} ${r.ok ? '✓' : '✗'}`)
  const pending = (cm.agents || [])
    .filter(a => !res.some(r => r.agent === a))
    .map(a => `${agentLabel(a)} …`)
  return done.concat(pending).join(' · ')
}

function isAdopted(row) {
  const c = task.value && task.value.compare_choice
  return !!(c && row && c.agent === row.agent
    && Number(c.turn) === Number(row.turn))
}

async function adoptCompare(row) {
  if (!task.value || !row || !row.agent) return
  const cur = task.value.active_agent || task.value.agent || ''
  const same = row.agent === cur
  if (!same) {
    const yes = await confirmAction({
      title: '采用该对比结果继续',
      message: `将采用 ${agentLabel(row.agent)} 的对比轮回答作为当前结论，并把任务交给它继续。`,
      details: '等价于接力：会把原任务与选中的对比结果发送给该执行体。',
      confirmLabel: '采用并接力',
    })
    if (!yes) return
  }
  opsBusy.value = 'adopt'
  try {
    // 先让后端记录选中回复（last_reply 设为该轮回复），再走接力，
    // 避免接力上下文误用另一个执行体的对比回复。
    const cr = await api.chooseCompare(taskId.value, row.agent, row.turn)
    if (cr && cr.ok === false) {
      showError({
        ...serverError('采用对比结果失败', cr.message || '选择没有保存',
                       JSON.stringify(cr, null, 2)),
        retry: () => adoptCompare(row),
      })
      return
    }
    if (same) {
      toast('已采用此答，可在下方继续', 'success')
      nextTick(() => { if (fuTa.value) fuTa.value.focus() })
      await load(true)
      return
    }
    const r = await api.handoffTask(
      taskId.value, row.agent,
      '以你在对比轮的回答为准，继续完成任务。', true)
    if (r && r.ok === false) {
      showError({
        ...serverError('采用对比结果失败', r.message || '接力没有生效',
                       JSON.stringify(r, null, 2)),
        retry: () => adoptCompare(row),
      })
      return
    }
    toast('已交给 ' + agentLabel(row.agent) + ' 继续', 'success')
    await load(true)
  } catch (e) {
    showError({ ...explainError(e, '采用对比结果失败'),
                retry: () => adoptCompare(row) })
  } finally {
    opsBusy.value = ''
  }
}

function onFuKeydown(e) {
  if (!atOpen.value) return
  const n = atMatches.value.length
  if (e.key === 'ArrowDown') {
    e.preventDefault()
    atSel.value = (atSel.value + 1) % n
  } else if (e.key === 'ArrowUp') {
    e.preventDefault()
    atSel.value = (atSel.value - 1 + n) % n
  } else if (e.key === 'Escape') {
    e.preventDefault()
    atClosed.value = true
  } else if ((e.key === 'Enter' || e.key === 'Tab') && !e.isComposing) {
    e.preventDefault()
    e.stopPropagation()
    pickFuAgent(atMatches.value[atSel.value])
  }
}
function pickFuAgent(a) {
  const h = atHit.value
  if (!h || !a) return
  const r = removeMention(fuText.value, h.start, h.end)
  atClosed.value = true
  fuText.value = r.text
  fuCaret.value = r.caret
  recentAgents.value = rememberAgent(a.value)
  const cur = (task.value && (task.value.active_agent || task.value.agent)) || ''
  if (a.value === cur) {
    mentionTarget.value = ''
    toast(`当前任务已由 ${a.label} 执行`)
  } else {
    mentionTarget.value = a.value
    toast(`已选择 ${a.label}：发送时会确认后把任务交给它接力`, 'info')
  }
  nextTick(() => {
    const el = fuTa.value
    if (el) {
      el.focus()
      try { el.setSelectionRange(r.caret, r.caret) } catch (err) { /* 老浏览器 */ }
    }
  })
}
async function loadRoster() {
  try {
    const r = await fetch('/api/agent-roster')
    if (r.ok) {
      const j = await r.json()
      roster.value = Array.isArray(j.agents) ? j.agents : []
    }
  } catch { /* roster 读不到时 @ 面板为空, 不影响继续 */ }
}

async function doFollowUp() {
  const text = fuText.value.trim()
  const id = taskId.value
  if (!text || fuBusy.value) return
  const cur = (task.value && (task.value.active_agent || task.value.agent)) || ''
  const tgt = mentionTarget.value
  if (tgt && tgt !== cur) {
    // @ 选了别的执行体 → 先把任务上下文交给它(与任务卡上的「接力」同一套确认与接口)
    const yes = await confirmAction({
      title: '换执行体接力',
      message: `将把任务上下文发送给 ${agentLabel(tgt)}，由它接着做。`,
      details: '上下文包含原任务、上一轮回复和当时在等的问题；发送后这些内容会进入该执行体的模型服务。',
      confirmLabel: '确认接力',
    })
    if (!yes) return
    fuBusy.value = true
    try {
      const r = await api.handoffTask(id, tgt, text, true)
      if (r && r.ok === false) {
        showError({
          ...serverError('接力失败', r.message || '接力没有生效', JSON.stringify(r, null, 2)),
          retry: () => doFollowUp(),
        })
        return
      }
      fuText.value = ''
      mentionTarget.value = ''
      toast('已接力给 ' + agentLabel(tgt), 'success')
      await load(true)
      scrollToBottom()
    } catch (e) {
      showError({ ...explainError(e, '接力失败'), retry: () => doFollowUp() })
    } finally {
      fuBusy.value = false
    }
    return
  }
  fuBusy.value = true
  try {
    const r = await api.followUp(id, text)
    if (r && r.ok === false) {
      showError({
        ...serverError('继续失败', r.message || '指令没有发出去', JSON.stringify(r, null, 2)),
        retry: () => doFollowUp(),
      })
      return
    }
    fuText.value = ''
    toast(r && r.waiting_turn ? '已排队，本轮结束后发送' : '已发送跟进指令', 'success')
    await load(true)
    scrollToBottom()
  } catch (e) {
    showError({ ...explainError(e, '跟进失败'), retry: () => doFollowUp() })
  } finally {
    fuBusy.value = false
  }
}
function onSendKey(e) {
  if (e && (e.isComposing || e.keyCode === 229)) return
  if (e && e.defaultPrevented) return       // @ 面板已处理此 Enter(选定执行体)
  if (fuBusy.value) return
  if (e) e.preventDefault()
  if (fuText.value.trim()) doFollowUp()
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
// NF-09 / NF-12：失败任务在错误区附近展示紧凑引导；已有 errorActions 时不重复按钮。
function showFirstAid(t) {
  if (!t || t.status !== 'failed') return false
  if ((t.lifecycle || 'open') === 'closed') return false
  if (isUncertain(t)) return false
  return hasFirstAid(t)
}
async function onFirstAidAction(kind, meta = {}) {
  const t = task.value
  if (!t || !kind) return
  try {
    if (kind === 'copy-diag' || kind === 'copy_diag') {
      const ok = await doCopyDiagnostic(t)
      if (!ok) {
        const summary = [
          `task_id: ${t.task_id}`, `status: ${t.status || ''}`,
          `error_code: ${t.error_code || ''}`, `error_label: ${t.error_label || ''}`,
          maskPaths(t.error_hint || t.reply || '').slice(0, 500),
        ].join('\n')
        const ok2 = await copyText(summary)
        toast(ok2 ? '已复制错误摘要' : '复制失败，请手动复制错误信息', ok2 ? 'success' : 'error')
      }
      return
    }
    if (kind === 'retry' || kind === 'retry-send') {
      await doErrorAction(t, { action: 'retry', label: '重试' })
      return
    }
    if (kind === 'open-agents' || kind === 'open-login') {
      router.push('/agents')
      return
    }
    if (kind === 'open-settings') {
      router.push('/settings')
      return
    }
    if (kind === 'confirm') {
      if (t.status === 'confirm' || t.needs_action_kind === 'confirm') await doConfirm(true)
      else nextTick(() => { if (fuTa.value) fuTa.value.focus() })
      return
    }
    if (kind === 'answer') {
      nextTick(() => { if (fuTa.value) fuTa.value.focus() })
      return
    }
    if (kind === 'first-task') {
      router.push('/home')
      return
    }
  } catch (e) {
    // 引导动作失败不影响原页面布局与既有 errorActions 按钮
  }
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
async function doErrorHandoff(t, agent) {
  const yes = await confirmAction({
    title: '换执行体接力',
    message: `将把任务上下文发送给 ${agentLabel(agent)}，由它接着做。`,
    details: '上下文包含原任务、上一轮回复和当时在等的问题；发送后这些内容会进入该执行体的模型服务。',
    confirmLabel: '确认接力',
  })
  if (!yes) return null
  opsBusy.value = 'handoff'
  try {
    const r = await api.handoffTask(t.task_id, agent, '继续完成剩余部分。', true)
    if (r && r.ok === false) {
      showError({
        ...serverError('接力失败', r.message || '接力没有生效', JSON.stringify(r, null, 2)),
        retry: () => doErrorHandoff(t, agent),
      })
      return false
    }
    toast('已接力给 ' + agentLabel(agent), 'success')
    await load(true)
    return true
  } catch (e) {
    showError({ ...explainError(e, '接力失败'),
                retry: () => doErrorHandoff(t, agent) })
    return false
  } finally { opsBusy.value = '' }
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
    nextTick(() => { if (fuTa.value) fuTa.value.focus() })
    return
  }
  if (a === 'handoff') {
    const cur = t.active_agent || t.agent || ''
    const cands = (roster.value || []).filter(x => x && x.name && x.name !== cur
      && x.enabled !== false && x.installed !== false
      && !['missing', 'disabled'].includes(x.phase || ''))
    const cand = cands.find(x => x.phase === 'ready' || x.running) || cands[0]
    if (!cand) {
      track('error_action_click', { error_code: ec, action: a, result: 'cancelled' })
      toast('暂无可换执行体', 'info')
      return
    }
    const ok = await doErrorHandoff(t, cand.name)
    track('error_action_click', { error_code: ec, action: a, result: ok ? 'ok' : 'failed' })
    return
  }
  if (a === 'none') return
  // retry: 重派为新任务（确认后执行）
  const yes = await confirmAction({
    title: (act && act.label) || (t.error_action && t.error_action.label) || '重试',
    message: '按原任务文本和执行体创建一个新任务重试。',
    details: '原任务记录会保留；可能再次消耗执行体额度。',
    confirmLabel: '重试',
  })
  if (!yes) {
    track('error_action_click', { error_code: ec, action: a, result: 'cancelled' })
    return
  }
  opsBusy.value = 'retry'
  try {
    const r = await api.redeliver(t.task_id, t.active_agent || t.agent || undefined,
      { drop_tiers: !!(act && act.drop_tiers) })
    if (r && r.ok === false) {
      track('error_action_click', { error_code: ec, action: a, result: 'failed' })
      showError({
        ...serverError('重试失败', r.message || '没有创建新任务',
                       JSON.stringify(r, null, 2)),
        retry: () => doErrorAction(t, act),
      })
      return
    }
    track('error_action_click', { error_code: ec, action: a, result: 'ok' })
    toast('已重试: ' + (r.new_task_id || ''), 'success')
    await load(true)
  } catch (e) {
    track('error_action_click', { error_code: ec, action: a, result: 'failed' })
    showError({ ...explainError(e, '重试失败'), retry: () => doErrorAction(t, act) })
  } finally {
    opsBusy.value = ''
  }
}

async function doUncertain(action) {
  if (uncertainBusy.value || !task.value) return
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
  uncertainBusy.value = action
  try {
    const r = await api.taskUncertain(taskId.value, action)
    if (r && r.ok === false) {
      showError({
        ...serverError(meta.title + '失败', r.message || '操作没有生效',
                       JSON.stringify(r, null, 2)),
        retry: () => doUncertain(action),
      })
      return
    }
    toast((r && r.message) || (meta.title + '已提交'), 'success')
    await load(true)
  } catch (e) {
    showError({ ...explainError(e, meta.title + '失败'),
                retry: () => doUncertain(action) })
  } finally {
    uncertainBusy.value = ''
  }
}

async function doConfirm(ok) {
  if (confirmBusy.value) return
  confirmBusy.value = true
  try {
    const r = await api.confirmTask(taskId.value, ok)
    if (r && r.ok === false) throw new Error(r.message || '操作没有生效')
    toast(ok ? '已确认执行' : '已拒绝任务', 'success')
    await load(true)
  } catch (e) {
    showError({ ...explainError(e, '确认失败') })
  } finally {
    confirmBusy.value = false
  }
}

async function doControl(op) {
  const label = { stop: '停止', pause: '暂停', resume: '继续' }[op] || '操作'
  if (opsBusy.value) return
  opsBusy.value = op
  try {
    let r
    if (op === 'stop') r = await api.stopTask(taskId.value)
    else if (op === 'pause') r = await api.pauseTask(taskId.value)
    else if (op === 'resume') r = await api.resumeTask(taskId.value)
    if (r && r.ok === false) {
      showError({
        ...serverError(label + '失败', r.message || '操作没有生效', JSON.stringify(r, null, 2)),
        retry: () => doControl(op),
      })
    } else {
      toast((r && r.message) || (op === 'stop' ? '停止指令已发' : op === 'pause' ? '已暂停' : '已继续'),
            op === 'stop' && r && !r.stopped ? 'info' : 'success')
      await load(true)
    }
  } catch (e) {
    showError({ ...explainError(e, label + '失败'), retry: () => doControl(op) })
  } finally {
    opsBusy.value = ''
  }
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
async function copyReply() {
  if (!task.value || !task.value.reply) return
  const ok = await copyText(task.value.reply || '')
  if (!ok) { toast('复制失败，请手动选择回复文本', 'error'); return }
  copied.value = true
  toast('已复制回复', 'success')
  setTimeout(() => { copied.value = false }, 1600)
}
async function downloadReport(fmt = 'md') {
  if (!task.value || reportBusy.value) return
  const tid = task.value.task_id
  reportBusy.value = true
  try {
    const r = await api.taskReport(tid, fmt)
    if (!r || r.ok === false) throw new Error((r && r.message) || '报告生成失败')
    const blob = new Blob([r.text || ''], { type: r.mime || 'text/plain;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    const safeId = String(tid || 'task').replace(/[^A-Za-z0-9._-]+/g, '_').slice(0, 40)
    link.download = r.filename || `task-${safeId}-report.${fmt}`
    document.body.appendChild(link)
    link.click()
    link.remove()
    setTimeout(() => URL.revokeObjectURL(url), 1500)
    toast('已导出任务报告', 'success')
  } catch (e) {
    showError({ ...explainError(e, '导出任务报告失败'), retry: () => downloadReport(fmt) })
  } finally {
    reportBusy.value = false
  }
}

let tickTimer = null
let pollTimer = null
let pollTick = 0
onMounted(() => {
  load()
  loadRoster()
  tickTimer = setInterval(() => { nowTs.value = Date.now() / 1000 }, 1000)
  pollTimer = setInterval(() => {
    if (document.hidden) return
    pollTick += 1
    const only = taskId.value && (pollTick % 5 !== 0) ? taskId.value : ''
    load(true, only)
  }, 3000)
})
onUnmounted(() => {
  if (tickTimer) clearInterval(tickTimer)
  if (pollTimer) clearInterval(pollTimer)
})
watch(() => task.value && task.value.status, (now, old) => {
  if (!now) return
  // 任务结束/失败/停止或从结束态开始新一轮执行 → 自动收起
  if (!old || terminal(now) || terminal(old)) processOpen.value = false
})
watch(taskId, async () => {
  fuText.value = ''
  mentionTarget.value = ''
  atClosed.value = true
  copied.value = false
  atBottom.value = true
  showJump.value = false
  processOpen.value = false
  if (!tasks.value.length) await load()
  wasAlert = needsTopLanding(task.value)
  if (wasAlert) scrollToAlertTop()
  else scrollToBottom()
})
</script>

<style scoped>
.tf-page {
  display: flex;
  gap: 14px;
  height: calc(100vh - 118px);
  min-height: 520px;
}
.tf-rail {
  width: 258px;
  flex: none;
  display: flex;
  flex-direction: column;
  border: 1px solid var(--border);
  border-radius: 14px;
  background: var(--bg-card);
  overflow: hidden;
}
.tf-rail-head {
  display: flex; align-items: center; justify-content: space-between;
  padding: 12px 12px 10px;
  border-bottom: 1px solid var(--border-faint);
}
.tf-rail-head b { font-size: 13px; color: var(--fg); }
.tf-rail-new {
  border: 1px solid var(--border); background: var(--bg-elev);
  color: var(--fg-muted); font-size: 11px; padding: 4px 8px;
  border-radius: 7px; cursor: pointer;
}
.tf-rail-new:hover { border-color: var(--accent); color: var(--accent); }
.tf-rail-scroll { flex: 1; min-height: 0; overflow-y: auto; padding: 8px; }
.tf-rail-label {
  display: flex; justify-content: space-between;
  padding: 6px 6px 5px; font-size: 10px; letter-spacing: .04em;
  color: var(--fg-faint); text-transform: uppercase;
}
.tf-rail-row {
  width: 100%; display: flex; align-items: center; gap: 8px;
  padding: 8px 8px; margin-bottom: 3px;
  border: 1px solid transparent; border-radius: 9px;
  background: transparent; color: var(--fg); text-align: left; cursor: pointer;
}
.tf-rail-row:hover { background: var(--bg-hover); }
.tf-rail-row.on { border-color: var(--accent-line); background: var(--accent-fill); }
.tf-rdot { width: 7px; height: 7px; border-radius: 50%; flex: none; background: var(--fg-faint); }
.tf-rdot.g { background: var(--ok); }
.tf-rdot.r { background: var(--bad); }
.tf-rdot.y { background: var(--warn); }
.tf-rmain { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 2px; }
.tf-rmain b { font-size: 12px; font-weight: 550; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.tf-rmain small { font-size: 10px; color: var(--fg-faint); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.tf-rtime { flex: none; font-size: 10px; color: var(--fg-faint); font-family: var(--mono); }
.tf-rail-empty { padding: 18px 8px; font-size: 11px; color: var(--fg-faint); text-align: center; }
.tf-rail-empty button { display: block; margin: 8px auto 0; border: 0; background: transparent; color: var(--accent); cursor: pointer; font-size: 11px; }

.tf-main {
  flex: 1; min-width: 0;
  display: flex; flex-direction: column;
  position: relative;
  border: 1px solid var(--border);
  border-radius: 14px;
  background: var(--bg-card);
  overflow: hidden;
}
.tf-state {
  flex: 1; display: flex; flex-direction: column; align-items: center; justify-content: center;
  gap: 8px; color: var(--fg-muted); font-size: 13px; padding: 30px;
}
.tf-state.bad b { color: var(--bad); }
.tf-state p { margin: 0; font-size: 12px; color: var(--fg-dim); max-width: 80%; text-align: center; }
.tf-state button {
  border: 1px solid var(--border-strong); background: var(--bg-elev); color: var(--fg);
  border-radius: 8px; padding: 6px 14px; font-size: 12px; cursor: pointer;
}
.tf-spin {
  width: 16px; height: 16px; border-radius: 50%;
  border: 2px solid var(--border-strong); border-top-color: var(--accent);
  animation: tfspin .8s linear infinite;
}
@keyframes tfspin { to { transform: rotate(360deg); } }

.tf-head {
  flex: none;
  display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px;
  padding: 11px 14px;
  border-bottom: 1px solid var(--border);
  background: var(--bg-elev);
  z-index: 2;
}
.tf-back {
  border: 1px solid var(--border); background: transparent; color: var(--fg-muted);
  border-radius: 8px; padding: 4px 8px; font-size: 11px; cursor: pointer; white-space: nowrap;
}
.tf-back:hover { color: var(--fg); border-color: var(--accent-line); }
.tf-head-title { flex: 1; min-width: 180px; }
.tf-head-title h1 {
  margin: 0; font-size: 15px; font-weight: 650; color: var(--fg);
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis; max-width: 100%;
}
.tf-head-sub { display: flex; align-items: center; gap: 6px; margin-top: 3px; flex-wrap: wrap; }
.tf-agent { font-size: 11px; color: var(--accent); font-weight: 600; }
.tf-meta-pill, .tf-phase-pill {
  font-size: 10px; padding: 1px 6px; border-radius: 999px;
  border: 1px solid var(--border); color: var(--fg-dim); background: var(--bg-card);
}
.tf-head-id { font-size: 10px; color: var(--fg-faint); }
.tf-head-status { display: flex; align-items: center; gap: 7px; flex-wrap: wrap; }
.tf-st-pill {
  display: inline-flex; align-items: center; gap: 5px;
  font-size: 11px; padding: 2px 8px; border-radius: 999px;
  border: 1px solid var(--border); color: var(--fg-muted); background: var(--bg-card);
}
.tf-st-pill.st-running, .tf-st-pill.st-dispatching, .tf-st-pill.st-queued { color: var(--accent); border-color: var(--accent-line); }
.tf-st-pill.st-done { color: var(--ok); border-color: color-mix(in srgb, var(--ok) 35%, transparent); }
.tf-st-pill.st-failed { color: var(--bad); border-color: color-mix(in srgb, var(--bad) 35%, transparent); }
.tf-st-pill.st-awaiting_input, .tf-st-pill.st-confirm, .tf-st-pill.st-pending { color: var(--warn); border-color: color-mix(in srgb, var(--warn) 35%, transparent); }
.tf-st-dot { width: 6px; height: 6px; border-radius: 50%; background: currentColor; animation: tfpulse 1.2s ease-in-out infinite; }
@keyframes tfpulse { 50% { opacity: .35; } }
.tf-elapsed { font-size: 11px; color: var(--fg-dim); font-family: var(--mono); }
.tf-head-ops { display: flex; gap: 6px; flex-wrap: wrap; }
.tf-op {
  border: 1px solid var(--border); border-radius: 8px;
  background: var(--bg-card); color: var(--fg-muted);
  font-size: 11px; padding: 4px 9px; cursor: pointer; white-space: nowrap;
}
.tf-op:hover:not(:disabled) { border-color: var(--accent); color: var(--accent); }
.tf-op:disabled { opacity: .45; cursor: default; }
.tf-op.ok { color: var(--ok); border-color: color-mix(in srgb, var(--ok) 35%, transparent); }
.tf-op.bad { color: var(--bad); border-color: color-mix(in srgb, var(--bad) 35%, transparent); }
.tf-op.primary { border-color: var(--accent); color: var(--accent); }

.tf-scroll { flex: 1; min-height: 0; overflow-y: auto; padding: 14px 16px 18px; }
.tf-body { max-width: 880px; margin: 0 auto; display: flex; flex-direction: column; gap: 13px; }
.tf-need {
  border: 1px solid color-mix(in srgb, var(--warn) 35%, transparent);
  background: var(--warn-soft);
  border-radius: 11px; padding: 10px 12px;
}
.tf-need-head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.tf-need-badge {
  font-size: 10px; padding: 1px 7px; border-radius: 999px;
  background: var(--warn); color: var(--on-accent); font-weight: 650;
}
.tf-need-head b { font-size: 12px; color: var(--fg); font-weight: 600; }
.tf-need-guide { margin: 5px 0 0; font-size: 11px; color: var(--fg-dim); line-height: 1.6; }
.tf-need-ops { display: flex; gap: 7px; margin-top: 8px; flex-wrap: wrap; align-items: center; }
.tf-partial { margin-top: 8px; font-size: 11px; color: var(--fg-dim); }
.tf-partial summary { cursor: pointer; color: var(--accent); }
.tf-partial pre {
  margin: 6px 0 0; padding: 8px 10px; max-height: 220px; overflow: auto;
  white-space: pre-wrap; word-break: break-word;
  background: color-mix(in srgb, var(--bg) 60%, transparent);
  border: 1px solid var(--line); border-radius: 8px;
}
.tf-fork-opts { display: flex; gap: 6px; flex-wrap: wrap; margin-top: 8px; }
.tf-fork-opt {
  display: inline-flex; align-items: center; gap: 5px;
  padding: 4px 8px; border: 1px solid var(--border); border-radius: 7px;
  background: var(--bg-elev); font-size: 11px; color: var(--fg-muted);
}
.tf-fork-opt b { color: var(--accent); }
.tf-error {
  display: flex; gap: 8px; align-items: baseline; flex-wrap: wrap;
  border: 1px solid var(--bad-line);
  background: var(--bad-soft);
  border-radius: 10px; padding: 8px 11px; font-size: 11.5px; color: var(--fg-dim);
}
.tf-error b { color: var(--bad); font-weight: 600; }
.tf-error-ops { margin-top: 6px; display: flex; flex-wrap: wrap; gap: 6px; }
.tf-route { margin-top: 6px; font-size: 12px; color: var(--fg-muted, var(--fg)); opacity: .78; }
.tf-compare-run {
  display: flex; align-items: center; gap: 8px; flex-wrap: wrap;
  margin: 8px 0; padding: 8px 10px; border-radius: 8px;
  border: 1px solid var(--accent-line);
  background: var(--accent-soft);
  font-size: 12px; color: var(--fg-dim);
}
.tf-compare-run b { color: var(--accent); font-size: 12px; }
.tf-review {
  display: flex; flex-direction: column; gap: 5px;
  margin: 8px 0; padding: 9px 11px; border-radius: 10px;
  border: 1px solid var(--line); background: var(--bg-elev);
  font-size: 12px; color: var(--fg-dim);
}
.tf-review.st-pass { border-color: var(--ok-line); }
.tf-review.st-fail { border-color: var(--bad-line); }
.tf-review.st-unclear { border-color: var(--warn-line); }
.tf-review-head { display: flex; align-items: center; gap: 7px; flex-wrap: wrap; }
.tf-review-badge {
  display: inline-block; padding: 1px 6px; border-radius: 999px; font-size: 10px;
  color: var(--accent); border: 1px solid var(--accent-line);
  background: var(--accent-soft);
}
.tf-review-head b { color: var(--fg); font-size: 12px; }
.tf-review-sub, .tf-review-time { color: var(--fg-faint); font-size: 11px; }
.tf-review-verdict { font-weight: 600; color: var(--fg); }
.tf-review.st-pass .tf-review-verdict { color: var(--ok); }
.tf-review.st-fail .tf-review-verdict { color: var(--bad); }
.tf-review.st-unclear .tf-review-verdict { color: var(--warn); }
.tf-review-findings { white-space: pre-wrap; overflow-wrap: anywhere; color: var(--fg-dim); line-height: 1.6; }
.tf-review-ops { display: flex; gap: 6px; margin-top: 2px; }
.tf-compare-badge {
  display: inline-block; margin-right: 6px; padding: 1px 6px;
  border-radius: 999px; font-size: 10px; vertical-align: 1px;
  color: var(--accent); border: 1px solid var(--accent-line);
  background: var(--accent-soft);
}
.tf-bubble.compare { border-color: var(--accent-line); }
.tf-compare-ops { margin-top: 7px; display: flex; gap: 6px; align-items: center; }
.tf-compare-adopted {
  display: inline-block; padding: 2px 8px; border-radius: 999px;
  font-size: 11px; color: var(--ok);
  border: 1px solid var(--ok-line);
  background: var(--ok-soft);
}
.tf-part-bar { margin-bottom: 7px; position: relative; }
.tf-part-panel {
  margin-top: 7px; padding: 10px; border-radius: 10px;
  border: 1px solid var(--border); background: var(--bg-elev);
  display: flex; flex-direction: column; gap: 8px;
}
.tf-part-head { display: flex; align-items: center; justify-content: space-between; font-size: 12px; }
.tf-part-help { margin: 0; font-size: 11px; line-height: 1.6; color: var(--fg-dim); }
.tf-part-help b { color: var(--fg); font-weight: 600; }
.tf-part-check { display: flex; align-items: center; gap: 6px; font-size: 11px; color: var(--fg-dim); }
.tf-part-row { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.tf-part-name { font-size: 12px; font-weight: 600; min-width: 86px; }
.tf-part-desc { font-size: 11px; color: var(--fg-dim); flex: 1; min-width: 120px; }

.tf-section { display: flex; flex-direction: column; gap: 8px; }
.tf-section-head {
  display: flex; align-items: baseline; justify-content: space-between; gap: 10px;
  font-size: 11px; color: var(--fg-muted); font-weight: 600;
}
.tf-section-head small { font-weight: 400; color: var(--fg-faint); }
.tf-conv { display: flex; flex-direction: column; gap: 9px; }
.tf-turn { display: flex; flex-direction: column; gap: 7px; }
.tf-bubble { border-radius: 11px; padding: 9px 12px; font-size: 12.5px; line-height: 1.65; }
.tf-bubble.user {
  align-self: flex-end; max-width: 86%;
  background: var(--accent-fill); border: 1px solid var(--accent-line);
}
.tf-bubble.ai {
  align-self: flex-start; max-width: 94%;
  background: var(--bg-elev); border: 1px solid var(--border);
}
.tf-role { font-size: 10px; color: var(--fg-faint); margin-bottom: 3px; }
.tf-bubble.user .tf-role { color: var(--fg-muted); }
.tf-btext { color: var(--fg); white-space: pre-wrap; overflow-wrap: anywhere; }
.tf-code {
  margin: 6px 0; padding: 8px 10px; border-radius: 8px;
  background: var(--bg-card); border: 1px solid var(--border-faint);
  font-family: var(--mono); font-size: 11px; overflow-x: auto; white-space: pre;
}
.tf-inline-code {
  padding: 1px 4px; border-radius: 4px; font-family: var(--mono); font-size: 11.5px;
  background: var(--bg-card); border: 1px solid var(--border-faint);
}
.tf-empty-line { font-size: 11.5px; color: var(--fg-faint); padding: 2px 0; }
.tf-queued {
  display: flex; align-items: flex-start; gap: 7px;
  padding: 7px 10px; border: 1px dashed var(--border-strong); border-radius: 9px;
  background: var(--bg-elev); font-size: 11.5px; color: var(--fg-muted); line-height: 1.55;
}
.tf-queued-tag {
  flex: none; font-size: 10px; color: var(--warn);
  border: 1px solid color-mix(in srgb, var(--warn) 35%, transparent);
  border-radius: 999px; padding: 0 6px;
}
.tf-thinking {
  border: 1px solid var(--border-faint);
  border-radius: 11px;
  background: var(--bg-elev);
  overflow: hidden;
}
.tf-thinking.is-run { border-color: color-mix(in srgb, var(--accent) 22%, transparent); }
.tf-think-head {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 9px;
  padding: 8px 10px;
  border: 0;
  background: transparent;
  color: var(--fg-muted);
  font: inherit;
  text-align: left;
  cursor: pointer;
}
.tf-think-head:hover { background: var(--bg-hover); }
.tf-think-ic {
  flex: none;
  width: 18px;
  height: 18px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  color: var(--accent);
  font-size: 11px;
  font-family: var(--mono);
}
.tf-think-dots { display: inline-flex; align-items: center; gap: 3px; }
.tf-think-dots i {
  width: 4px;
  height: 4px;
  border-radius: 50%;
  background: var(--accent);
  animation: tfDot 1.2s ease-in-out infinite;
}
.tf-think-dots i:nth-child(2) { animation-delay: .15s; }
.tf-think-dots i:nth-child(3) { animation-delay: .3s; }
@keyframes tfDot {
  0%, 80%, 100% { opacity: .25; transform: scale(.75); }
  40% { opacity: 1; transform: scale(1); }
}
.tf-think-main { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 1px; }
.tf-think-main b { font-size: 11.5px; font-weight: 600; color: var(--fg); }
.tf-think-main small {
  font-size: 10.5px;
  color: var(--fg-faint);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.tf-think-caret { flex: none; font-size: 10px; color: var(--fg-faint); }
.tf-think-body { border-top: 1px solid var(--border-faint); padding: 8px 10px; }
.tf-thinking.is-done .tf-think-ic { color: var(--ok); }
.tf-thinking.is-failed .tf-think-ic { color: var(--bad); }
.tf-thinking.is-stopped .tf-think-ic { color: var(--fg-faint); }
.tf-thinking.is-warn .tf-think-ic,
.tf-thinking.is-paused .tf-think-ic { color: var(--warn); }
.tf-think-body .tf-timeline {
  border: 0;
  border-radius: 0;
  padding: 0;
  background: transparent;
}

.tf-timeline {
  border: 1px solid var(--border-faint); border-radius: 10px;
  padding: 9px 11px; background: var(--bg-elev);
  display: flex; flex-direction: column; gap: 2px;
}
.tf-tl-row {
  display: grid; grid-template-columns: 62px 14px minmax(0, 1fr);
  gap: 6px; align-items: start; padding: 3px 0;
}
.tf-tl-time { font-size: 10px; color: var(--fg-faint); padding-top: 2px; text-align: right; }
.tf-tl-delta { display: block; margin-top: 1px; font-size: 9px; color: var(--fg-faint); opacity: .85; }
.tf-tl-rail { position: relative; display: flex; justify-content: center; padding-top: 5px; }
.tf-tl-rail::before {
  content: ''; position: absolute; top: 0; bottom: -8px; width: 1px; background: var(--border);
}
.tf-tl-row:last-child .tf-tl-rail::before { display: none; }
.tf-tl-rail i {
  position: relative; width: 6px; height: 6px; border-radius: 50%;
  background: var(--fg-faint); margin-top: 2px;
}
.tf-tl-row.k-status .tf-tl-rail i,
.tf-tl-row.k-phase .tf-tl-rail i { background: var(--accent); }
.tf-tl-row.k-reply .tf-tl-rail i,
.tf-tl-row.k-done .tf-tl-rail i { background: var(--ok); }
.tf-tl-row.k-error .tf-tl-rail i,
.tf-tl-row.k-failed .tf-tl-rail i { background: var(--bad); }
.tf-tl-main { min-width: 0; display: flex; flex-direction: column; gap: 1px; }
.tf-tl-main b { font-size: 11.5px; font-weight: 550; color: var(--fg); }
.tf-tl-main small { font-size: 10.5px; color: var(--fg-dim); line-height: 1.5; overflow-wrap: anywhere; }

.tf-info {
  border: 1px solid var(--border-faint); border-radius: 10px;
  padding: 7px 11px; background: var(--bg-elev); font-size: 11.5px; color: var(--fg-dim);
}
.tf-info summary { cursor: pointer; color: var(--fg-muted); }
.tf-info-grid {
  display: grid; grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 6px 12px; margin-top: 8px;
}
.tf-info-grid div { display: flex; flex-direction: column; gap: 1px; }
.tf-info-grid span { font-size: 10px; color: var(--fg-faint); }
.tf-info-grid b { font-weight: 500; color: var(--fg); font-size: 11px; }
.tf-info-path { margin-top: 6px; font-size: 10px; color: var(--fg-faint); overflow-wrap: anywhere; }

/* 2026-12-28 结果产物（超长回复全文工件） */
.tf-artifacts { gap: 6px; }
.tf-art-note { font-size: 11px; color: var(--warn); line-height: 1.6; }
.tf-art-row {
  border: 1px solid var(--border-faint);
  border-radius: 9px;
  background: var(--bg-elev);
  overflow: hidden;
}
.tf-art-head {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  padding: 8px 10px;
  border: 0;
  background: transparent;
  color: var(--fg);
  font: inherit;
  text-align: left;
  cursor: pointer;
}
.tf-art-head:hover { background: var(--bg-hover); }
.tf-art-title { font-size: 12px; font-weight: 600; }
.tf-art-meta { font-size: 10px; color: var(--fg-faint); }
.tf-art-caret { margin-left: auto; font-size: 10.5px; color: var(--fg-faint); }
.tf-art-body { border-top: 1px solid var(--border-faint); padding: 8px 10px 10px; }
.tf-art-loading { font-size: 11px; color: var(--fg-dim); padding: 4px 0; }
.tf-art-ops { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; margin-bottom: 7px; }
.tf-report-row { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; margin-top: 9px; padding-top: 8px; border-top: 1px solid var(--border-faint); }
.tf-report-row > span { font-size: 12px; color: var(--muted, #6b7280); margin-right: 2px; }
.tf-art-chars { margin-right: auto; font-size: 10px; color: var(--fg-faint); }
.tf-art-text {
  margin: 0;
  padding: 9px 10px;
  max-height: 380px;
  overflow: auto;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  border: 1px solid var(--border-faint);
  border-radius: 8px;
  background: var(--bg-card);
  color: var(--fg-muted);
  font-family: var(--mono);
  font-size: 11px;
  line-height: 1.65;
}

.tf-jump {
  position: absolute; right: 18px; bottom: 86px; z-index: 3;
  border: 1px solid var(--accent-line); background: var(--bg-elev);
  color: var(--accent); border-radius: 999px; padding: 5px 12px;
  font-size: 11px; cursor: pointer; box-shadow: none;
}
.tf-composer {
  flex: none; position: relative; z-index: 2;
  display: flex; flex-wrap: wrap; align-items: flex-end; gap: 8px;
  padding: 10px 14px 12px;
  border-top: 1px solid var(--border-faint);
  background: var(--bg-elev);
  box-shadow: none;
}
.tf-input {
  flex: 1; min-width: 180px; resize: none;
  min-height: 38px; max-height: 120px;
  border: 1px solid var(--border-faint); border-radius: 10px;
  background: var(--bg-card); color: var(--fg);
  padding: 9px 11px; font-size: 12.5px; line-height: 1.5;
  font-family: inherit; outline: none;
}
.tf-input:focus { border-color: var(--accent); }
.tf-send {
  flex: none; min-height: 38px; padding: 0 18px;
  border: 1px solid var(--accent); border-radius: 10px;
  background: var(--accent); color: var(--on-accent);
  font-size: 12.5px; font-weight: 650; cursor: pointer;
}
.tf-send:hover:not(:disabled) { background: var(--accent-hover); }
.tf-send:disabled { opacity: .45; cursor: default; }
.tf-composer-hint {
  flex-basis: 100%; font-size: 10.5px; color: var(--fg-faint); line-height: 1.4;
}
.tf-keys-link {
  margin-left: 4px; color: var(--fg-muted); text-decoration: none;
}
.tf-keys-link:hover { color: var(--accent); }
.tf-at-panel { flex-basis: 100%; order: -2; margin: 0; }
.tf-at-chip {
  flex-basis: 100%; order: -3;
  display: flex; align-items: center; justify-content: space-between; gap: 8px;
  padding: 5px 10px; border: 1px solid var(--accent-line, var(--border));
  border-radius: 8px; background: var(--accent-fill, var(--bg-card));
  font-size: 11.5px; color: var(--fg);
}
.tf-at-x {
  border: 0; background: transparent; color: var(--fg-dim);
  cursor: pointer; font-size: 15px; line-height: 1; padding: 0 3px;
}
.tf-at-x:hover { color: var(--bad); }
.tf-composer-off { width: 100%; font-size: 11.5px; color: var(--fg-dim); padding: 5px 0; }
.tf-composer-off a { color: var(--accent); }

/* P1-D: Git Worktree 隔离改动审阅卡片 */
.tf-wt {
  border: 1px solid color-mix(in srgb, var(--accent) 30%, var(--border));
  border-radius: 10px; padding: 8px 11px; background: var(--bg-elev);
  font-size: 11.5px; color: var(--fg-dim);
}
.tf-wt-sum {
  display: flex; align-items: center; gap: 8px; flex-wrap: wrap;
  cursor: pointer; color: var(--fg); font-weight: 600;
}
.tf-wt-tag {
  font-size: 10.5px; font-family: var(--mono); padding: 1px 7px;
  border-radius: 999px; background: var(--accent-fill, rgb(var(--ink) / .06));
  color: var(--accent);
}
.tf-wt-tag.clean { color: var(--fg-faint); }
.tf-wt-body { margin-top: 8px; display: flex; flex-direction: column; gap: 8px; }
.tf-wt-files { display: flex; gap: 6px; flex-wrap: wrap; }
.tf-wt-file {
  font-family: var(--mono); font-size: 10.5px; padding: 2px 7px;
  border-radius: 6px; border: 1px solid var(--border); background: var(--bg-card);
  color: var(--fg);
}
.tf-wt-file.untracked { color: var(--warn); }
.tf-wt-diff {
  margin: 0; padding: 8px 10px; max-height: 240px; overflow: auto;
  font-family: var(--mono); font-size: 11px; line-height: 1.5;
  background: var(--bg-card); border: 1px solid var(--border-faint);
  border-radius: 8px; color: var(--fg-muted); white-space: pre-wrap;
}
.tf-wt-ops { display: flex; gap: 7px; flex-wrap: wrap; }
.tf-wt-muted { color: var(--fg-faint); }
.tf-wt-err { color: var(--warn); }

@media (max-width: 900px) {
  .tf-page { height: auto; min-height: 0; display: block; }
  .tf-rail { display: none; }
  .tf-main { min-height: 70vh; }
  .tf-head { padding: 10px 12px; }
  .tf-scroll { padding: 12px; }
  .tf-info-grid { grid-template-columns: 1fr; }
}
@media (max-width: 720px) {
  .tf-composer { gap: 6px; padding: 8px 10px 10px; }
  .tf-part-bar { order: 1; flex: 1 1 100%; margin-bottom: 0; }
  .tf-input {
    order: 2;
    flex: 1 1 100%;
    min-width: 0;
    min-height: 56px;
    font-size: 13px;
  }
  .tf-send {
    order: 3;
    margin-left: auto;
    min-height: 34px;
    padding: 0 16px;
  }
  .tf-composer-hint { order: 4; font-size: 10px; line-height: 1.55; }
  .tf-at-chip, .tf-at-panel { order: 0; }
  .tf-part-row { align-items: flex-start; }
  .tf-part-name { min-width: 0; }
  .tf-part-desc { flex-basis: 100%; min-width: 0; }
}
</style>
