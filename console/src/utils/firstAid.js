// 首单成功与故障自愈引导（NF-12 前端最小版，2026-12-29）
//
// 纯函数、无副作用、不发起任何请求；可被 Node 与 Python 静态检查。
// 只输出「为什么失败 + 下一步怎么做」的紧凑中文文案，不含真实路径/令牌/任务正文。
// 错误码与中文标签口径与 scripts/agent_errors.py、scripts/error_i18n.py 保持一致。

// kind 取值：retry / open-agents / open-login / copy-diag / confirm / answer / open-settings / first-task
function g(kind, title, reason, steps, actionText) {
  return { kind, title, reason, steps, actionText }
}

const GUIDES = {
  SEND_FAIL: {
    kind: 'retry',
    title: '发送没有生效',
    reason: '任务已发出，但没有成功落进执行体的输入框。',
    steps: [
      '确认执行体应用在前台、输入框可见且未被遮挡',
      '点「重试发送」重新投递，或到执行体页检查该应用状态',
    ],
    actionText: '重试发送',
  },
  WINDOW_NOT_FOUND: {
    kind: 'open-agents',
    title: '客户端窗口没找到',
    reason: '执行体应用没有在运行，或窗口尚未打开。',
    steps: [
      '打开对应的 AI 应用并完成登录',
      '到「执行体」页确认应用状态后重试',
    ],
    actionText: '打开执行体页',
  },
  NO_DRIVABLE_PAGE: {
    kind: 'open-agents',
    title: '没有可操作的页面',
    reason: '应用已启动，但聊天页没有打开，或未以可驱动方式运行。',
    steps: [
      '把应用切到聊天/对话页',
      '到「执行体」页检查安装与启动状态后重试',
    ],
    actionText: '打开执行体页',
  },
  LOGIN_WALL: {
    kind: 'open-login',
    title: '应用停在登录页',
    reason: '执行体应用需要先登录一次，登录态会保留。',
    steps: [
      '手动登录一次该应用',
      '登录完成后回来点「重试」',
    ],
    actionText: '去处理登录',
  },
  CREDENTIALS_MISSING: {
    kind: 'open-login',
    title: '模型凭据缺失或未登录',
    reason: '执行体应用或模型服务还没有登录、或未配置凭据。',
    steps: [
      '在对应客户端登录账号或配置模型凭据',
      '完成后回来重试',
    ],
    actionText: '去处理登录',
  },
  QUOTA_EXHAUSTED: {
    kind: 'open-agents',
    title: '额度或积分不足',
    reason: '这个执行体的额度已用完，或当前模型需要充值。',
    steps: [
      '签到、充值，或切换到免费档模型',
      '到「执行体」页查看额度状态后重试',
    ],
    actionText: '检查额度',
  },
  TIMEOUT: {
    kind: 'retry',
    title: '任务超时',
    reason: '任务等了很久没有回复，可能卡在弹窗或额度提示上。',
    steps: [
      '看看执行体界面是否卡在分叉或额度提示上',
      '点「重试」重新发送',
    ],
    actionText: '重试',
  },
  NO_AGENT_AVAILABLE: {
    kind: 'open-agents',
    title: '还没有可用的执行体',
    reason: '本机还没有安装或打开任何可用的 AI 应用。',
    steps: [
      '到「执行体」页安装或打开一个 AI 应用',
      '完成后再回来发送任务',
    ],
    actionText: '去执行体页',
  },
  CONFIRM_REQUIRED: {
    kind: 'confirm',
    title: '需要你确认',
    reason: '这个任务需要你在控制台确认后才会继续。',
    steps: [
      '点「去确认」到任务跟进页处理',
      '确认后再重试',
    ],
    actionText: '去确认',
  },
  MODEL_UNAVAILABLE: {
    kind: 'open-agents',
    title: '模型已失效或不可用',
    reason: '当前选择的模型已经下线，或该账号不可用。',
    steps: [
      '在该应用内切换一个可用模型',
      '到「执行体」页查看模型状态后重试',
    ],
    actionText: '换模型',
  },
  COLLECT_EMPTY: {
    kind: 'retry',
    title: '没有取到回复',
    reason: '执行体界面可能换了布局，回复没有被正确读取。',
    steps: [
      '确认执行体界面保持打开',
      '点「重试」再试一次',
    ],
    actionText: '重试',
  },
  MISSING_INFO: {
    kind: 'answer',
    title: '缺少必要信息',
    reason: '任务缺了执行体需要的信息，暂时没法继续。',
    steps: [
      '在任务里补充信息后继续',
      '或到执行体窗口直接回答',
    ],
    actionText: '去补充',
  },

  // 其余后端错误码：按安装/登录、输入与安全、限流与繁忙、会话与交接、控制状态分组给出具体引导。
  APP_NOT_INSTALLED: g('open-agents', '客户端尚未安装',
    '没有找到对应的 AI 应用，暂时无法投递任务。',
    ['到「执行体」页安装对应应用，或确认已安装版本', '安装后回到任务页重试'], '去安装执行体'),
  APP_BROKEN: g('open-agents', '客户端异常或版本损坏',
    '应用文件不完整或版本异常，启动与驱动都会失败。',
    ['先修复或重新安装该应用，必要时回退可用版本', '到「执行体」页重新验证后再重试'], '检查执行体'),
  EXE_NOT_FOUND: g('open-agents', '找不到应用主程序',
    '执行体主程序位置已变化，或候选文件名不匹配。',
    ['到「执行体」页检查应用安装路径与程序名', '确认能手动打开该应用后再重试'], '检查执行体'),
  PANEL_CLOSED: g('open-agents', '对话面板没有打开',
    '应用虽然在运行，但对话窗口或面板处于关闭状态。',
    ['在客户端里手动打开对话面板并保持可见', '回到控制台重新投递任务'], '打开执行体页'),
  SELECTOR_MISS: g('open-agents', '输入框识别失败',
    '没有找到客户端输入框控件，可能是界面改版或当前页面不对。',
    ['确认应用停在正常对话页，而不是设置或弹窗页', '到「执行体」页检查适配状态，仍失败可复制诊断反馈'], '检查执行体'),
  DEBUG_PORT_FAIL: g('open-agents', '调试通道启动失败',
    '本机调试端口被占用，或应用启动后立即退出。',
    ['关闭重复打开的客户端窗口后重试', '若仍失败，到「执行体」页检查应用是否损坏'], '检查执行体'),
  ACCOUNT_RESTRICTED: g('open-agents', '账号受到平台限制',
    '执行体账号被限制使用，自动重试通常不会恢复。',
    ['打开官方客户端查看限制原因与提示', '换一个可用账号或执行体后再发送'], '查看执行体'),
  AGENT_BUSY: g('retry', '执行体还在处理上一单',
    '当前执行体尚未完成上一轮任务，无法同时接收新消息。',
    ['等上一单回复完成后再重试', '急用时可到执行体页切换其他空闲执行体'], '重试'),
  BUSY: g('retry', '执行体当前繁忙',
    '目标执行体或上游服务正处于忙状态。',
    ['稍等片刻再重试', '或改用其他可用执行体'], '稍后重试'),
  DISABLED: g('open-agents', '执行体已被停用',
    '该执行体在控制台中被关闭，不会接收新任务。',
    ['到「执行体」页找到对应应用并重新启用', '启用后回到任务页重试'], '去启用执行体'),
  OP_IN_FLIGHT: g('confirm', '已有操作正在执行',
    '这个任务正在交接、复核或对比中，重复操作会被忽略。',
    ['打开任务跟进页查看进行中的操作', '等它结束后再决定是否重试'], '查看任务'),
  HANDOFF_INFLIGHT: g('confirm', '任务交接进行中',
    '上一棒交接还未完成，暂时不能再次交接。',
    ['到任务跟进页等待交接结果', '交接完成后再继续操作'], '查看交接'),
  COMPARE_INFLIGHT: g('confirm', '对比任务进行中',
    '多执行体对比仍在运行，请等结果收齐。',
    ['打开任务跟进页查看对比进度', '全部返回后再选择采纳结果'], '查看对比'),
  REVIEW_INFLIGHT: g('confirm', '任务复核进行中',
    '复核流程尚未结束，请稍候查看结果。',
    ['打开任务跟进页查看复核状态', '复核完成后再继续'], '查看复核'),
  DESK_LOCK_TIMEOUT: g('retry', '等待桌面控制权超时',
    '另一个执行体还在占用桌面键鼠，本次任务没有抢到操作权。',
    ['等占用桌面的任务完成，或先停止它', '再重试当前任务'], '重试'),
  HANDOFF_FAILED: g('copy-diag', '任务交接失败',
    '任务没能顺利交给下一个执行体。',
    ['先检查目标执行体是否在线且未在忙', '复制诊断查看失败环节，或换执行体重试'], '复制诊断'),
  SESSION_MISMATCH: g('retry', '会话状态不一致',
    '客户端当前会话与任务记录不一致，直接续发可能串话。',
    ['确认目标客户端没有手动切换会话', '回到控制台重试，或新开一个任务'], '重新发送'),
  FORK_NEEDS_HUMAN: g('answer', '需要你做出选择',
    '执行体遇到多个方向，正等你选定其中一个。',
    ['打开任务跟进页选择方向并回复', '或在客户端窗口里直接作答'], '去作答'),
  ASK_USER: g('answer', '执行体正在等你回答',
    '执行体反问了一个问题，回答后才会继续。',
    ['在任务跟进页补充回答', '也可以切到客户端窗口直接回复'], '去回答'),
  INPUT_TOO_LONG: g('answer', '输入内容过长',
    '任务文本超过当前输入框或模型的长度上限，尚未发送。',
    ['精简内容或拆成多段分批发送', '必要时换用上下文更长的模型'], '去修改任务'),
  CONTEXT_TOO_LONG: g('answer', '超出模型上下文',
    '任务与历史上下文加起来太长，模型装不下。',
    ['精简历史或删除无关附件', '或切换到上下文窗口更大的模型后重试'], '去修改任务'),
  ATTACH_FAIL: g('retry', '附件上传失败',
    '附件格式、大小或客户端上传入口导致附件没有传上去。',
    ['检查附件格式与大小，重新选择附件', '确认客户端输入框可接收文件后重试'], '重试'),
  SKILL_NOT_FOUND: g('open-agents', '找不到指定技能',
    '执行体内没有安装或启用这个技能。',
    ['到客户端技能菜单确认技能已安装并启用', '或改用普通对话方式重发任务'], '检查执行体'),
  MODEL_SWITCH_FAIL: g('open-agents', '切换模型没有生效',
    '界面模型选择失败，或目标模型在当前账号下不可选。',
    ['在客户端模型列表里手动换一个可用模型', '然后到控制台重试'], '换模型'),
  TIER_SWITCH_FAILED: g('open-agents', '任务档位不受支持',
    '当前执行体不支持所选档位或强度配置。',
    ['取消档位限制，或换一个支持该档位的执行体', '再到控制台重新发送'], '检查执行体'),
  FALLBACK_FORBIDDEN: g('open-agents', '指定模型不可用且禁止静默切换',
    '你指定了固定模型，额度或可用性不足时不会悄悄换成别的模型。',
    ['给当前模型补充额度，或手动改选其他模型', '确认选择后再重试'], '去改模型'),
  VENDOR_REJECTED: g('retry', '上游服务拒绝了请求',
    '模型服务返回了错误，可能是内容审核、参数或服务波动。',
    ['稍后重试，或适当调整任务表述', '持续失败时换模型或复制诊断反馈'], '重试'),
  NETWORK_ERROR: g('retry', '网络连接失败',
    '本机到模型服务或执行体的网络连接中断。',
    ['检查网络与代理设置是否可用', '网络恢复后点「重试」'], '重试'),
  RATE_LIMITED: g('retry', '请求触发限流',
    '短时间内请求太频繁，服务要求放慢节奏。',
    ['稍等一会儿再重试，避免连续点击', '或切换到其他模型服务'], '稍后重试'),
  PREFLIGHT_REJECT: g('retry', '发送前检查未通过',
    '派发前的环境或参数预检没有通过。',
    ['根据错误提示检查执行体与参数状态', '稍后重试或换另一个执行体'], '重试'),
  CONFIG_INVALID: g('open-agents', '配置缺失或不完整',
    '执行体端点或接入参数配置不完整。',
    ['到「执行体」页检查接入与启动配置', '保存有效配置后再重试'], '检查配置'),
  BRIDGE_ERROR: g('copy-diag', '本地桥接出现异常',
    '本机桥接层与客户端通信时出错，重试通常可以恢复。',
    ['先点「重试」再试一次', '若反复出现，复制诊断摘要反馈问题'], '复制诊断'),
  UNCERTAIN: g('confirm', '结果状态不确定',
    '任务可能已经发出或完成，但状态回读不够确定，盲目重发会重复执行。',
    ['先到任务详情核对客户端实际结果', '确认未完成后再决定是否重试'], '去核对'),
  SAFETY_GATE: g('confirm', '操作被安全闸门拦下',
    '这一步涉及高风险动作，需要你确认后才允许继续。',
    ['打开任务详情查看被拦截的具体动作', '确认风险可接受后再放行或调整任务'], '去确认'),
  SKILL_GATE: g('confirm', '技能调用需要确认',
    '该技能受安全策略约束，必须人工确认后才能调用。',
    ['到任务详情确认这次技能调用', '不需要该技能时修改任务说明'], '去确认'),
  SECRET_BLOCKED: g('answer', '包含敏感信息已拦截',
    '本地隐私保护检测到疑似密钥、口令或个人敏感内容。',
    ['移除或脱敏任务里的敏感内容', '修改后再重新发送'], '去修改'),
  LOCAL_ONLY_BLOCKED: g('open-settings', '本地模式拦截了云端发送',
    '当前开启了仅本地模式，任务不能发给云端执行体。',
    ['改用本地执行体，或到设置页关闭仅本地模式', '调整设置后再重试'], '打开设置'),
  STOPPED: g('retry', '任务已手动停止',
    '任务被手动停止，未继续产出完整结果。',
    ['如仍需要结果，可重新发送任务', '也可打开任务详情调整要求后再发'], '重新发送'),
  USER_INTERRUPTED: g('retry', '桌面输入被人工占用',
    '检测到你正在操作键鼠，任务已安全让出桌面。',
    ['等你操作完后重新发送即可', '排队的跟进会按顺序恢复'], '现在重试'),
  TASK_PAUSED: g('confirm', '任务处于暂停状态',
    '暂停中的任务不会继续派发后续步骤。',
    ['打开任务详情查看暂停原因', '恢复任务后再继续'], '查看任务'),
  TASK_CLOSED: g('answer', '任务已归档',
    '归档任务是只读记录，不能直接继续追加执行。',
    ['打开任务详情查看历史记录', '需要重做时复制内容新建一个任务'], '查看任务'),
  UNKNOWN: g('copy-diag', '这次没有成功',
    '任务没有完成，原因暂时没有归类。',
    ['点「复制诊断」把摘要保存下来，便于排查', '或点「重试」再试一次'], '复制诊断'),
  // OK 是成功状态，不应展示故障自愈卡。
  OK: null,
}

