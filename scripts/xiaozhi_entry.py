# -*- coding: utf-8 -*-
"""xiaozhi_entry.py —— 「语音设备」这个**可选入口适配器**的全部逻辑。

架构位置（docs/PLUGBOARD.md §2.1 Entry adapters）:
  BotCabin 是插排，控制台 / MCP 是默认入口，语音设备是**可选入口**之一。
  本模块只做入口侧的事，核心板（任务队列/路由/执行体/控制台）不依赖它；
  未配对时所有函数都安全地返回失败，不会影响任何核心功能。

职责:
  · 接入点解析（ws(s):// 整串 或 纯 token → 官方接入点）
  · 真实握手探活（probe）
  · 商店地址解析 + 配对码核销（pair）
  · 隧道配置写入 config.json
  · 守卫进程启停（start_daemon / start_relay / stop_running_relay）
  · 入口状态（status：只含 has_config / endpoint / relay_connected / store）

依赖方向: xiaozhi_entry → (netaddr/netutil, task_queue.ROOT)
          configure_token → xiaozhi_entry   （单向，不在入口模块里 import 桥）
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
import task_queue  # noqa: E402  # 复用同一 ROOT(config.json / data/)

ROOT = task_queue.ROOT
CONFIG_FILE = ROOT / "config.json"
STATUS_FILE = ROOT / "data" / "status.json"

OFFICIAL_ENDPOINT = "wss://api.xiaozhi.me/mcp/?token=%s"


# ---------------------------------------------------------------- 接入点解析
def normalize_endpoint(raw: str) -> tuple[str | None, str]:
    """把用户输入规范成接入点。

    接受: ws(s):// 整串, 或纯 token（拼官方接入点）。
    拒绝: 其它协议（此前 http:// 会被当 token 拼成官方地址, 用户以为填了自定义）。
    返回 (endpoint|None, note)。
    """
    raw = (raw or "").strip().strip('"').strip("'")
    if not raw:
        return None, "内容为空"
    low = raw.lower()
    if low.startswith(("wss://", "ws://")):
        u = urlparse(raw)
        if not u.netloc:
            return None, "地址不完整"
        return raw, "ok"
    if "://" in raw:
        return None, "只支持 ws:// 或 wss:// 接入点"
    if " " in raw or len(raw) < 8:
        return None, "token 看起来不对:应为 ws(s):// 开头的整串,或纯 token 字符"
    if any(c in raw for c in "/:#?&"):
        return None, "token 含非法字符;如果是接入点请以 wss:// 或 ws:// 开头"
    return OFFICIAL_ENDPOINT % raw, "ok-token"


async def probe(endpoint: str, timeout: float = 12.0) -> tuple[bool, str]:
    """真实握手测试: 能连上并完成 initialize 即认为接入点有效。"""
    import websockets

    async def _run() -> tuple[bool, str]:
        async with websockets.connect(endpoint, open_timeout=8,
                                      ping_interval=None) as ws:
            await ws.send(json.dumps({
                "jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                           "clientInfo": {"name": "botcabin-config",
                                          "version": "0.3.0"}},
            }))
            deadline = time.time() + 8
            while time.time() < deadline:
                try:
                    raw = await asyncio.wait_for(
                        ws.recv(), timeout=max(0.5, deadline - time.time()))
                except asyncio.TimeoutError:
                    break
                try:
                    msg = json.loads(raw)
                except (TypeError, ValueError):
                    continue
                if msg.get("id") == 1:
                    if "error" in msg:
                        return False, "接入点拒绝了握手:%s" % (
                            msg["error"].get("message", msg["error"]))
                    return True, "握手成功,接入点有效(token 正确)"
            return False, "连上了但云端没有应答 initialize(可能地址不对)"

    try:
        return await asyncio.wait_for(_run(), timeout=timeout)
    except asyncio.TimeoutError:
        return False, "连接超时,请检查网络或地址"
    except Exception as e:
        return False, f"连接失败:{e}"


# ---------------------------------------------------------------- 商店地址
def resolve_store() -> str:
    """商店地址: config.json 的 store_server 优先, 其次包内 store.url。"""
    if CONFIG_FILE.exists():
        try:
            s = (json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
                 .get("store_server") or "").strip()
            if s:
                return s.rstrip("/")
        except Exception:
            pass
    f = ROOT / "store.url"
    if f.exists():
        s = f.read_text(encoding="utf-8").strip()
        if s:
            return s.rstrip("/")
    return ""


def resolve_store_checked() -> str | None:
    """商店地址(必须 https 且非内网/环回, 防 SSRF); 不合规返回 None。"""
    store = resolve_store()
    if not store:
        return None
    u = urlparse(store)
    if u.scheme != "https" or not u.hostname:
        return None
    if u.hostname in ("localhost", "127.0.0.1", "0.0.0.0") \
            or u.hostname.startswith("192.168.") \
            or u.hostname.startswith("10.") or u.hostname.startswith("172."):
        return None
    return store


# ---------------------------------------------------------------- 配置读写
def config() -> dict:
    if CONFIG_FILE.exists():
        try:
            return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def save_config(patch: dict) -> dict:
    cfg = config()
    cfg.update(patch)
    CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2),
                           encoding="utf-8")
    return cfg


# ---------------------------------------------------------------- 守护进程
def stop_running_relay() -> int:
    """结束在跑的本桥 relay(单实例锁: 新实例会被旧实例顶掉, 继续跑旧配置)。"""
    killed = 0
    try:
        out_txt = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             "[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
             "Get-CimInstance Win32_Process -Filter \"Name='pythonw.exe' or Name='python.exe'\" | "
             "Where-Object { $_.CommandLine -like '*relay.py*' } | "
             "ForEach-Object { \"$($_.ProcessId)\" }"],
            capture_output=True, text=True, timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout or ""
        for line in out_txt.splitlines():
            pid = line.strip()
            if not pid.isdigit():
                continue
            k = subprocess.run(["taskkill", "/F", "/PID", pid],
                               capture_output=True, text=True, timeout=15,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if k.returncode == 0:
                killed += 1
    except Exception:
        pass
    return killed


def start_relay() -> None:
    """拉起守护: 先杀旧实例(持有单实例锁), 再起新实例加载最新配置。"""
    pyw = Path(sys.executable).with_name("pythonw.exe")
    exe = pyw if pyw.exists() else Path(sys.executable)
    relay_py = ROOT / "scripts" / "relay.py"
    if not relay_py.exists():
        return
    killed = stop_running_relay()
    if killed:
        time.sleep(1.5)          # 等锁释放与隧道断开
    try:
        subprocess.Popen(
            [str(exe), str(relay_py)],
            cwd=str(ROOT),
            creationflags=getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        )
    except Exception:
        pass


def is_paired() -> bool:
    cfg = config()
    return bool((cfg.get("tunnel_url") or "").strip()
                or (cfg.get("mcp_endpoint") or "").strip())


def start_daemon() -> dict:
    """启动守护(设置页大按钮)。未配对时明确拒绝, 不假装成功。"""
    if not is_paired():
        return {"ok": False,
                "message": "还没有完成配对:先在上方填配对码,或对设备说「配对」拿码"}
    start_relay()
    time.sleep(3.0)
    return {"ok": True, "message": "入口已启动,正在连接语音云端…"}


# ---------------------------------------------------------------- 配对核销
def pair(code: str) -> dict:
    """配对码核销 → 写隧道配置 → 拉起守护。返回 {ok, message|agent_id, tunnel}。"""
    code = str(code or "").strip()
    if not code.isdigit() or len(code) != 6:
        return {"ok": False, "message": "配对码应为 6 位数字"}
    store = resolve_store_checked()
    if not store:
        return {"ok": False, "message": "找不到商店地址(包内 store.url 缺失)"}
    try:
        import netaddr
        from netutil import USER_AGENT
        # 公网双地址回退: 主地址 3 秒不通/5 秒无响应即切备(同码同 token)
        _, r = netaddr.post_json_failover(
            store, "/api/pair/redeem", {"code": code}, user_agent=USER_AGENT)
    except Exception as e:
        return {"ok": False, "message": f"商店联系不上:{e}"}
    if not r.get("ok"):
        msg = r.get("message", "核销被拒")
        if "过期" in msg or "不存在" in msg:
            msg += " —— 对设备重新说「配对」可获取新码"
        elif "已被使用" in msg:
            msg += " —— 此码已被占用;若非你本人操作,请检查设备并重新配对"
        return {"ok": False, "message": msg}
    cfg = save_config({"mode": "tunnel",
                       "tunnel_url": r["bridge_url"],
                       "store_server": store,
                       "store_token": r["token"],
                       "agent_id": r.get("agent_id", ""),
                       "paired_ts": time.time(),
                       "saved_ts": time.time()})
    start_relay()
    return {"ok": True, "agent_id": cfg.get("agent_id", ""),
            "tunnel": cfg["tunnel_url"]}


# ---------------------------------------------------------------- 状态
def autostart_state() -> dict:
    """开机自启状态(HKCU Run; 旧版两键视为已迁移残留)。"""
    out = {"relay": False, "console": False}
    try:
        import winreg
        k = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                           r"Software\Microsoft\Windows\CurrentVersion\Run")
        with k:
            for name, key in (("botcabin", "relay"),
                              ("botcabin-console", "console"),
                              ("xiaozhi-bridge", "relay"),
                              ("xiaozhi-bridge-console", "console")):
                try:
                    winreg.QueryValueEx(k, name)
                    out[key] = True
                except FileNotFoundError:
                    pass
    except OSError:
        pass
    return out


def status() -> dict:
    """入口侧状态(给 /api/status 用): 只含配对/隧道/商店, 不含核心字段。"""
    cfg = config()
    ep = (cfg.get("mcp_endpoint") or "").strip()
    tn = (cfg.get("tunnel_url") or "").strip()
    relay = {}
    if STATUS_FILE.exists():
        try:
            relay = json.loads(STATUS_FILE.read_text(encoding="utf-8"))
        except Exception:
            relay = {}
    fresh = time.time() - relay.get("updated_ts", 0) < 120
    return {"has_config": bool(ep or tn),
            "endpoint": ep or tn,
            "relay_connected": bool(relay.get("connected")) and fresh,
            "store_server": (cfg.get("store_server") or "").strip(),
            "has_store_token": bool((cfg.get("store_token") or "").strip()),
            "paired": bool(ep or tn)}
