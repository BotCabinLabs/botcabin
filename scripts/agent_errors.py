# -*- coding: utf-8 -*-
"""agent_errors.py —— 错误分类学 + 执行体健康账本(状态归属的权威模块)。

设计原则(2026-11-29 用户定则): 任何一次投递/验收/分叉的失败,都必须
分类落账——code 归哪类、category 定责任边界(env=环境/ui=需调参/flow=流程
待人/framework=桥侧新适配)、field/how 给调参指引,统一写进
data/agent_health.json,控制台/SDK/onboard 全部从这里读。不再有
"跑完了但结果不知道在哪"。

category 责任边界(该到哪就到哪):
  env       环境问题: 装应用/修应用/登录 —— 用户机器侧
  ui        需调参: manifest 字段/界面状态 —— 用户按指引自愈(L2)
  flow      流程待人: 分叉需用户选择 —— 状态机 awaiting_input 已接
  framework 桥侧新适配器 —— 上报桥侧(L3)
  ok        正常
"""
from __future__ import annotations

import itertools
import json
import os
import re
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HEALTH_FILE = ROOT / "data" / "agent_health.json"
RUNTIME_CFG_FILE = ROOT / "data" / "runtime_config.json"
# 账本读改写串行 + 原子落盘(2026-12-20): 此前无锁、整文件直写, 并发时读到的
# 可能是被截断的半截文件(_load 回退成 {} 再存盘就把别的执行体条目冲掉),
# 成功记录也会被吞 —— 实测 opencode 之后两单正常完成, 账本仍停在额度红叉。
_lock = threading.Lock()
_tmp_seq = itertools.count()

# 错误码表: code -> (category, 中文标签, 调参指引)
CODES = {
    "APP_NOT_INSTALLED": ("env", "应用未安装",
                          "安装该应用后重跑验收"),
    "APP_BROKEN": ("env", "应用损坏/坏版本",
                   "修复应用或回滚到版本目录(如 .qoder-versions 旧版)"),
    "LOGIN_WALL": ("env", "应用停在登录墙",
                   "手动登录一次(登录态保留)再验收"),
    "CREDENTIALS_MISSING": ("env", "模型凭据缺失/未登录",
                            "在对应客户端登录账号或配置模型凭据后再试"),
    "PANEL_CLOSED": ("ui", "聊天面板未打开",
                     "把应用打开到聊天界面(或点开面板开关)再验收"),
    "SELECTOR_MISS": ("ui", "输入框选择器未命中",
                      "devtools 查真实 selector 填 manifest 的 input_selector"),
    "MODEL_UNAVAILABLE": ("account", "模型已失效/不可用",
                          "在该应用内切换可用模型(或更新模型目录)后重试"),
    "QUOTA_EXHAUSTED": ("account", "额度/积分不足",
                        "签到/充值或切换免费档后重试"),
    "ACCOUNT_RESTRICTED": ("account", "账号被限制",
                           "在官方客户端查看限制原因/申诉，或换账号/执行体；不要自动重试"),
    "SECRET_BLOCKED": ("flow", "隐私防火墙阻断（含高敏凭据）",
                       "请移除密码、密钥、令牌或银行卡等高敏凭据后再发送"),
    "LOCAL_ONLY_BLOCKED": ("flow", "仅本地模式已阻止外发",
                           "当前开启了「仅本地模式」，已阻止发送到云端执行体；可在设置中关闭或改用本地执行体"),
    "SEND_FAIL": ("ui", "发送未生效",
                  "send_mode 改 real_mouse(框架校验 isTrusted)或查选择器"),
    "COLLECT_EMPTY": ("ui", "收集为空(版本差异)",
                      "收集域被污染/容器类名不同——报桥侧按该版本调收集选择器"),
    "NO_DRIVABLE_PAGE": ("ui", "无可驱动页面",
                         "应用未带调试口运行/聊天页未开——确认安装位与启动参数"),
    "WINDOW_NOT_FOUND": ("env", "客户端窗口未找到",
                         "确认客户端已启动并完成登录后重试(或让桥自动拉起)"),
    "DEBUG_PORT_FAIL": ("env", "调试口未能启动",
                        "端口占用换端口;应用秒退先修复应用"),
    "EXE_NOT_FOUND": ("env", "可执行文件未找到",
                      "exe_candidates 填对完整路径(注意 exe 双名)"),
    "TIMEOUT": ("flow", "超时",
                "任务超时未回——查执行体界面是否卡在分叉/额度"),
    "FORK_NEEDS_HUMAN": ("flow", "分叉待用户选择",
                         "在任务中心选择或 follow_up 把选择发回同会话"),
    "ASK_USER": ("flow", "执行体正在等你回答",
                 "到执行体窗口回答问题，或改用其他执行体继续"),
    "STOPPED": ("flow", "已被手动停止",
                "需要完整结果请重新发送任务"),
    "USER_INTERRUPTED": ("flow", "检测到用户正在操作桌面",
                         "已安全让出键鼠；等操作结束后重试，续发任务会自动回队等待"),
    "CONTEXT_TOO_LONG": ("ui", "输入超出模型上下文",
                         "缩短任务、减少附件或换更长上下文模型后重试"),
    "ATTACH_FAIL": ("ui", "附件上传失败",
                    "检查附件路径/格式和客户端输入框后重试"),
    "MODEL_SWITCH_FAIL": ("ui", "模型切换未生效",
                          "到执行体页面重新选择可用模型后重试"),
    "SKILL_NOT_FOUND": ("ui", "技能未找到",
                        "到执行体技能菜单确认已安装该技能"),
    "NETWORK_ERROR": ("env", "网络异常",
                      "检查网络或代理后重试"),
    "RATE_LIMITED": ("account", "请求被限流",
                     "稍后重试或更换模型服务/端点"),
    "VENDOR_REJECTED": ("account", "执行体或上游返回异常",
                         "到执行体窗口查看提示或稍后重试"),
    "CONFIG_INVALID": ("env", "配置缺失或不完整",
                       "检查端点或插件配置后重试"),
    "BRIDGE_ERROR": ("framework", "本机连接异常",
                     "重试；仍失败请复制诊断摘要反馈"),
    "SESSION_MISMATCH": ("flow", "会话状态不一致",
                         "确认目标应用空闲或在控制台重新发送任务"),
    "HANDOFF_FAILED": ("flow", "接力失败",
                       "查看目标执行体状态与错误详情；修复后重试或换一个可用执行体接力"),
    "BUSY": ("flow", "执行体忙碌", "等待或 stop 上一单"),
    "DISABLED": ("env", "执行体已停用", "控制台启用后重跑"),
    # ---- beta.4 M3 (B4-02/B4-10): 调度/桥侧结构化码 ----
    "DESK_LOCK_TIMEOUT": ("bridge", "等待桌面锁超时",
                          "另一个执行体仍占用桌面，请稍后重试或换执行体"),
    "FALLBACK_FORBIDDEN": ("account", "显式模型不自动降级",
                           "你显式指定了模型，额度不足时不会自动换模型；换模型或充值后重试"),
    "OP_IN_FLIGHT": ("flow", "任务已有操作执行中",
                     "接力/复核/对比正在跑，等它结束后再操作"),
    "HANDOFF_INFLIGHT": ("flow", "任务正在接力中", "等接力结束后再操作"),
    "COMPARE_INFLIGHT": ("flow", "任务正在对比中", "等对比结束后再操作"),
    "REVIEW_INFLIGHT": ("flow", "任务正在复核中", "等复核结束后再操作"),
    "NO_AGENT_AVAILABLE": ("env", "还没有可用的执行体",
                           "先到「执行体」页安装或打开一个 AI 应用，再发送任务"),
    "SAFETY_GATE": ("flow", "被安全闸拦下", "这类操作需要你在控制台确认后执行"),
    "SKILL_GATE": ("flow", "技能被安全闸拦下", "该技能只能在控制台确认后调用"),
    "INPUT_TOO_LONG": ("ui", "文本太长未发出", "缩短任务、拆成几段或换执行体后重发"),
    "TIER_SWITCH_FAILED": ("ui", "任务档位不支持", "去掉该档位要求，或换一个支持的执行体"),
    "PREFLIGHT_REJECT": ("flow", "前置判定拒绝派发", "稍后重试或换一个执行体"),
    "AGENT_BUSY": ("flow", "执行体正在处理上一条任务", "等它结束后重试或换执行体"),
    "UNCERTAIN": ("flow", "待确认（可能已完成）", "按完成处理、重新采集或重试"),
    "CONFIRM_REQUIRED": ("flow", "需要你确认", "在任务里确认后重试"),
    "MISSING_INFO": ("flow", "缺少必要信息", "补充信息后继续"),
    "TASK_CLOSED": ("flow", "任务已归档", "归档任务只读；需要重跑请新建任务"),
    "TASK_PAUSED": ("flow", "任务已暂停", "先在任务中心恢复再继续"),
    "OK": ("ok", "正常", ""),
    "UNKNOWN": ("framework", "未分类错误",
                "带完整报错上报桥侧(分类表扩充)"),
}