// 未匹配到 code 时，用中文标签兜底映射（标签口径同 agent_errors.py）。
const LABEL_HINTS = [
  [/登录墙|登录页/, 'LOGIN_WALL'],
  [/凭据缺失|未登录|未配置/, 'CREDENTIALS_MISSING'],
  [/额度|积分不足|已用完/, 'QUOTA_EXHAUSTED'],
  [/窗口未找到/, 'WINDOW_NOT_FOUND'],
  [/未安装|没有安装/, 'APP_NOT_INSTALLED'],
  [/无可驱动|驱动页面|聊天页未开/, 'NO_DRIVABLE_PAGE'],
  [/对话面板|面板未打开/, 'PANEL_CLOSED'],
  [/发送未生效|未落入输入框/, 'SEND_FAIL'],
  [/超时/, 'TIMEOUT'],
  [/限流|频率/, 'RATE_LIMITED'],
  [/没有可用的执行体|无可用执行体/, 'NO_AGENT_AVAILABLE'],
  [/需要你确认|确认后/, 'CONFIRM_REQUIRED'],
  [/模型已失效|模型不可用/, 'MODEL_UNAVAILABLE'],
  [/收集为空|未采集到回复|没有取到回复/, 'COLLECT_EMPTY'],
  [/缺少必要信息|缺少信息/, 'MISSING_INFO'],
]

