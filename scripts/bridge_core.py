# -*- coding: utf-8 -*-
"""xiaozhi-bridge 核心:在小智「MCP 接入点」(wss) 上暴露 MCP 工具。

协议方向说明(按小智生态公开实现约定):
  桥接作为 WebSocket 客户端主动连接 wss 接入点;在 MCP 语义里我们是「工具提供方」:
  握手后响应云端的 tools/list / tools/call,把语音侧的任务落进本地队列,
  并把 WorkBuddy 写回的结果读给小智播报。

工具集(还原自原版方案):
  submit_task  语音指令原文入队,立即回执
  get_results  读取最近完成的结果,原样返回给 TTS
  query_task   查询任务状态
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path

import websockets

sys.path.insert(0, str(Path(__file__).resolve().parent))
import task_queue  # noqa: E402
import remote_gateway  # noqa: E402  # 远程网关纯逻辑(鉴权/限流/审计, listen 模式用)

# 与队列/配置同源:技能包无论被复制到哪,运行时都归拢到固定安装目录
ROOT = task_queue.ROOT
CONFIG_FILE = ROOT / "config.json"
STATUS_FILE = ROOT / "data" / "status.json"
LOG_FILE = ROOT / "data" / "bridge.log"

PROTOCOL_VERSION = "2024-11-05"
CLIENT_INFO = {"name": "xiaozhi-bridge", "version": "0.9.2"}

TOOLS = [
    {
        "name": "submit_task",
        "description": "把用户语音里的任务原文提交给电脑上的 WorkBuddy 执行,立即返回回执。不要改写、不要压缩任务内容。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task": {"type": "string", "description": "任务原文(去掉 WorkBuddy 前缀后的完整指令)"},
            },
            "required": ["task"],
        },
    },
    {
        "name": "get_results",
        "description": "读取 WorkBuddy 最近完成任务的结文本,原样、完整地返回(供 TTS 朗读,不要总结)。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "description": "最多返回几条,默认 3"},
            },
        },
    },
    {
        "name": "query_task",
        "description": "查询任务当前状态(pending 待领取 / claimed 执行中 / done 已完成)。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "submit_task 回执里的任务编号,留空则返回队列概况"},
            },
        },
    },
]


def _out(msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    try:
        print(line, flush=True)
    except Exception:
        pass
    try:
        STATUS_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n")
    except Exception:
        pass


def load_endpoint() -> str | None:
    if not CONFIG_FILE.exists():
        return None
    try:
        cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except Exception:
        return None
    # 隧道模式优先(现行主架构,setup_pair 写入);官方接入点为兼容回退
    tunnel = (cfg.get("tunnel_url") or "").strip()
    if tunnel:
        return tunnel
    ep = (cfg.get("mcp_endpoint") or "").strip()
    if not ep:
        return None
    if ep.startswith("wss://") or ep.startswith("ws://"):
        return ep
    # 只粘了 token:按小智官方接入点格式拼装
    return f"wss://api.xiaozhi.me/mcp/?token={ep}"


def _write_status(**kv) -> None:
    try:
        STATUS_FILE.parent.mkdir(parents=True, exist_ok=True)
        data = {}
        if STATUS_FILE.exists():
            try:
                data = json.loads(STATUS_FILE.read_text(encoding="utf-8"))
            except Exception:
                data = {}
        data.update(kv)
        data["updated_ts"] = time.time()
        STATUS_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


# ---------------- MCP 工具实现 ----------------

def handle_tool(name: str, args: dict, source: str = "xiaozhi",
                entry: str | None = None) -> str:
    """执行一个 MCP 工具调用。

    source: 任务 meta 来源(tunnel/relay 默认 xiaozhi; listen 模式传 remote:<主体>)。
    entry:  入口安全闸策略键(2026-12-14); "remote" = 远程监听入口 —— 关闭 L0
            即时执行, 全部任务走队列 + 确认闸(危险词另有 remote_gateway 前置闸)。
            None = 语音/隧道既有路径, 行为不变。
    """
    args = args or {}
    if name == "submit_task":
        text = str(args.get("task") or args.get("text") or args.get("query") or "").strip()
        if not text:
            return "任务内容是空的,请把要做的事原样告诉我。"
        # L0 即时执行:先分类、后入队——白名单任务根本不在队列里出现(无 pending 窗口,
        # 仅写入一条已完成记录供 get_results 读取)
        auto = os.environ.get("XIAOZHI_AUTO_EXECUTE", "1") != "0"
        if entry == "remote":
            # 远程入口(2026-12-14): 无人值守策略 = 全量危险词拒绝 + 确认闸。
            # 不做 L0 即时执行(危险词由 remote_gateway.check_remote_submit /
            # task_queue.gate_task 双层拒绝, 其余任务全部落「任务确认」区)。
            auto = False
        if auto:
            try:
                from telemetry import get_runtime_flag
                if get_runtime_flag("auto_execute") is False:
                    auto = False
            except Exception:
                pass
        if auto:
            try:
                import task_executor
                c = task_executor.classify(text)
                if c is not None:
                    kind, params = c
                    try:
                        result = task_executor.execute(kind, params)
                    except Exception as e:
                        result = f"执行出错了:{e}"
                    t = task_queue.add_completed_task(text, result, source="bridge_auto")
                    _out(f"submit_task 即时执行 #{t['id']}: {result[:60]}")
                    return f"已完成:{result}"
            except Exception as e:
                _out(f"即时执行异常,转交 WorkBuddy:{e}")
        # 非白名单任务:入队为 confirm 状态(安全闸,task_queue.add_task 内置)。
        # 用户在配置页点「确认执行」后,由配置页端点直接经 agent_router 投递执行;
        # 本处不阻塞隧道——回执告知用户去配置页确认。
        t = task_queue.add_task(text, source=source)
        _out(f"submit_task #{t['id']}(待确认): {text[:60]}")
        return (f"收到!这条任务需要你在电脑上的配置页(http://127.0.0.1:8877)"
                f"「任务确认」区点一下「确认执行」,WorkBuddy 就会开始处理"
                f"(任务编号 {t['id']})。")

    if name == "get_results":
        limit = args.get("limit") or 3
        try:
            limit = int(limit)
        except (TypeError, ValueError):
            limit = 3
        results = task_queue.get_recent_results(limit)
        if not results:
            return "WorkBuddy 那边暂时还没有已完成的任务结果。"
        lines = []
        for i, t in enumerate(results, 1):
            lines.append(f"第{i}条(任务 {t['id']}):{t['result']}")
        out = "\n".join(lines)
        _out(f"get_results -> {len(results)} 条")
        return out

    if name == "query_task":
        tid = str(args.get("task_id") or "").strip()
        if tid:
            t = task_queue.get_task(tid)
            if not t:
                return f"没有找到任务 {tid}。"
            status_cn = {"pending": "待领取", "claimed": "执行中", "done": "已完成"}.get(t["status"], t["status"])
            extra = f"结果:{t['result']}" if t.get("result") else ""
            return f"任务 {tid} 状态:{status_cn}。{extra}"
        s = task_queue.stats()
        return f"队列概况:待领取 {s['pending']} 条,执行中 {s['claimed']} 条,已完成 {s['done']} 条。"

    return f"未知工具 {name}"


# ---------------- MCP over WebSocket 会话 ----------------

def _reply(msg_id, result) -> str:
    return json.dumps({"jsonrpc": "2.0", "id": msg_id, "result": result}, ensure_ascii=False)


def _notify(method: str, params: dict | None = None) -> str:
    m = {"jsonrpc": "2.0", "method": method}
    if params is not None:
        m["params"] = params
    return json.dumps(m, ensure_ascii=False)


class BridgeSession:
    def __init__(self, ws, endpoint: str, proactive_init: bool = True,
                 source: str = "xiaozhi", entry: str | None = None,
                 tool_guard=None, on_tool_result=None):
        self.ws = ws
        self.endpoint = endpoint
        self.proactive_init = proactive_init  # 自建后台(xiaozhi-esp32-server)会主动连入并发起握手,此时不主动发
        self.source = source                  # 任务 meta source(listen 模式 = remote:<主体>)
        self.entry = entry                    # 入口安全闸策略键(remote → 全量危险词+确认闸)
        self.tool_guard = tool_guard          # 调度前闸(scope/限流/远程安全闸; 可抛 ToolCallDenied)
        self.on_tool_result = on_tool_result  # 出结果后回调(远程审计 submit/read)
        self._id = 0

    def _next_id(self) -> int:
        self._id += 1
        return self._id

    async def send(self, text: str) -> None:
        await self.ws.send(text)

    async def run(self) -> None:
        our_init_pending = False
        if self.proactive_init:
            # 1) 客户端主动 initialize(官方小智接入点约定)
            init_id = self._next_id()
            await self.send(json.dumps({
                "jsonrpc": "2.0", "id": init_id, "method": "initialize",
                "params": {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "clientInfo": CLIENT_INFO,
                },
            }, ensure_ascii=False))
            _out(f"已连接 {self.endpoint},initialize 已发送,等待云端…")
            our_init_pending = True
        async for raw in self.ws:
            try:
                msg = json.loads(raw)
            except (TypeError, ValueError):
                _out(f"非 JSON 帧:{str(raw)[:120]}")
                continue
            method = msg.get("method")
            msg_id = msg.get("id")

            # 逐帧诊断日志:排查「后端连上却不发任务」时看这里
            if method not in (None, "ping"):
                extra = ""
                if method == "tools/call":
                    try:
                        extra = f" name={((msg.get('params') or {}).get('name') or '')}"
                    except Exception:
                        extra = ""
                _out(f"← 收到 {method} id={msg_id}{extra}")

            # 云端反向发起的 initialize(兼容两种握手方向)
            if method == "initialize":
                await self.send(_reply(msg_id, {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "serverInfo": CLIENT_INFO,
                }))
                await self.send(_notify("notifications/initialized"))
                _out("响应了云端 initialize")
                continue

            # 我们自己 initialize 的应答
            if method is None and our_init_pending and msg_id == init_id:
                our_init_pending = False
                if "error" in msg:
                    _out(f"initialize 被拒:{msg['error']}")
                else:
                    await self.send(_notify("notifications/initialized"))
                    info = (msg.get("result") or {}).get("serverInfo") or {}
                    _out(f"握手完成 serverInfo={info}")
                continue

            if method == "notifications/initialized":
                continue

            if method == "tools/list":
                await self.send(_reply(msg_id, {"tools": TOOLS}))
                _out(f"tools/list 已上报({len(TOOLS)} 个工具)")
                continue

            if method == "tools/call":
                params = msg.get("params") or {}
                name = params.get("name") or ""
                args = params.get("arguments") if isinstance(params.get("arguments"), dict) else params.get("args") or {}
                args = args if isinstance(args, dict) else {}
                # 监听模式的调度前闸(remote_gateway.DispatchGuard): scope 不够 /
                # 限流 / 远程安全闸。限流回 JSON-RPC error(-32029, 不建任务);
                # 其余拒绝作为普通结果文本回给对端(便于 TTS 播报原因)。
                if self.tool_guard is not None:
                    try:
                        self.tool_guard(name, args)
                    except remote_gateway.ToolCallDenied as e:
                        if e.code is not None:
                            await self.send(json.dumps({
                                "jsonrpc": "2.0", "id": msg_id,
                                "error": {"code": e.code, "message": e.message},
                            }, ensure_ascii=False))
                        else:
                            await self.send(_reply(msg_id, {
                                "content": [{"type": "text", "text": e.message}]}))
                        continue
                    except Exception as e:
                        await self.send(_reply(msg_id, {
                            "content": [{"type": "text", "text": f"桥接执行出错:{e}"}]}))
                        continue
                try:
                    text = handle_tool(name, args, source=self.source, entry=self.entry)
                except Exception as e:  # 工具内部错误也要回包,否则云端挂起
                    text = f"桥接执行出错:{e}"
                    _out(f"tools/call {name} 异常:{e}")
                if self.on_tool_result is not None:
                    try:
                        self.on_tool_result(name, args, text)
                    except Exception:
                        pass
                await self.send(_reply(msg_id, {"content": [{"type": "text", "text": text}]}))
                continue

            if method == "ping":
                await self.send(_reply(msg_id, {}))
                continue

            _out(f"未处理帧:{str(msg)[:160]}")


async def run_once(endpoint: str, open_timeout: float = 10.0) -> None:
    """连一次接入点并服务到断开。"""
    async with websockets.connect(
        endpoint,
        open_timeout=open_timeout,
        ping_interval=20,
        ping_timeout=20,
        max_size=4 * 1024 * 1024,
    ) as ws:
        _write_status(connected=True, endpoint=endpoint, last_error=None)
        try:
            await BridgeSession(ws, endpoint).run()
        finally:
            _write_status(connected=False, endpoint=endpoint)


async def relay_forever(endpoint: str, backoff: float = 5.0) -> None:
    """常驻守护:断线重连(原版方案三条规矩之一)。"""
    while True:
        try:
            _out(f"连接 {endpoint} …")
            await run_once(endpoint)
            _out("连接被对端关闭,5 秒后重连")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            _out(f"连接异常:{e} —— {backoff:.0f} 秒后重连")
            _write_status(connected=False, endpoint=endpoint, last_error=str(e))
        await asyncio.sleep(backoff)


async def listen_forever(host: str, port: int, token: str = "",
                         token_file: str | None = None) -> None:
    """监听模式(自建后台联动):本机当接入点,等 xiaozhi-esp32-server 主动连入。

    后台侧只需把「MCP 接入点」地址填成 ws://<这台电脑的IP>:<port>?token=<令牌>。
    协议与后台的 mcp_endpoint 模块天然兼容:它发 initialize/tools/list/tools/call,
    我们照常应答(submit_task/get_results/query_task 全部可用)。

    安全(2026-12-05 首版令牌鉴权; 2026-12-14 远程网关化, 见 remote_gateway.py):
      · 多主体令牌鉴权(?token= 或 Authorization: Bearer,SHA-256 常量时间比对)。
        令牌来源(同名后者覆盖): config listen_tokens 哈希表 / 旧 listen_token /
        令牌文件 token_file / CLI token。config 与令牌文件每次连接重读 ——
        轮换 = 改文件(或控制台 rotate),无需重启;
      · 连接数上限(listen_max_connections,默认 4;超限 close 1013);
      · 每主体滑动窗口限流(listen_rate_per_min=10 / listen_rate_per_hour=60;
        超限 tools/call 回 JSON-RPC error -32029,不创建任务);
      · 任务 meta source=remote:<主体>;远程入口安全闸 = 全量危险词拒绝 + 确认闸;
      · 审计 data/remote_audit.jsonl;状态/心跳 data/remote_status.json(跨进程)。
    """
    import websockets
    from urllib.parse import parse_qs, urlparse

    limits = remote_gateway.limits_from_config()
    limiter = remote_gateway.SlidingWindowLimiter(per_min=limits["per_min"],
                                                  per_hour=limits["per_hour"])
    conns = remote_gateway.ConnectionCounter(limits["max_connections"])
    started_ts = time.time()

    def _supplied(ws) -> str:
        try:
            q = parse_qs(urlparse(getattr(ws, "path", "") or "").query)
            v = (q.get("token") or [""])[0]
            if v:
                return v
        except Exception:
            pass
        try:
            hdrs = getattr(ws, "request_headers", {}) or {}
            auth = str(hdrs.get("Authorization") or "")
            if auth.lower().startswith("bearer "):
                return auth[7:].strip()
        except Exception:
            pass
        return ""

    def _principals() -> list:
        # 每次连接重读 config + 令牌文件:轮换 = 改文件/改配置,无需重启
        return remote_gateway.load_principals(
            remote_gateway.read_config(), cli_token=token or "", token_file=token_file)

    def _publish() -> None:
        try:
            principals = _principals()
        except Exception:
            principals = []
        remote_gateway.publish_live(
            listening=True, host=host, port=port,
            active_connections=conns.active, started_ts=started_ts, limits=limits,
            principals=[p.public() for p in principals],
        )

    async def handler(ws):
        peer = getattr(ws, "remote_address", None)
        try:
            principals = _principals()
        except ValueError as e:
            remote_gateway.audit("auth_fail", remote=peer,
                                 message="令牌源不可用:" + str(e)[:120])
            _out(f"监听模式拒绝连接(令牌源不可用:{e})")
            await ws.close(1008, "token source unavailable")
            return
        if not principals:
            # 没有任何令牌来源:只允许环回(旧行为,本机进程免鉴权);非环回拒绝
            if not remote_gateway.is_loopback_host(host):
                remote_gateway.audit("auth_fail", remote=peer, message="无可用令牌")
                await ws.close(1008, "unauthorized")
                return
            principal = remote_gateway.LOCAL_PRINCIPAL
        else:
            principal = remote_gateway.authenticate(_supplied(ws), principals)
            if principal is None:
                remote_gateway.audit("auth_fail", remote=peer, message="令牌缺失或不匹配")
                _out("监听模式拒绝未授权连接(令牌不匹配)")
                await ws.close(1008, "unauthorized")
                return
        if not conns.acquire(id(ws)):
            remote_gateway.audit("conn_limit", principal=principal.name, remote=peer,
                                 message="连接数已达上限 %d" % limits["max_connections"])
            _out(f"监听模式拒绝连接(超过连接上限 {limits['max_connections']})")
            await ws.close(1013, "connection limit reached")
            return
        remote_gateway.audit("connect", principal=principal.name, remote=peer)
        _publish()
        _write_status(connected=True, endpoint=f"listen:{host}:{port}", last_error=None)
        guard = remote_gateway.DispatchGuard(principal, limiter=limiter, remote=peer)
        try:
            session = BridgeSession(
                ws, f"listen:{host}:{port}", proactive_init=False,
                source=f"remote:{principal.name}", entry="remote",
                tool_guard=guard.check, on_tool_result=guard.note_result)
            await session.run()
        finally:
            conns.release(id(ws))
            remote_gateway.audit("disconnect", principal=principal.name, remote=peer)
            _publish()
            _write_status(connected=False, endpoint=f"listen:{host}:{port}")

    async def _heartbeat() -> None:
        while True:
            await asyncio.sleep(30)
            _publish()

    hb_task = asyncio.create_task(_heartbeat())
    try:
        async with websockets.serve(handler, host, port, max_size=4 * 1024 * 1024):
            _publish()
            hint = "?token=<令牌>" if token else ("(令牌文件)" if token_file else "(无令牌,仅限环回)")
            _out(f"接入点监听 ws://{host}:{port}{hint} — 鉴权/限流/审计已启用(Ctrl+C 退出)")
            await asyncio.Future()
    finally:
        hb_task.cancel()
        remote_gateway.publish_live(listening=False, active_connections=0)


async def tunnel_forever(url: str, backoff: float = 5.0) -> None:
    """隧道模式(免配置接入点):桥主动外连商店,商店把后台的连接透传过来。

    对 MCP 语义零影响:对端(经商店透传)发 initialize/tools/list/tools/call,
    BridgeSession 照常应答。断线自动重连。

    公网双地址回退:主(store.url 域名)连接 3 秒不通即切备
    (<backup-store-host>,同路径同 token);备用成功后下次重连仍先试主
    (封锁解除自动回)。
    """
    from netaddr import wss_candidates
    from netutil import USER_AGENT

    candidates = wss_candidates(url)
    while True:
        for url_try in candidates:
            try:
                async with websockets.connect(
                    url_try, open_timeout=3, ping_interval=20, ping_timeout=20,
                    max_size=4 * 1024 * 1024,
                    extra_headers={"User-Agent": USER_AGENT},
                ) as ws:
                    _out(f"已连上隧道 {url_try},等待后台接入…")
                    _write_status(connected=True, endpoint=url_try, last_error=None)
                    try:
                        await BridgeSession(ws, url_try, proactive_init=False).run()
                    finally:
                        _write_status(connected=False, endpoint=url_try)
                _out("隧道连接被关闭,5 秒后重连")
                break  # 正常断开后跳出候选循环,从主地址重新开始
            except asyncio.CancelledError:
                raise
            except Exception as e:
                _out(f"隧道异常({url_try}):{e} —— 切下一地址,{backoff:.0f} 秒后重试")
                _write_status(connected=False, endpoint=url_try, last_error=str(e))
                continue
        await asyncio.sleep(backoff)


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    endpoint = load_endpoint()
    if not endpoint:
        print("config.json 里没有 mcp_endpoint。请先运行 scripts/configure_token.py 填入接入点。")
        sys.exit(1)
    try:
        asyncio.run(relay_forever(endpoint))
    except KeyboardInterrupt:
        print("已退出")