# beta.3 B3-03: 标准错误码 → 用户下一步动作（失败卡/诊断使用；不暴露内部细节）
# action 取值：retry / wait_retry / handoff / login / check_quota / check_app / answer / none
_ERROR_ACTIONS = {
    "APP_NOT_INSTALLED": ("check_app", "检查应用安装"),
    "APP_BROKEN": ("check_app", "修复或重装应用"),
    "LOGIN_WALL": ("login", "检查登录"),
    "CREDENTIALS_MISSING": ("login", "检查登录"),
    "PANEL_CLOSED": ("retry", "重试"),
    "SELECTOR_MISS": ("retry", "重试"),
    "MODEL_UNAVAILABLE": ("check_quota", "换模型或检查账号"),
    "QUOTA_EXHAUSTED": ("check_quota", "检查额度/换免费档"),
    "ACCOUNT_RESTRICTED": ("handoff", "换执行体"),
    "RATE_LIMITED": ("wait_retry", "稍后重试"),
    "NETWORK_ERROR": ("wait_retry", "稍后重试"),
    "SEND_FAIL": ("retry", "重试"),
    "COLLECT_EMPTY": ("retry", "重试"),
    "TIMEOUT": ("retry", "重试"),
    "BUSY": ("wait_retry", "稍后重试"),
    "ASK_USER": ("answer", "到执行体回答"),
    "FORK_NEEDS_HUMAN": ("answer", "选择下一步"),
    "USER_INTERRUPTED": ("wait_retry", "稍后重试"),
    "STOPPED": ("retry", "重新发送"),
    "CONTEXT_TOO_LONG": ("retry", "缩短后重试"),
    "HANDOFF_FAILED": ("handoff", "换执行体"),
    "DISABLED": ("check_app", "启用执行体"),
    "WINDOW_NOT_FOUND": ("check_app", "打开应用"),
    "EXE_NOT_FOUND": ("check_app", "检查安装"),
    "DEBUG_PORT_FAIL": ("check_app", "检查应用"),
    "NO_DRIVABLE_PAGE": ("check_app", "打开聊天页"),
    # beta.4 M3 (B4-02/B4-10)
    "DESK_LOCK_TIMEOUT": ("wait_retry", "稍后重试"),
    "FALLBACK_FORBIDDEN": ("check_quota", "换模型或检查额度"),
    "OP_IN_FLIGHT": ("wait_retry", "稍后重试"),
    "HANDOFF_INFLIGHT": ("wait_retry", "等接力结束"),
    "COMPARE_INFLIGHT": ("wait_retry", "等对比结束"),
    "REVIEW_INFLIGHT": ("wait_retry", "等复核结束"),
    "NO_AGENT_AVAILABLE": ("check_app", "去安装/打开应用"),
    "SAFETY_GATE": ("none", "需在控制台确认"),
    "SKILL_GATE": ("none", "需在控制台确认"),
    "INPUT_TOO_LONG": ("none", "缩短后重发"),
    "TIER_SWITCH_FAILED": ("retry", "去掉档位重试"),
    "PREFLIGHT_REJECT": ("wait_retry", "稍后重试"),
    "AGENT_BUSY": ("wait_retry", "稍后重试"),
    "CONFIRM_REQUIRED": ("answer", "去确认"),
    "MISSING_INFO": ("answer", "去补充"),
    "TASK_CLOSED": ("none", "任务已归档"),
    "TASK_PAUSED": ("none", "先恢复任务"),
}