function codeOf(input) {
  if (!input) return ''
  if (typeof input === 'string') {
    const raw = input.trim().toUpperCase()
    return /^[A-Z][A-Z0-9_]{0,48}$/.test(raw) ? raw : ''
  }
  const obj = input
  const c = obj.error_code || obj.code
    || (obj.error && (obj.error.code || obj.error.error_code))
  if (c) return String(c).trim().toUpperCase()
  return ''
}

function labelOf(input) {
  if (!input || typeof input !== 'object') return ''
  return String(input.error_label
    || (input.error && (input.error.label || input.error_label))
    || '').trim()
}

function resolveCode(input) {
  const code = codeOf(input)
  if (GUIDES[code]) return code
  const label = labelOf(input)
  if (label) {
    for (const [re, c] of LABEL_HINTS) {
      if (re.test(label)) return c
    }
  }
  return code || ''
}

function unknownGuide() {
  return {
    kind: 'copy-diag',
    title: '这次没有成功',
    reason: '任务没有完成，原因暂时没有归类。',
    steps: [
      '点「复制诊断」把摘要保存下来，便于排查',
      '或点「重试」再试一次',
    ],
    actionText: '复制诊断',
  }
}

/**
 * 把一个任务对象或错误对象映射成可操作的引导。
 * @param {object|string} taskOrError 任务（含 error_code/error_label 等）或错误对象。
 * @returns {{title:string, reason:string, steps:string[], actionText?:string, kind:string, code:string}|null}
 */
