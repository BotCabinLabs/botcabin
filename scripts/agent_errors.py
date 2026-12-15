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

import json
import re
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HEALTH_FILE = ROOT / "data" / "agent_health.json"

# 错误码表: code -> (category, 中文标签, 调参指引)
CODES = {
    "APP_NOT_INSTALLED": ("env", "应用未安装",
                          "安装该应用后重跑验收"),
    "APP_BROKEN": ("env", "应用损坏/坏版本",
                   "修复应用或回滚到版本目录(如 .qoder-versions 旧版)"),
    "LOGIN_WALL": ("env", "应用停在登录墙",
                   "手动登录一次(登录态保留)再验收"),
    "PANEL_CLOSED": ("ui", "聊天面板未打开",
                     "把应用打开到聊天界面(或点开面板开关)再验收"),
    "SELECTOR_MISS": ("ui", "输入框选择器未命中",
                      "devtools 查真实 selector 填 manifest 的 input_selector"),
    "MODEL_UNAVAILABLE": ("account", "模型已失效/不可用",
                          "在该应用内切换可用模型(或更新模型目录)后重试"),
    "QUOTA_EXHAUSTED": ("account", "额度/积分不足",
                        "签到/充值或切换免费档后重试"),
    "SEND_FAIL": ("ui", "发送未生效",
                  "send_mode 改 real_mouse(框架校验 isTrusted)或查选择器"),
    "COLLECT_EMPTY": ("ui", "收集为空(版本差异)",
                      "收集域被污染/容器类名不同——报桥侧按该版本调收集选择器"),
    "NO_DRIVABLE_PAGE": ("ui", "无可驱动页面",
                         "应用未带调试口运行/聊天页未开——确认安装位与启动参数"),
    "DEBUG_PORT_FAIL": ("env", "调试口未能启动",
                        "端口占用换端口;应用秒退先修复应用"),
    "EXE_NOT_FOUND": ("env", "可执行文件未找到",
                      "exe_candidates 填对完整路径(注意 exe 双名)"),
    "TIMEOUT": ("flow", "超时",
                "任务超时未回——查执行体界面是否卡在分叉/额度"),
    "FORK_NEEDS_HUMAN": ("flow", "分叉待用户选择",
                         "在任务中心选择或 follow_up 把选择发回同会话"),
    "BUSY": ("flow", "执行体忙碌", "等待或 stop 上一单"),
    "DISABLED": ("env", "执行体已停用", "控制台启用后重跑"),
    "OK": ("ok", "正常", ""),
    "UNKNOWN": ("framework", "未分类错误",
                "带完整报错上报桥侧(分类表扩充)"),
}

# 关键词 → 错误码(顺序即优先级,先专后泛)
_RULES = [
    (r"未找到.{0,8}可执行|可执行文件", "EXE_NOT_FOUND"),
    (r"登录墙|请先登录|login", "LOGIN_WALL"),
    (r"未安装|没有安装|请确认已安装", "APP_NOT_INSTALLED"),
    (r"调试口未能启动|调试端口", "DEBUG_PORT_FAIL"),
    (r"秒退|坏版本|应用损坏", "APP_BROKEN"),
    (r"无可驱动页面|无驱动页面", "NO_DRIVABLE_PAGE"),
    (r"模型已失效|模型当前不可用|切换模型后继续|排队提醒.{0,20}请求量较高|目前排在\s*\d+\s*位",
     "MODEL_UNAVAILABLE"),
    (r"积分不足|额度不足|credits?\s*(exhausted|insufficient)|out of credits",
     "QUOTA_EXHAUSTED"),
    (r"发送未生效|发送失败", "SEND_FAIL"),
    (r"收集为空|0 字符|收集 0|未含「8」", "COLLECT_EMPTY"),
    (r"聊天面板|欢迎页|Waiting for work|聊天输入框未就绪|信任.{0,6}引导", "PANEL_CLOSED"),
    (r"选择器|selector", "SELECTOR_MISS"),
    (r"忙碌|正在处理上一", "BUSY"),
    (r"超时", "TIMEOUT"),
    (r"停用", "DISABLED"),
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
        cfg_path = ROOT / "data" / "runtime_config.json"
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
                  source: str = "verify") -> dict:
    """记一笔执行体健康(verify/deliver/onboard 共用这一个入口)。"""
    err = None if ok else classify(text)
    data = _load()
    data[agent] = {
        "ok": ok, "ts": time.time(), "source": source,
        "error": err,
        "last_reply": (text or "")[:200] if not ok else "",
    }
    _save(data)
    return {"agent": agent, "ok": ok, "error": err}


def health() -> dict:
    """全量健康账本(控制台/SDK/onboard 的唯一读取口)。"""
    return _load()


def summary() -> dict:
    """聚合: 每执行体 ok/err 分类计数(报表用)。"""
    data = _load()
    out = {}
    for agent, h in data.items():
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
    HEALTH_FILE.parent.mkdir(parents=True, exist_ok=True)
    HEALTH_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=1),
                           encoding="utf-8")