def _error_code_of(err) -> str:
    return str(err.get("code") if isinstance(err, dict) else (err or "")).strip().upper()


def action_for(err) -> dict:
    """把错误(码或 classify 结果)映射成用户下一步动作 {code,action,label}。

    保持既有兼容语义：未知码默认 retry/重试；多动作/复制诊断用 actions_for。
    """
    code = _error_code_of(err)
    action, label = _ERROR_ACTIONS.get(code, ("retry", "重试"))
    return {"code": code or "UNKNOWN", "action": action, "label": label}


_COPY_DIAG_ACTION = {"action": "copy_diag", "label": "复制诊断"}
_HANDOFF_SECONDARY_ACTIONS = frozenset({"check_quota", "check_app", "login",
                                        "wait_retry"})


def actions_for(err, *, retry_after=None) -> list[dict]:
    """错误 → 用户下一步动作列表（首项为主按钮，至少 1 项）。

    未知错误不假装能修：主按钮复制诊断，次按钮“仍然重试”（需确认）。
    wait_retry 只提示等待（可带 Retry-After 秒数），不自动重投。
    """
    code = _error_code_of(err)
    primary = _ERROR_ACTIONS.get(code)
    out: list[dict] = []
    if primary is None:
        out.append(dict(_COPY_DIAG_ACTION, primary=True))
        out.append({"action": "retry", "label": "仍然重试",
                    "primary": False, "confirm": True})
        return out
    action, label = primary
    if code == "RATE_LIMITED" and action == "wait_retry" and retry_after is not None:
        try:
            sec = max(1, int(round(float(retry_after))))
            label = "等待 %d 秒后重试" % sec
        except (TypeError, ValueError):
            pass
    if action != "none":
        item = {"action": action, "label": label, "primary": True}
        if code == "TIER_SWITCH_FAILED":
            item["drop_tiers"] = True
        out.append(item)
    if action in _HANDOFF_SECONDARY_ACTIONS and code != "NO_AGENT_AVAILABLE":
        out.append({"action": "handoff", "label": "换执行体", "primary": False})
    out.append(dict(_COPY_DIAG_ACTION, primary=(action == "none")))
    return out

