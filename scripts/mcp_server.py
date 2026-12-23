# -*- coding: utf-8 -*-
"""mcp_server.py —— BotCabin MCP 服务器(stdio, 协议壳;零第三方依赖)。

把桥的控制面暴露为 MCP tools,任何 MCP 客户端(IDE/硬件/其他 AI)即可调动
全部执行体。启动:  python scripts/mcp_server.py   (stdin/stdout JSON-RPC 2.0)

Tools:
  agent_deliver(task_id, text, agent?, model?, timeout_s?)   发任务并等结果
  agent_follow_up(task_id, text)                             同会话续发
  agent_status(task_id)                                      任务状态(含错误分类)
  agent_stop / agent_pause / agent_resume (task_id)          控制面
  agent_list()                                               执行体清单
  agent_health()                                             健康账本(错误分类)
  agent_verify(name)                                         单执行体验收

安全: 只经 stdio 与本父进程通信;不监听任何端口。
"""
from __future__ import annotations

import json
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

TOOLS = [
    {"name": "agent_deliver",
     "description": "派发任务到指定执行体并等待完成,返回结果文本。task_id 可省略(由桥生成 mcp- 前缀 id); 若指定且已存在会被拒绝。入口策略=mcp(系统级/资金级危险操作拒绝)",
     "inputSchema": {"type": "object", "properties": {
         "task_id": {"type": "string"}, "text": {"type": "string"},
         "agent": {"type": "string"}, "model": {"type": "string"},
         "effort": {"type": "string",
                    "enum": ["low", "medium", "high", "ultra", "max"]},
         "attachments": {"type": "array", "items": {"type": "string"}},
         "skill": {"type": "string"},
         "mode": {"type": "string"},
         "timeout_s": {"type": "number"}},
     "required": ["text"]}},
    {"name": "agent_capabilities",
     "description": "返回五执行体标准化能力快照(模型/推理档/附件/技能/MCP/模式/阻塞)",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "agent_follow_up",
     "description": "向既有任务会话续发跟进(受理即回)",
     "inputSchema": {"type": "object", "properties": {
         "task_id": {"type": "string"}, "text": {"type": "string"}},
         "required": ["task_id", "text"]}},
    {"name": "agent_status",
     "description": "查任务状态与结果(含错误分类/分叉待选)",
     "inputSchema": {"type": "object", "properties": {
         "task_id": {"type": "string"}}, "required": ["task_id"]}},
    {"name": "agent_stop",
     "description": "停止任务(点执行体停止按钮+状态置取消)",
     "inputSchema": {"type": "object", "properties": {
         "task_id": {"type": "string"}}, "required": ["task_id"]}},
    {"name": "agent_pause",
     "description": "暂停任务(队列冻结)",
     "inputSchema": {"type": "object", "properties": {
         "task_id": {"type": "string"}}, "required": ["task_id"]}},
    {"name": "agent_resume",
     "description": "继续任务",
     "inputSchema": {"type": "object", "properties": {
         "task_id": {"type": "string"}}, "required": ["task_id"]}},
    {"name": "agent_list",
     "description": "列出全部执行体与启用状态",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "agent_health",
     "description": "执行体健康账本(错误分类/责任边界/最后失败原因)",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "agent_verify",
     "description": "对单个执行体跑五阶段验收,返回 PASS/FAIL+调参指引",
     "inputSchema": {"type": "object", "properties": {
         "name": {"type": "string"}}, "required": ["name"]}},
]


