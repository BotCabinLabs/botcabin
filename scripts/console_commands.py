# -*- coding: utf-8 -*-
"""console_commands.py —— 控制台的斜杠命令（本地命令，不发任务）。

设计参考（同类产品的做法）：
  · Slack / Discord：`/command args` 由客户端解析、服务端执行，命令有注册表；
  · VS Code 命令面板：输入即过滤，上下键选择，回车执行；
  · Claude Code / ChatGPT：`/help` `/clear` `/model` 这类**本地命令**与
    「转发给模型的技能」在同一个输入框里，用前缀区分。

BotCabin 的取法：
  · 一条注册表（本文件），每条命令声明 name/aliases/args/desc/handler；
  · 前端在输入框里检测 `/` 前缀，列出**本地命令 + 当前执行体的技能**；
  · 本地命令由 `POST /api/console/command` 执行，**不走任务派发**（不花积分、不进队列）；
  · 技能走原有链路（填进 skill 字段随任务发给执行体）。

安全边界：
  · 只注册**只读**或**用户显式可逆**的命令（status/agents/tiers/diag/checkin/help）；
  · 不提供停止任务、删除、改配置这类高风险命令（那些留在页面按钮上，有确认）；
  · 只在本机 API（127.0.0.1 + CSRF 头）可用。
"""
from __future__ import annotations

import json
import time

AGENTS_CHECKIN = ("workbuddy", "trae", "doubao")


def _j(obj) -> dict:
    return obj


# ---------------------------------------------------------------- 各命令的实现
def cmd_help(args: list[str]) -> dict:
    rows = []
    for c in COMMANDS:
        rows.append("/%s%s — %s" % (c["name"],
                                    (" " + c["args"]) if c.get("args") else "",
                                    c["desc"]))
    return {"ok": True, "title": "可用命令", "lines": rows}


def cmd_status(args: list[str]) -> dict:
    import xiaozhi_entry as xz
    ent = xz.status()
    lines = [
        # 命令只能经本机桥执行, 能走到这里就说明桥在跑
        "本机桥：127.0.0.1:8877（在线）",
        "语音入口：%s" % ("已连接" if ent["relay_connected"]
                       else ("已配对未连接" if ent["paired"] else "未接入")),
        "开机自启：%s" % json.dumps(xz.autostart_state(), ensure_ascii=False),
    ]
    try:
        import model_catalog
        lines.append("签到预设：%s" % json.dumps(
            [x.get("id") for x in __import__("recurring").load()],
            ensure_ascii=False))
    except Exception:
        pass
    return {"ok": True, "title": "状态", "lines": lines}


def cmd_agents(args: list[str]) -> dict:
    import agent_adapter
    rows = []
    for name in ("workbuddy", "codebuddy", "trae", "doubao", "qwenwork"):
        try:
            caps = agent_adapter.get_adapter(name).capabilities()
        except Exception as e:
            rows.append("%-10s 读取失败：%s" % (name, str(e)[:60]))
            continue
        sw = (caps.get("tier_controls") or {}).get("switch") or {}
        kinds = [k for k, v in sw.items() if v]
        rows.append("%-10s 模型 %-3d 档位可切：%s" % (
            name, len(caps.get("models") or []),
            "/".join(kinds) if kinds else "—"))
    return {"ok": True, "title": "执行体", "lines": rows}


def cmd_tiers(args: list[str]) -> dict:
    if not args:
        return {"ok": False, "title": "用法",
                "lines": ["/tiers <agent> [model]  例如：/tiers workbuddy GLM-5.3"]}
    import agent_adapter
    agent = args[0].lower()
    model = args[1] if len(args) > 1 else None
    try:
        ad = agent_adapter.get_adapter(agent)
    except Exception as e:
        return {"ok": False, "title": "读档位失败", "lines": [str(e)[:120]]}
    ctl = (ad.capabilities().get("tier_controls") or {})
    if not ctl.get("read"):
        return {"ok": False, "title": "不支持",
                "lines": ["%s 还没有可读的产品档位" % agent]}
    try:
        r = ad.driver.product_params(model)
    except Exception as e:
        return {"ok": False, "title": "读档位失败", "lines": [str(e)[:160]]}
    lines = ["模型：%s" % (r.get("model") or model or "当前")]
    ctx = r.get("context") or {}
    if ctx.get("supported"):
        lines.append("上下文：%s（可选 %s）" % (
            ctx.get("current"), "/".join(ctx.get("levels") or [])))
    th = r.get("thinking") or {}
    if th.get("supported"):
        lines.append("思考强度：%s（可选 %s）" % (
            th.get("current"), "/".join(th.get("levels") or [])))
    elif th.get("fixed"):
        lines.append("思考强度：固定 %s" % th["fixed"])
    mx = r.get("max") or {}
    if mx.get("supported"):
        lines.append("Max：%s" % ("开" if mx.get("current") else "关"))
    return {"ok": True, "title": "产品档位", "lines": lines}