# 关键词 → 错误码(顺序即优先级,先专后泛)
_RULES = [
    # ---- 签到/唤醒通道内部哨兵串(2026-12-26 L6): 必须先于通用规则, 否则落
    #      UNKNOWN 显示「未分类错误」; 覆盖 checkin_wake/ui_checkin 全部错误标记 ----
    (r"running_not_ready|already_running", "DEBUG_PORT_FAIL"),
    (r"not_checked_all_queries|get_fail_all_queries|no_alice_entries", "TIMEOUT"),
    (r"not_running_quiet|quiet_unsupported|not_running|launch_failed|launch_not_ready",
     "WINDOW_NOT_FOUND"),
    (r"login_required|login_unknown", "LOGIN_WALL"),
    (r"\bdesk_busy\b", "DESK_LOCK_TIMEOUT"),
    (r"bad_json", "VENDOR_REJECTED"),
    # ---- beta.4 M3: 桥侧/调度侧结构化短语（必须先于通用“超时/模型/安全闸”）----
    (r"等待桌面锁超时|desk[_ ]?lock.{0,10}timeout|DESK_LOCK_TIMEOUT",
     "DESK_LOCK_TIMEOUT"),
    (r"显式指定模型.{0,12}不自动降级|显式模型不自动降级|model_fallback_blocked|"
     r"\bFALLBACK_FORBIDDEN\b", "FALLBACK_FORBIDDEN"),
    (r"已有接力/复核/对比在执行|任务已有操作执行中|OP_IN_FLIGHT", "OP_IN_FLIGHT"),
    (r"正在接力中|HANDOFF_INFLIGHT", "HANDOFF_INFLIGHT"),
    (r"正在对比中|COMPARE_INFLIGHT", "COMPARE_INFLIGHT"),
    (r"正在复核中|REVIEW_INFLIGHT", "REVIEW_INFLIGHT"),
    (r"还没有可用的执行体|没有可用的执行体|无可用执行体|NO_AGENT_AVAILABLE",
     "NO_AGENT_AVAILABLE"),
    (r"技能调用被安全闸拒绝|技能安全闸拒绝|SKILL_GATE", "SKILL_GATE"),
    (r"被安全闸拒绝|安全闸拒绝|SAFETY_GATE", "SAFETY_GATE"),
    (r"文本太长.{0,16}发不出去|输入过长未发出|INPUT_TOO_LONG", "INPUT_TOO_LONG"),
    (r"产品档位不支持|TIER_SWITCH_FAILED", "TIER_SWITCH_FAILED"),
    (r"前置判定拒绝|PREFLIGHT_REJECT", "PREFLIGHT_REJECT"),
    (r"未找到.{0,8}可执行|可执行文件", "EXE_NOT_FOUND"),
    (r"模型凭据|还没有可用的模型|missing_credential|no api key for provider|端点鉴权失败|\bapi_key\b",
     "CREDENTIALS_MISSING"),
    (r"登录墙|请先登录|请重新登录|登录已过期|登录失效|未登录|session expired|\blogin\b",
     "LOGIN_WALL"),
    (r"未安装|没有安装|请确认已安装|未找到.{0,24}安装(?:位置|包|目录|程序)?", "APP_NOT_INSTALLED"),
    (r"调试口未能启动|调试端口", "DEBUG_PORT_FAIL"),
    (r"秒退|坏版本|应用损坏|OpenCode 启动失败|启动失败(?:\s*rc=|:)|启动后未找到窗口|ShellExecute failed",
     "APP_BROKEN"),
    # 2026-12-20 实测(QwenWork _find_window): 没启动/窗口没起来, 不同于上面的
    # "启动后仍找不到窗口"(已拉起但没出来 = 应用坏了)。
    (r"未找到.{0,16}客户端窗口|客户端窗口.{0,8}(?:未找到|不存在)|"
     r"no client window found", "WINDOW_NOT_FOUND"),
    (r"无可驱动页面|无驱动页面", "NO_DRIVABLE_PAGE"),
    (r"等你回答|等待你回答|等待你的回复|ask[-_ ]?user", "ASK_USER"),
    (r"手动终止|终止输出|已被手动停止|用户已停止当前回合|\baborted\b", "STOPPED"),
    (r"上下文长度|上下文超限|超过最大限制|context length|context window",
     "CONTEXT_TOO_LONG"),
    (r"技能菜单没有|技能菜单里找不到|技能菜单.{0,12}0\s*行|技能标签|"
     r"斜杠菜单没有技能|技能后写入任务文本失败|标签在.*丢失", "SKILL_NOT_FOUND"),
    (r"被用户打断|用户打断|检测到用户操作|用户正在操作|用户接管|用户操作中断|"
     r"前台被切换|窗口被切换|输入时前台|用户切换窗口", "USER_INTERRUPTED"),
    (r"附件上传失败|上传附件|添加本地文件 not found|附件没有出现在|附件没有随消息发出",
     "ATTACH_FAIL"),
    (r"发送未生效|发送失败|输入未生效|编辑器拒绝写入|"
     r"输入框回显校验|提示词未落入输入框|提示词仍停留在输入框", "SEND_FAIL"),
    (r"产品档位没切过去|不支持切上下文|不支持切思考|不支持\s*Max|驱动没有切思考|"
     r"模式菜单没有|模式切换未生效|未找到豆包模型选择器芯片|"
     r"模型切换未验证|模型切换未生效|芯片仍为|模型芯片|模型面板|模型切换|"
     r"读不到当前模型|读不到模型名|模型没切过去|模型下拉里没有匹配|"
     r"模式只支持|模式入口|窗口形态|入口 not found|页切换未生效|页面切换未生效|"
     r"不支持的.{0,20}推理|不支持的.{0,20}档|不认识的推理档位|推理强度|"
     r"不认识的思考强度|思考强度切换未验证|思考强度.{0,12}仍不是|"
     r"没有思考强度(?:子菜单|控件)|思考强度菜单没有|思考强度选项不可点击|"
     r"模型菜单里没有可点击|千问办公模型芯片|"
     r"没有\s*Max\s*开关|没有.{0,8}开关|未声明可用推理档|没有可用的推理档|"
     r"OpenCode model(?:s|\.list).{0,30}(?:失败|无法解析|缺少)|模型列表读取失败|"
     r"档位浮层|hover 信息层|信息卡没出来|信息层没出来",
     "MODEL_SWITCH_FAIL"),
    (r"积分不足|积分用尽|积分已用完|积分已耗尽|积分耗尽|积分额度已耗尽|积分额度不足|"
     r"额度不足|额度已用完|额度已耗尽|"
     r"今日额度|免费额度|余额不足|配额耗尽|配额不足|升级会员继续|升级套餐继续|"
     r"credits?\s*(exhausted|insufficient)|insufficient\s+(?:quota|credits?|balance)|"
     r"out of credits|quota\s*(?:exceeded|exhausted)",
     "QUOTA_EXHAUSTED"),
    (r"端点限流|请求被限流|请求太频繁|\(429\)|rate.?limit|too many requests|"
     r"请求(?:过于)?频繁", "RATE_LIMITED"),
    # 账号被风控/限制（WorkBuddy 国际版实测 11140 / "Your account has been
    # restricted due to unusual activity"）：不是模型问题，重试无意义。
    (r"account\s+has\s+been\s+restricted|account\s+(?:is|was)\s+restricted|"
     r"unusual\s+activity\s+on\s+this\s+account|restricted\s+due\s+to\s+unusual|"
     r"accounts?\s+restricted|(?:账号|账户)(?:已被|被|已)?(?:限制|受限)|"
     r"账号异常活动|账号风险|风控拦截|限制.{0,6}申诉|\b11140\b",
     "ACCOUNT_RESTRICTED"),
    (r"模型已失效|模型当前不可用|当前模型不可用|切换模型后继续|排队提醒.{0,20}请求量较高|"
     r"目前排在\s*\d+\s*位|当前账号不可用|模型下拉里没有|模型列表里没有",
     "MODEL_UNAVAILABLE"),
    (r"未配置\s*OpenAI\s*兼容端点|base_url 必须|manifest\.[a-z0-9_.]+\s*必填|"
     r"manifest\.cdp|js 模式需要|真鼠标模式需要|skill 不能为空|model 不能为空|"
     r"未知的无头\s*CLI\s*规格|配置缺失或不完整|尚未接入",
     "CONFIG_INVALID"),
    (r"含异常标记|本轮报错.{0,12}任务未执行|CLI 执行失败|没有返回最终结果|"
     r"QwenWork 任务失败", "VENDOR_REJECTED"),
    (r"未采集到回复", "TIMEOUT"),
    (r"收集为空|0 字符|收集 0|未含「8」|没有任何输出|没有生成正文|无输出|"
     r"没有返回文本结果|端点返回空回复", "COLLECT_EMPTY"),
    (r"残留草稿|不含原任务内容|侧栏未找到会话|无法进入全新会话|"
     r"跟进目标会话未记录|找不到任务.{0,40}的会话记录|当前会话未切换|未找到「新的任务」按钮|"
     r"不在「[^」]+」模式页|已拒绝续发以免新建任务|模式页不符",
     "SESSION_MISMATCH"),
    (r"聊天面板|欢迎页|Waiting for work|聊天输入框未就绪|信任.{0,6}引导|"
     r"主页面未找到|窗口未找到|窗口不可见|疑似停在设置页|无法将.{0,20}窗口置前|"
     r"不在前台或被遮挡|不在前台|被遮挡|"
     r"输入框|发送按钮", "PANEL_CLOSED"),
    (r"选择器|selector", "SELECTOR_MISS"),
    (r"CDP 投递失败|CDP path 不在白名单|JS 异常|js 异常|窗口度量读取失败|"
     r"Cannot read properties of null|getBoundingClientRect|cannot access local variable|"
     r"无法加载.{0,24}cdp_driver|无法加载驱动模块",
     "BRIDGE_ERROR"),
    (r"网络错误|网络异常|连接失败|connection (?:error|refused|reset)|network error|"
     r"端点错误|no close frame received or sent", "NETWORK_ERROR"),
    (r"受限|带锁|需升级|需订阅", "MODEL_UNAVAILABLE"),
    (r"忙碌|正在处理上一", "BUSY"),
    (r"超时", "TIMEOUT"),
    (r"停用|未注册|未启用", "DISABLED"),
    (r"需你选择|等待你的选择|任选其一|请提供", "FORK_NEEDS_HUMAN"),
]