export function firstAid(taskOrError) {
  if (!taskOrError) return null
  const code = resolveCode(taskOrError)
  if (code === 'OK') return null
  const guide = GUIDES[code]
  if (guide) {
    return { ...guide, steps: [...guide.steps], code }
  }
  // 没有任何 error 信息但有 failed 状态：给通用下一步，不假装能修。
  if (typeof taskOrError === 'object' && taskOrError.status === 'failed') {
    return { ...unknownGuide(), steps: [...unknownGuide().steps], code: 'UNKNOWN' }
  }
  return null
}

/** 是否映射到了明确引导（未知且非 failed 一律 false，避免空转展示）。 */
export function hasFirstAid(taskOrError) {
  return !!firstAid(taskOrError)
}

/** 首单成功闭环：新用户从装应用到发出第一单的引导。 */
export function firstRunGuide() {
  return {
    kind: 'first-task',
    title: '发出你的第一单',
    reason: '还没有任何任务。按下面三步，从装应用到第一单成功走通一次。',
    steps: [
      '到「执行体」页安装或打开一个 AI 应用，确认状态就绪',
      '回到首页输入框，写一句要它做的事',
      '发出后在这里看进度；失败会给出原因和下一步',
    ],
    actionText: '发第一个任务',
  }
}

export default { firstAid, hasFirstAid, firstRunGuide }