def _tool_call(name: str, args: dict) -> str:
    import agent_router as ar

    if name == "agent_deliver":
        # 入口级安全闸(2026-12-05): MCP 入口此前直连 deliver 绕过安全闸;
        # task_id 此前必填且可覆盖既有任务记录 → 改为可省略+冲突拒绝。
        import uuid
        text = str(args.get("text") or "")
        try:
            import task_executor as _te
            _v, _n = _te.entry_gate(text, "mcp")
        except Exception:
            _v, _n = "pass", ""
        if _v == "deny":
            return json.dumps({"ok": False,
                               "speak": "任务被安全闸拒绝:" + _n},
                              ensure_ascii=False)
        tid = str(args.get("task_id") or "").strip()
        if not tid:
            tid = "mcp-" + uuid.uuid4().hex[:12]
        else:
            import task_state as _ts
            if _ts.get_task(tid):
                return json.dumps(
                    {"ok": False,
                     "speak": "task_id 已存在: %s(请换新 id 或省略由桥生成)"
                              % tid}, ensure_ascii=False)
        r = ar.deliver(tid, text,
                       agent=args.get("agent") or None,
                       model_override=args.get("model") or None,
                       effort=args.get("effort") or None,
                       attachments=args.get("attachments") or None,
                       skill=args.get("skill") or None,
                       mode=args.get("mode") or None,
                       source="mcp")
        r["task_id"] = tid
        return json.dumps(r, ensure_ascii=False)
    if name == "agent_capabilities":
        import agent_adapter
        return json.dumps({"ok": True,
                           "agents": agent_adapter.all_capabilities()},
                          ensure_ascii=False)
    if name == "agent_follow_up":
        import task_state
        tid = str(args["task_id"])
        t = task_state.get_task(tid) or {}
        if t.get("lifecycle") == task_state.LIFECYCLE_CLOSED:
            return json.dumps({"ok": False, "code": "TASK_CLOSED",
                               "speak": "任务已归档，不能继续跟进"}, ensure_ascii=False)
        if t.get("status") == "paused":
            return json.dumps({"ok": False, "code": "TASK_PAUSED",
                               "speak": "任务已暂停，请先恢复后再跟进"}, ensure_ascii=False)
        return json.dumps(ar.follow_up(tid, str(args["text"])), ensure_ascii=False)
    if name == "agent_status":
        import task_state
        t = task_state.get_task(str(args["task_id"])) or {}
        return json.dumps({k: t.get(k) for k in
                           ("task_id", "agent", "active_agent", "status",
                            "lifecycle", "turns", "last_reply",
                            "error", "fork_pending", "budget_blocked")},
                          ensure_ascii=False)
    if name == "agent_stop":
        return json.dumps(ar.stop_task(str(args["task_id"])),
                          ensure_ascii=False)
    if name == "agent_pause":
        return json.dumps(ar.pause_task(str(args["task_id"])),
                          ensure_ascii=False)
    if name == "agent_resume":
        return json.dumps(ar.resume_task(str(args["task_id"])),
                          ensure_ascii=False)
    if name == "agent_list":
        return json.dumps(ar.agents_overview(), ensure_ascii=False)
    if name == "agent_health":
        import agent_errors
        return json.dumps(agent_errors.summary(), ensure_ascii=False)
    if name == "agent_verify":
        from verify_agent import verify
        return json.dumps(verify(str(args["name"]), verbose=False),
                          ensure_ascii=False)
    return "unknown tool: " + name


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    lock = threading.Lock()

    def send(obj) -> None:
        with lock:
            sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
            sys.stdout.flush()

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except Exception:
            continue
        method = req.get("method") or ""
        rid = req.get("id")
        if method == "initialize":
            send({"jsonrpc": "2.0", "id": rid, "result": {
                "protocolVersion": req.get("params", {}).get(
                    "protocolVersion", "2024-11-05"),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "botcabin", "version": "1.0"}}})
        elif method == "tools/list":
            send({"jsonrpc": "2.0", "id": rid, "result": {"tools": TOOLS}})
        elif method == "tools/call":
            p = req.get("params") or {}
            try:
                text = _tool_call(p.get("name") or "",
                                  p.get("arguments") or {})
                send({"jsonrpc": "2.0", "id": rid, "result": {
                    "content": [{"type": "text", "text": text}]}})
            except Exception as e:
                send({"jsonrpc": "2.0", "id": rid, "result": {
                    "content": [{"type": "text",
                                 "text": "error: %s" % str(e)[:200]}],
                    "isError": True}})
        elif method == "ping":
            send({"jsonrpc": "2.0", "id": rid, "result": {}})
        elif rid is not None and method.startswith("notifications/"):
            continue  # 通知无需应答


if __name__ == "__main__":
    main()