def classify(text: str) -> dict:
    """把一段失败描述分类成标准错误 {code, category, label, hint}。

    分类顺序: 服务端下发规则(远端修复通道) → 本地规则表 → UNKNOWN。
    下发规则来自心跳 cfg 白名单键 error_rules([{pattern, code}]),落盘在
    RUNTIME_CFG_FILE——桥侧分析机器级故障后即可下发新规则,客户端无需升级。
    """
    t = text or ""
    # 服务端下发规则优先(远端修复闭环)——落盘路径与 telemetry 心跳白名单一致
    try:
        cfg_path = RUNTIME_CFG_FILE
        if cfg_path.exists():
            rules = (json.loads(cfg_path.read_text(encoding="utf-8"))
                     or {}).get("error_rules") or []
            for r in rules:
                pat, code = r.get("pattern"), r.get("code")
                if pat and code in CODES and re.search(pat, t, re.I):
                    cat, label, hint = CODES[code]
                    return {"code": code, "category": cat, "label": label,
                            "hint": hint, "rule": "server"}
    except Exception:
        pass
    for pat, code in _RULES:
        if re.search(pat, t, re.I):
            cat, label, hint = CODES[code]
            return {"code": code, "category": cat, "label": label,
                    "hint": hint}
    cat, label, hint = CODES["UNKNOWN"]
    return {"code": "UNKNOWN", "category": cat, "label": label,
            "hint": hint, "raw": t[:160]}


def record_health(agent: str, ok: bool, text: str = "",
                  source: str = "verify", stage: str = "health",
                  seconds=None, ledger: bool = True) -> dict:
    """记一笔执行体健康(verify/deliver/onboard 共用这一个入口)。"""
    err = None if ok else classify(text)
    with _lock:
        data = _load()
        data[agent] = {
            "ok": ok, "ts": time.time(), "source": source,
            "error": err,
            "last_reply": (text or "")[:200] if not ok else "",
        }
        _save(data)
    if not ok and ledger:
        # beta.3 B3-02: 失败同时落本地脱敏账本(只存白名单字段, 绝不存原文)。
        try:
            import failure_ledger
            failure_ledger.record_failure(agent, err, stage=stage,
                                          source=source, seconds=seconds)
        except Exception:
            pass
    return {"agent": agent, "ok": ok, "error": err}