def cmd_checkin(args: list[str]) -> dict:
    targets = [args[0].lower()] if args else list(AGENTS_CHECKIN)
    import ui_checkin
    lines = []
    ok_any = False
    for a in targets:
        try:
            r = ui_checkin.ui_checkin(a)
        except Exception as e:
            lines.append("%s 失败：%s" % (a, str(e)[:80]))
            continue
        ok = bool(r.get("ok"))
        ok_any = ok_any or ok
        lines.append("%s %s%s" % (
            a, "✓" if ok else "✗",
            "（今天已签）" if r.get("already") else
            ("（%s）" % (r.get("error") or r.get("via") or "") if not ok else "")))
    return {"ok": ok_any, "title": "签到", "lines": lines}


def cmd_diag(args: list[str]) -> dict:
    import selfcheck
    items = selfcheck.run_checks()
    lines = []
    for it in items:
        lines.append("%s %s：%s" % ("✓" if it.get("ok") else "✗",
                                    it.get("name"), it.get("detail")))
    bad = [i for i in items if not i.get("ok")]
    return {"ok": not bad, "title": "自检（%d 项异常）" % len(bad), "lines": lines}


# ---------------------------------------------------------------- 注册表
COMMANDS = [
    {"name": "help", "aliases": ["帮助", "?"], "args": "",
     "desc": "列出所有命令", "fn": cmd_help},
    {"name": "status", "aliases": ["状态"], "args": "",
     "desc": "桥 / 语音入口 / 自启 / 签到预设", "fn": cmd_status},
    {"name": "agents", "aliases": ["执行体"], "args": "",
     "desc": "执行体清单与可切档位", "fn": cmd_agents},
    {"name": "tiers", "aliases": ["档位"], "args": "<agent> [model]",
     "desc": "读某执行体当前的产品档位", "fn": cmd_tiers},
    {"name": "checkin", "aliases": ["签到"], "args": "[agent]",
     "desc": "手动签到（默认三家全签）", "fn": cmd_checkin},
    {"name": "diag", "aliases": ["诊断"], "args": "",
     "desc": "本机自检摘要", "fn": cmd_diag},
]

_INDEX: dict = {}
for _c in COMMANDS:
    _INDEX[_c["name"]] = _c
    for _a in _c.get("aliases") or []:
        _INDEX[_a.lower()] = _c


def list_commands() -> list[dict]:
    """给前端补全面板用: 只暴露名字/别名/参数/说明, 不暴露函数。"""
    return [{"name": c["name"], "aliases": c.get("aliases") or [],
             "args": c.get("args") or "", "desc": c["desc"]}
            for c in COMMANDS]


def parse(line: str) -> tuple[str | None, list[str]]:
    """`/签到 workbuddy` → ("签到", ["workbuddy"])；不是命令返回 (None, [])。"""
    s = (line or "").strip()
    if not s.startswith("/"):
        return None, []
    body = s[1:].strip()
    if not body:
        return None, []
    parts = body.split()
    return parts[0], parts[1:]


def run(line_or_name: str, args: list[str] | None = None) -> dict:
    """执行一条本地命令。返回 {ok, title, lines, command}。"""
    if args is None:
        name, argv = parse(line_or_name)
    else:
        name, argv = (line_or_name or "").lstrip("/"), list(args)
    if not name:
        return {"ok": False, "title": "空命令", "lines": ["输入 /help 看可用命令"]}
    c = _INDEX.get(name.lower())
    if not c:
        return {"ok": False, "title": "未知命令：/%s" % name,
                "lines": ["输入 /help 看可用命令"]}
    t0 = time.time()
    try:
        r = c["fn"](argv)
    except Exception as e:
        r = {"ok": False, "title": "/%s 执行出错" % c["name"],
             "lines": [str(e)[:200]]}
    r["command"] = c["name"]
    r["elapsed_ms"] = int((time.time() - t0) * 1000)
    return r


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if len(sys.argv) > 1:
        print(json.dumps(run(" ".join(sys.argv[1:])), ensure_ascii=False, indent=1))
    else:
        for c in list_commands():
            print("/%s %s — %s" % (c["name"], c["args"], c["desc"]))