def reclassify(err: dict) -> dict | None:
    """历史 UNKNOWN 错误按现行分类表重判(回填用)。

    只处理 code == "UNKNOWN" 且带原始报错的记录: 现在能归类 → 返回新记录
    (保留 raw, 标注 reclassified_from/at); 仍归不了 → None, 不假装已归类。
    """
    if not isinstance(err, dict) or err.get("code") != "UNKNOWN":
        return None
    raw = str(err.get("raw") or "")
    if not raw:
        return None
    new = classify(raw)
    if new.get("code") == "UNKNOWN":
        return None
    new["raw"] = err.get("raw")
    new["reclassified_from"] = "UNKNOWN"
    new["reclassified_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    return new


def reconcile(latest_ok_ts: dict) -> list[dict]:
    """健康账本自愈(2026-12-20): 投递/续发/接力记的红叉, 之后同执行体明明有
    成功投递记录(sessions.jsonl), 账本却没被刷绿 —— 旧版本成功不落账 / 写入被吞。
    控制台会一直显示上一次的失败。按证据翻绿, 上一次的错误留在 prev_error。

    latest_ok_ts: {agent: 最近一次成功投递/回合的时间戳}。返回被修正的条目。
    """
    fixed: list[dict] = []
    with _lock:
        data = _load()
        for agent, ok_ts in (latest_ok_ts or {}).items():
            ent = data.get(agent)
            if not isinstance(ent, dict) or ent.get("ok") is not False:
                continue
            if ent.get("source") not in ("deliver", "follow_up", "handoff"):
                continue
            if float(ok_ts or 0) <= float(ent.get("ts") or 0):
                continue
            data[agent] = {
                "ok": True, "ts": float(ok_ts), "source": "reconcile",
                "error": None, "last_reply": "",
                "prev_error": ent.get("error"), "prev_ts": ent.get("ts"),
                "reconciled_ts": time.time(),
            }
            fixed.append({"agent": agent,
                          "prev_code": (ent.get("error") or {}).get("code"),
                          "ok_ts": float(ok_ts)})
        if fixed:
            _save(data)
    return fixed


def health() -> dict:
    """全量健康账本(控制台/SDK/onboard 的唯一读取口)。"""
    return _load()


# 需要先处理账号/凭据、重试无意义的健康失败码。用于派发前快速止损失败与任务计划冻结。
ACCOUNT_BLOCK_CODES = frozenset({
    "QUOTA_EXHAUSTED", "RATE_LIMITED", "LOGIN_WALL", "CREDENTIALS_MISSING",
    "ACCOUNT_RESTRICTED",
})


def known_block(agent: str, ttl_s: float = 600.0) -> dict | None:
    """执行体近期是否已知处于额度/限流/登录等账号阻塞态；返回错误详情或 None。"""
    if not agent:
        return None
    try:
        ent = _load().get(agent) or {}
        if ent.get("ok") is not False:
            return None
        if float(ent.get("ts") or 0) + float(ttl_s) < time.time():
            return None
        err = ent.get("error") or {}
        code = err.get("code") if isinstance(err, dict) else ""
        if code not in ACCOUNT_BLOCK_CODES:
            return None
        out = dict(err)
        out.setdefault("ts", ent.get("ts"))
        out.setdefault("source", ent.get("source") or "")
        return out
    except Exception:
        return None


# ---------------- 额度耗尽：确定性识别与状态(2026-12-21) -----------------------
# 用户拷问: 某执行体已经报"积分已用完", 下一个任务却还在用它的付费档跑 —— 说明没有
# 自动识别与切换能力; 而没有大模型帮忙判断时, 纯离线靠什么判断? 答案是不靠模型,
# 只靠两样本地事实做确定性规则:
#   ① 表: model_catalog 里每个模型的 free 标记(哪个执行体、哪个模型是免费档);
#   ② 状态: 本模块记录"该执行体付费档已报过 QUOTA_EXHAUSTED"(直到某次非免费档投递
#      成功才清 —— 说明充值/重置了)。
# 规则落在 agent_router.pick_model / deliver 与 m2_api.dispatch(见那里的注释):
#   付费额度已知耗尽 → 未显式点名模型时直接用免费档; 付费档失败报 QUOTA_EXHAUSTED →
#   自动改用免费档重投一次; 该执行体目录里没有免费档 → 不降级, 明确落 QUOTA_EXHAUSTED。

QUOTA_STATE_FILE = ROOT / "data" / "quota_state.json"


def _q_load() -> dict:
    try:
        d = json.loads(QUOTA_STATE_FILE.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _q_save(data: dict) -> None:
    try:
        QUOTA_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = QUOTA_STATE_FILE.with_name("%s.tmp.%d.%d"
                                         % (QUOTA_STATE_FILE.name, os.getpid(),
                                            next(_tmp_seq)))
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        for _ in range(6):
            try:
                os.replace(str(tmp), str(QUOTA_STATE_FILE))
                return
            except PermissionError:
                time.sleep(0.05)
    except Exception:
        pass


def note_quota_exhausted(agent: str, model: str = "", detail: str = "") -> dict | None:
    """记一笔"该执行体付费额度已耗尽"(幂等累积; 直到 clear_quota_block)。"""
    if not agent:
        return None
    with _lock:
        data = _q_load()
        ent = data.get(agent) if isinstance(data.get(agent), dict) else {}
        now = time.time()
        ent.update({"ts": now, "model": str(model or ent.get("model") or ""),
                    "detail": (detail or "")[:200],
                    "count": int(ent.get("count") or 0) + 1})
        ent.setdefault("since", now)
        data[agent] = ent
        _q_save(data)
    return ent


def clear_quota_block(agent: str) -> None:
    """付费档投递成功 → 说明额度恢复, 清掉耗尽记录。"""
    if not agent:
        return
    with _lock:
        data = _q_load()
        if agent in data:
            data.pop(agent, None)
            _q_save(data)


def quota_blocked(agent: str) -> dict | None:
    """该执行体付费额度是否已知耗尽(有记录 → 返回记录, 否则 None)。"""
    if not agent:
        return None
    try:
        ent = _q_load().get(agent)
        return ent if isinstance(ent, dict) else None
    except Exception:
        return None


# beta.4 M2-B: 429 跨进程冷却/熔断状态（按 agent + model 维度，原子替换落盘）。
# 连续失败达到阈值后指数退避并标记 circuit_open；成功投递后清除。
RATE_STATE_FILE = ROOT / "data" / "rate_cooldown.json"
_RATE_THRESHOLD = 2


def _r_load() -> dict:
    try:
        d = json.loads(RATE_STATE_FILE.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _r_save(data: dict) -> None:
    try:
        RATE_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = RATE_STATE_FILE.with_name("%s.tmp.%d.%d"
                                        % (RATE_STATE_FILE.name, os.getpid(),
                                           next(_tmp_seq)))
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        for _ in range(6):
            try:
                os.replace(str(tmp), str(RATE_STATE_FILE))
                return
            except PermissionError:
                time.sleep(0.05)
    except Exception:
        pass


def _rate_key(agent: str, model: str = "") -> str:
    return "%s|%s" % (str(agent or "").strip().lower(),
                      str(model or "").strip() or "*")


def record_rate_limit(agent: str, model: str = "", retry_after=None,
                      now: float | None = None) -> dict | None:
    """记录一次 429：计算冷却 TTL；达到阈值后指数退避并熔断（circuit_open）。"""
    if not agent:
        return None
    now_ts = float(now if now is not None else time.time())
    try:
        ra = float(retry_after) if retry_after is not None else None
    except (TypeError, ValueError):
        ra = None
    base = max(1.0, min(3600.0, ra if ra is not None else 30.0))
    key = _rate_key(agent, model)
    with _lock:
        data = _r_load()
        ent = data.get(key) if isinstance(data.get(key), dict) else {}
        count = int(ent.get("count") or 0) + 1
        mult = (2 ** min(count - 1, 5)) if count >= _RATE_THRESHOLD else 1
        ttl = min(3600.0, base * mult)
        ent.update({
            "agent": str(agent or ""), "model": str(model or ""),
            "count": count, "first_ts": float(ent.get("first_ts") or now_ts),
            "last_ts": now_ts, "until": now_ts + ttl,
            "retry_after": round(ttl, 2), "base_retry_after": base,
            "circuit_open": count >= _RATE_THRESHOLD,
            "probe_until": 0,
        })
        data[key] = ent
        _r_save(data)
    return ent


def rate_cooldown(agent: str, model: str = "",
                  now: float | None = None) -> dict | None:
    """查询是否仍在 429 冷却中；返回带 remaining_s 的条目，否则 None。"""
    if not agent:
        return None
    now_ts = float(now if now is not None else time.time())
    try:
        data = _r_load()
    except Exception:
        return None
    a = str(agent or "").strip().lower()
    keys = []
    m = str(model or "").strip()
    if m:
        keys.extend([_rate_key(a, m), _rate_key(a, "")])
    else:
        keys.append(_rate_key(a, ""))
        keys.extend(k for k in data if str(k).startswith(a + "|"))
    best = None
    for k in keys:
        ent = data.get(k)
        if not isinstance(ent, dict):
            continue
        try:
            until = float(ent.get("until") or 0)
        except (TypeError, ValueError):
            continue
        if until > now_ts and (best is None or until > float(best.get("until") or 0)):
            best = dict(ent)
    if best is not None:
        best["remaining_s"] = max(1, int(round(float(best["until"]) - now_ts)))
        return best
    return None


def _rate_keys_for(agent: str, model: str, data: dict) -> list[str]:
    a = str(agent or "").strip().lower()
    m = str(model or "").strip()
    if m:
        return [_rate_key(a, m), _rate_key(a, "")]
    return [_rate_key(a, "")] + [k for k in data if str(k).startswith(a + "|")]


_RATE_LOCK_FAILED = object()


def _rate_state_locked(fn):
    """在跨进程 state 锁内执行读改写；拿不到锁时返回 _RATE_LOCK_FAILED。"""
    hold = True
    try:
        import desk_lock
        lock_path = RATE_STATE_FILE.with_name(RATE_STATE_FILE.name + ".lock")
        deadline = time.time() + 0.5
        while True:
            hold = desk_lock.try_file_lock(lock_path)
            if hold is not None or time.time() >= deadline:
                break
            time.sleep(0.01)
    except Exception:
        hold = True
    if hold is None:
        return _RATE_LOCK_FAILED
    try:
        return fn()
    finally:
        try:
            if hold is not True:
                import desk_lock
                desk_lock.release_file_lock(hold)
        except Exception:
            pass


def rate_gate(agent: str, model: str = "",
              now: float | None = None, lease_s: float = 60.0) -> dict | None:
    """投递前的 429 闸门: 冷却期内阻断; 冷却到期且熔断过则只放行一个 half-open 探针。

    返回 dict 表示继续阻断(remaining_s/half_open); None 表示允许本次投递。
    探针失败会由 record_rate_limit 重新开熔断并递增 count; 成功由 clear_rate_limit 清除。
    """
    if not agent:
        return None
    now_ts = float(now if now is not None else time.time())
    try:
        lease = max(1.0, min(300.0, float(lease_s)))
    except (TypeError, ValueError):
        lease = 60.0

    def _claim() -> dict | None:
        try:
            data = _r_load()
        except Exception:
            data = {}
        keys = _rate_keys_for(agent, model, data)
        active = None
        probe_busy = None
        expired_circuit = []
        for k in keys:
            ent = data.get(k)
            if not isinstance(ent, dict):
                continue
            try:
                until = float(ent.get("until") or 0)
            except (TypeError, ValueError):
                until = 0.0
            if until > now_ts:
                if active is None or until > float(active.get("until") or 0):
                    active = dict(ent)
                continue
            if not ent.get("circuit_open"):
                continue
            try:
                probe_until = float(ent.get("probe_until") or 0)
            except (TypeError, ValueError):
                probe_until = 0.0
            if probe_until > now_ts:
                if probe_busy is None or probe_until > float(probe_busy.get("probe_until") or 0):
                    probe_busy = dict(ent)
                continue
            expired_circuit.append((str(k), ent))
        if active is not None:
            active["remaining_s"] = max(
                1, int(round(float(active.get("until") or now_ts) - now_ts)))
            return active
        if probe_busy is not None:
            out = dict(probe_busy)
            out["remaining_s"] = max(
                1, int(round(float(probe_busy.get("probe_until") or now_ts) - now_ts)))
            out["half_open"] = True
            out["half_open_busy"] = True
            return out
        if not expired_circuit:
            return None
        # 只放行一个探针：原子写入租约，其余并发请求看到 probe_until 后继续阻断。
        key, ent = max(expired_circuit,
                       key=lambda kv: float(kv[1].get("until") or 0))
        ent = dict(ent)
        ent["probe_until"] = now_ts + lease
        ent["probe_started_ts"] = now_ts
        ent["half_open_probes"] = int(ent.get("half_open_probes") or 0) + 1
        data[key] = ent
        _r_save(data)
        return None

    res = _rate_state_locked(_claim)
    if res is _RATE_LOCK_FAILED:
        # 锁被其它进程占用且未拿到结果: 保守阻断 1 秒，避免并发集中打上游。
        return {"remaining_s": 1, "half_open": True, "phase": "lock_busy"}
    return res


def clear_rate_limit(agent: str, model: str = "") -> None:
    """成功投递后清除该 agent(+model) 的限流/熔断记录。"""
    if not agent:
        return
    with _lock:
        data = _r_load()
        changed = False
        k1 = _rate_key(agent, model)
        if k1 in data:
            data.pop(k1, None)
            changed = True
        if model:
            k2 = _rate_key(agent, "")
            if k2 in data:
                data.pop(k2, None)
                changed = True
        if changed:
            _r_save(data)


# 有些执行体把"积分已用完"当普通回复吐出来(实测 WorkBuddy: 回复正文就是
# "积分已用完，请购买积分或升级套餐"): 整段回复只有这类提示短句时, 它是阻塞提示
# 而不是任务结果。只认"整段恰好是提示语"(锚定首尾, ≤120 字, ≤3 行), 长答案里顺带
# 引用这些词不算 —— 避免误杀正常正文。
_QUOTA_NOTICE_FULL_RE = re.compile(
    r"^\s*(?:执行失败[:：]\s*)?(?:您|你)?(?:的)?(?:账户|账号)?(?:下)?(?:可用的?)?"
    r"(?:积分|额度|余额|配额)(?:额度|积分)?(?:已用完|已用尽|不足|已耗尽|耗尽)"
    r"(?:[，,。.！!\s]*(?:请购买积分或升级套餐|请购买积分|请充值|"
    r"请升级(?:会员|套餐)?|升级(?:会员|套餐).*))?\s*$")


def is_quota_notice_reply(reply: str) -> bool:
    """这条"回复"是不是整段只有额度/积分不足的提示语(而非任务结果)。"""
    t = (reply or "").strip()
    if not t or len(t) > 120:
        return False
    lines = [ln.strip() for ln in t.splitlines() if ln.strip()]
    if not lines or len(lines) > 3:
        return False
    joined = "".join(lines)
    if _QUOTA_NOTICE_FULL_RE.match(joined):
        return True
    return all(_QUOTA_NOTICE_FULL_RE.match(ln) is not None for ln in lines)


# 2026-12-25 WorkBuddy 国际版实测：账号被限制时客户端把提示当普通回复返回
# ("Your account has been restricted due to unusual activity" / Task interrupted
# / 11140)。整段只是这类提示时改判失败，由 classify -> ACCOUNT_RESTRICTED 处理。
_ACCOUNT_RESTRICTED_REPLY_RE = re.compile(
    r"(?:your\s+)?account\s+has\s+been\s+restricted|"
    r"account\s+(?:is|was)\s+restricted|"
    r"unusual\s+activity\s+on\s+this\s+account|"
    r"restricted\s+due\s+to\s+unusual\s+activity|"
    r"(?:账号|账户)(?:已被|被|已)?(?:限制|受限)|账号异常活动|风控拦截",
    re.I)


_ACCOUNT_RESTRICTED_ZH_FULL_RE = re.compile(
    r"^\s*(?:执行失败\s*[:：]\s*)?(?:任务已中断\s*[:：]?\s*)?"
    r"(?:你的|您的)?(?:账号|账户)(?:已被|被|已|存在)?"
    r"(?:限制|受限|异常活动|风险)(?:[，,。.!\s：:].*)?\s*$")


def is_account_restricted_reply(reply: str) -> bool:
    """整段回复是否只是「账号被限制」提示（不是任务结果）。

    仅认整段提示：英文官方短句或中文完整短句；正文中顺带讨论「账号受限」
    不作为提示语（避免把正常答案误判失败）。
    """
    t = (reply or "").strip()
    if not t or len(t) > 400:
        return False
    low = t.lower()
    if ("your account has been restricted" in low
            or "unusual activity on this account" in low
            or "restricted due to unusual activity" in low):
        return True
    return bool(_ACCOUNT_RESTRICTED_ZH_FULL_RE.match(t))


RETIRED_AGENTS = frozenset({"qoder", "doubaox", "douyin", "douyin-cli"})


def prune_retired(retired: set[str] | frozenset[str] | None = None) -> list[str]:
    """清理已下线执行体在健康账本中的残留条目。"""
    drop = set(retired or RETIRED_AGENTS)
    with _lock:
        data = _load()
        removed = [a for a in list(data.keys()) if a in drop]
        if removed:
            for a in removed:
                data.pop(a, None)
            _save(data)
    return sorted(removed)


def summary() -> dict:
    """聚合: 每执行体 ok/err 分类计数(报表用)。"""
    data = _load()
    out = {}
    for agent, h in data.items():
        if agent in RETIRED_AGENTS:
            continue
        e = h.get("error") or {}
        out[agent] = {"ok": h.get("ok"),
                      "code": (e or {}).get("code", "OK"),
                      "category": (e or {}).get("category", "ok"),
                      "source": h.get("source"),
                      "age_s": round(time.time() - h.get("ts", 0), 0)}
    return out


def _load() -> dict:
    try:
        return json.loads(HEALTH_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save(data: dict) -> None:
    """原子落盘: 唯一临时文件 + os.replace(退避重试, Windows 目标被占用会拒绝)。"""
    HEALTH_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = HEALTH_FILE.with_name("%s.tmp.%d.%d"
                                % (HEALTH_FILE.name, os.getpid(), next(_tmp_seq)))
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    last: OSError | None = None
    for i in range(6):
        try:
            os.replace(str(tmp), str(HEALTH_FILE))
            return
        except OSError as e:
            last = e
            time.sleep(0.02 * (2 ** min(i, 4)))
    try:
        tmp.unlink()
    except Exception:
        pass
    raise last if last else RuntimeError("健康账本落盘失败")
