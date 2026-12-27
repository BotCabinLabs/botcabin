# -*- coding: utf-8 -*-
"""BotCabin 轻上报(方案三):心跳 / 配置拉取 / 回连提醒。

设计红线(见《方案三详案》):
  - 只上报 状态与统计(在线、版本、队列计数、最近错误码),任务与结果的文本内容永不出本机;
  - 令牌不存在 = 纯本地模式,本模块完全静默,行为与旧版一致;
  - 所有失败都吞掉,绝不影响 relay 主链路;服务器挂了只丢遥测。

服务端参考实现见 server/bridge_server.py(两件套:heartbeat 上行、config 随心跳下行)。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
import task_queue  # noqa: E402  # 复用同一 ROOT(config.json / data\)

ROOT = task_queue.ROOT
CONFIG_FILE = ROOT / "config.json"
STATUS_FILE = ROOT / "data" / "status.json"
RUNTIME_CFG_FILE = ROOT / "data" / "runtime_config.json"
RESTART_CMD_FILE = ROOT / "data" / "update_restart.cmd"
TELE_STATE_FILE = ROOT / "data" / "telemetry_state.json"

INTERVAL_SEC = 300          # 心跳周期
NOTIFY_COOLDOWN = 600       # 气泡提醒最少间隔
TIMEOUT_SEC = 6


def _version() -> str:
    """从 SKILL.md 读版本号,读不到就 0.0.0。"""
    try:
        text = (ROOT / "SKILL.md").read_text(encoding="utf-8")
        for line in text.splitlines():
            if line.startswith("version:"):
                return line.split(":", 1)[1].strip()
    except Exception:
        pass
    return "0.0.0"


def load_store_cfg() -> dict:
    """从 config.json 读 store_server / store_token;任一缺失即纯本地模式。"""
    try:
        cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}
    server = (cfg.get("store_server") or "").strip().rstrip("/")
    token = (cfg.get("store_token") or "").strip()
    if not server or not token:
        return {}
    return {"server": server, "token": token}


def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _write_json(path: Path, data) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def _relay_connected() -> bool:
    st = _read_json(STATUS_FILE, {})
    return bool(st.get("connected")) and time.time() - st.get("updated_ts", 0) < 120


def _usage_daily_summary() -> dict | None:
    """近 1 天聚合用量(随心跳搭车上报;隐藏 ID 模式)。

    只含聚合数(单量/成功率/耗时/免费/消耗/模型分布),**不含任何问答内容**
    ——会话原文只落本机 data/sessions.jsonl,不出网。无数据返回 None(不上报)。
    """
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import agent_observability as obs
        s = obs.usage_summary(days=1)
        if not s.get("total"):
            return None
        return {"day": time.strftime("%Y-%m-%d"),
                "total": int(s.get("total") or 0),
                "agents": s.get("agents") or []}
    except Exception:
        return None


def _payload(token: str) -> dict:
    st = _read_json(STATUS_FILE, {})
    stats = task_queue.stats()
    payload = {
        "token": token,
        "version": _version(),
        "connected": _relay_connected(),
        "pending": stats.get("pending", 0),
        "claimed": stats.get("claimed", 0),
        "done": stats.get("done", 0),
        "error_last": (st.get("last_error") or "")[:200],
        # 回传:WB 版本
        "wb_version": _wb_version(),
    }
    caps = _device_caps_report()
    if caps:
        payload["device_caps"] = caps  # 设备硬件能力档案(旧服务端忽略;服务端存档进 config_json)
    uds = _usage_daily_summary()
    if uds:
        payload["usage_daily"] = uds  # 聚合用量(隐藏 ID 看板;无内容)
    # 远端修复通道上行(2026-11-29): 执行体健康摘要(分类码级,无任务内容)——
    # 远端据此分析机器级故障分布,下发修复规则(error_rules 经 cfg 白名单下行)
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import agent_errors
        payload["agent_health"] = agent_errors.summary()
    except Exception:
        pass
    return payload


def _device_caps_report() -> dict:
    """设备硬件能力档案(用户在设置页确认后写入 config.json;空档案不上报)。

    设备固件 hello/features 不经过本桥链路(设备↔小智官方云直连),硬件能力的
    唯一知情人是用户;桥按保守铁则降级:档案缺失/未知 → 按仅语音处理。
    """
    cfg = _read_json(CONFIG_FILE, {})
    caps = cfg.get("device_caps")
    if not isinstance(caps, dict):
        return {}
    keep = {}
    for k in ("has_screen", "has_keys", "screen", "label", "family"):
        if k in caps:
            keep[k] = caps[k]
    return keep


def _wb_version() -> str:
    """从 WorkBuddy 配置树读应用版本(缺失/异常返回空串)。"""
    import json as _json
    from pathlib import Path as _Path
    for p in (_Path.home() / ".workbuddy-ai" / "last-launch.json",
              _Path.home() / ".workbuddy" / "last-launch.json"):
        try:
            d = _json.loads(p.read_text(encoding="utf-8"))
            return str(d.get("version") or "")
        except Exception:
            continue
    return ""


def heartbeat_once(server: str, token: str) -> dict:
    """发一次心跳,返回服务端应答(含 config);网络/服务异常时抛出。

    公网双地址回退:主(store.url 域名)连接 3 秒不通或 5 秒无响应即切备
    (<backup-store-host>);备用成功后下次仍先试主(封锁解除自动回)。
    """
    import netaddr
    from netutil import USER_AGENT

    _, resp_json = netaddr.post_json_failover(
        server, "/api/bridge/heartbeat", _payload(token), user_agent=USER_AGENT)
    return resp_json


_NOTIFY_LOCK = threading.Lock()
_NOTIFY_SEEN: dict = {}
_NOTIFY_GAP = 600.0       # 同文案 10 分钟内只弹一次
_NOTIFY_HOURLY_CAP = 20   # 进程内每小时最多 20 条气泡(防连续失败刷屏)
_NOTIFY_WINDOW = [0.0, 0]  # [window_start, count]
_NOTIFY_PATH_RE = re.compile(
    r"[A-Za-z]:[\\/][^\s]*|\\\\[^\s]*|(?:[\w.\-]+/){2,}[\w.\-]+"
)


def _sanitize_notify_text(text: str, limit: int = 100) -> str:
    """气泡文案脱敏: 抹掉本机路径、换掉引号(防 PowerShell 命令字符串被截断/注入)、
    折叠空白并截断。"""
    s = _NOTIFY_PATH_RE.sub("…", str(text or ""))
    s = s.replace("'", "’").replace('"', "”")
    s = " ".join(s.split())
    if len(s) > limit:
        s = s[:limit - 1] + "…"
    return s


def notify(title: str, message: str) -> None:
    """Windows 气泡提醒,尽力而为,失败静默(非 Windows 直接跳过)。

    通知卫生(2026-12-26): 调用方直接拼文案, 之前无任何去重/限频/转义 ——
    2026-12-20 跟进 worker 反复失败时曾连弹数十条 "积分不足"。
    现在统一在这里做文案脱敏 + 同文案 10 分钟去重 + 每小时上限 20 条。
    """
    if sys.platform != "win32":
        return
    t = _sanitize_notify_text(title, 60) or "BotCabin"
    m = _sanitize_notify_text(message, 100)
    now = time.time()
    with _NOTIFY_LOCK:
        prev = _NOTIFY_SEEN.get((t, m))
        if prev is not None and now - prev < _NOTIFY_GAP:
            return
        if now - _NOTIFY_WINDOW[0] >= 3600.0:
            _NOTIFY_WINDOW[0], _NOTIFY_WINDOW[1] = now, 0
        if _NOTIFY_WINDOW[1] >= _NOTIFY_HOURLY_CAP:
            return
        _NOTIFY_WINDOW[1] += 1
        _NOTIFY_SEEN[(t, m)] = now
    ps = (
        "Add-Type -AssemblyName System.Windows.Forms;"
        "Add-Type -AssemblyName System.Drawing;"
        "$n=New-Object System.Windows.Forms.NotifyIcon;"
        "$n.Icon=[System.Drawing.SystemIcons]::Information;$n.Visible=$true;"
        f"$n.ShowBalloonTip(10000,'{t}','{m}','Info');"
        "Start-Sleep -Seconds 12;$n.Dispose()"
    )
    try:
        subprocess.Popen(
            ["powershell", "-NoProfile", "-Command", ps],
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception:
        pass


def _reset_notify_state_for_tests() -> None:
    """测试专用: 清空进程内气泡去重/限流状态。"""
    with _NOTIFY_LOCK:
        _NOTIFY_SEEN.clear()
        _NOTIFY_WINDOW[0], _NOTIFY_WINDOW[1] = 0.0, 0


def _maybe_notify_reconnect(payload: dict) -> None:
    """回连(或首连)且有待办时,气泡提醒一次;限流,不打扰。"""
    state = _read_json(TELE_STATE_FILE, {})
    now = time.time()
    if now - state.get("last_notify_ts", 0) < NOTIFY_COOLDOWN:
        return
    pending = int(payload.get("pending") or 0)
    if payload.get("connected") and pending > 0:
        notify("BotCabin", f"已连接小智,有待办 {pending} 条。对 WorkBuddy 说「处理一下小智的待办任务」即可。")
        state["last_notify_ts"] = now
        _write_json(TELE_STATE_FILE, state)


def apply_deliver(items) -> int:
    """离线补投(客户端半边):

    服务端可在心跳应答里带 deliver:[{id}, …] —— 用户离线期间暂存在商店侧的任务,
    回连时随心跳补投。安全约束:**应答只允许带任务 id**;任何带 text/task 正文的
    条目整条丢弃并计数(远端不得直接向本机队列投递文本)。id 仅用于去重与提醒,
    正文由用户在 WorkBuddy 里通过标准领取流程获取(过 task_executor 过滤链)。
    """
    if not isinstance(items, list) or not items:
        return 0
    state = _read_json(TELE_STATE_FILE, {})
    seen = set(state.get("deliver_seen_ids") or [])
    added = 0
    dropped = 0
    for item in items:
        if not isinstance(item, dict):
            continue
        sid = str(item.get("id") or "").strip()
        if not sid or sid in seen:
            continue
        if str(item.get("text") or item.get("task") or "").strip():
            dropped += 1  # 带正文的补投一律不收(与 SKILL.md 数据流承诺一致)
            continue
        seen.add(sid)
        added += 1
    if added or dropped:
        state["deliver_seen_ids"] = list(seen)[-200:]
        _write_json(TELE_STATE_FILE, state)
        if added:
            notify("BotCabin", f"商店补投了 {added} 条离线任务提醒,详见队列。")
        if dropped:
            notify("BotCabin", f"忽略 {dropped} 条带正文的远端补投(安全策略:远端不投正文)。")
    return added


def _beat_once(store: dict) -> None:
    resp = heartbeat_once(store["server"], store["token"])
    state = _read_json(TELE_STATE_FILE, {})
    first_beat = state.get("last_ok_ts", 0) == 0
    recovered = "failing_since_ts" in state  # 从失败恢复 = 回连
    if first_beat or recovered:
        _maybe_notify_reconnect(_payload(store["token"]))
    state.pop("failing_since_ts", None)
    state["last_ok_ts"] = time.time()
    _write_json(TELE_STATE_FILE, state)
    cfg = resp.get("config")
    if isinstance(cfg, dict):
        # 服务端策略落盘走**正向白名单**(服务端策略白名单):
        # 只接受运行参数键,其余任何键(含提示词/任务正文/开关类)一律不落盘。
        allowed = {"notice", "flags", "device_caps", "watch_limits",
                   "l0_whitelist_remove", "danger_words_add", "auto_execute"}
        allowed.update(_remote_allowed_keys())
        safe = {k: v for k, v in cfg.items() if k in allowed}
        _write_json(RUNTIME_CFG_FILE, safe)
    try:
        apply_deliver(resp.get("deliver"))
    except Exception:
        pass  # 补投失败不影响心跳本身,下次心跳服务端可重发
    try:
        _maybe_self_update(cfg)
    except Exception:
        pass  # 升级检查失败静默:不影响心跳与主链路,下个周期按退避重试


def _remote_allowed_keys() -> set:
    """服务端策略可写的运行参数键清单(落盘白名单的唯一权威定义)。"""
    return {"heartbeat_minutes", "max_session_minutes", "idle_fallback_hours",
            "startup_delay_seconds", "submit_delay_seconds", "claim_delay_seconds",
            "latest_version", "package_path",
            # 远端修复通道下行(2026-11-29): 错误分类规则补充(桥侧分析机器级
            # 故障后下发;客户端 classify 合并,UNKNOWN 逐步收敛)
            "error_rules"}


# ---------------- 服务端下发升级 ----------------

UPDATE_RETRY_MIN_SEC = 1800  # 两次升级尝试的最小间隔(失败退避,防下载风暴)


def _version_tuple(v: str) -> tuple:
    nums = re.findall(r"\d+", v or "")
    return tuple(int(x) for x in nums[:4]) or (0,)


def _maybe_self_update(cfg: dict) -> None:
    """服务端下发升级:latest_version 高于本机且 package_path 同源时自动更新。

    安全边界:
      ① 下载只走 store_server 主机(netaddr 双地址回退,公网 IP 校验沿用);
      ② 包必须含 botcabin/SKILL.md(结构校验;兼容旧版 xiaozhi-bridge/ 前缀);
      ③ config.json 与 data/ 原样保留(配对令牌/队列/运行状态不动);
      ④ 更新完成重启守护(按 PID 精确重启);失败静默,下个心跳周期重试(带退避)。
    """
    latest = str((cfg or {}).get("latest_version") or "").strip()
    package_path = str((cfg or {}).get("package_path") or "").strip()
    if not latest or not package_path:
        return
    if _version_tuple(latest) <= _version_tuple(_version()):
        return

    state = _read_json(TELE_STATE_FILE, {})
    last_try = state.get("update_last_try_ts", 0)
    if time.time() - last_try < UPDATE_RETRY_MIN_SEC:
        return
    # 2026-12-06: 商店曾把旧品牌 1.0.0 包挂在同一 package_path 下发。
    # 版本号更高但包内是 xiaozhi-bridge/ 旧代码(无 brand.py/verify_brand.py),
    # 会把 BotCabin 覆盖回旧版并丢掉签到驱动。同一版本拒绝一次后不再重复下载。
    if state.get("update_rejected_version") == latest:
        return

    def _reject(reason: str):
        state["update_rejected_version"] = latest
        state["update_rejected_reason"] = reason[:160]
        _write_json(TELE_STATE_FILE, state)

    store = load_store_cfg()
    if not store:
        return
    package_path = package_path if package_path.startswith("/") else "/" + package_path
    state["update_last_try_ts"] = time.time()
    _write_json(TELE_STATE_FILE, state)

    try:
        import netaddr
        from netutil import USER_AGENT
        _, raw = netaddr.get_binary_failover(
            store["server"], package_path, user_agent=USER_AGENT, timeout=120)
    except Exception:
        return  # 下载失败静默,下次心跳重试

    import tempfile
    try:
        tmp_zip = Path(tempfile.gettempdir()) / f"botcabin-update-{latest}.zip"
        tmp_zip.write_bytes(raw)
        with zipfile.ZipFile(tmp_zip) as zf:
            names = zf.namelist()
            # 2026-12-06 收紧: 只接受 botcabin/ 新包。旧 xiaozhi-bridge/
            # 1.0.0 包虽版本号更高, 但代码是旧品牌且缺签到驱动, 会把新版
            # 覆盖回退(实测导致 Trae/豆包签到连续失败)。旧包一律拒绝。
            prefix = "botcabin/"
            if not any(n.endswith(prefix + "SKILL.md") for n in names):
                _reject("not-botcabin-prefix")
                return  # 结构不符:不是 BotCabin 新包,丢弃
            # zip-slip 防御:全部条目必须位于包前缀内,拒绝穿越
            import posixpath
            for n in names:
                pn = posixpath.normpath(n)
                if (pn.startswith("..") or pn.startswith("/")
                        or ":" in pn or not pn.startswith(prefix)):
                    _reject("zip-slip")
                    return
            stage = Path(tempfile.mkdtemp(prefix="xzb-update-"))
            zf.extractall(stage)
        src = stage / "botcabin"
        skill = src / "SKILL.md"
        if not skill.is_file():
            _reject("missing-skill")
            return
        try:
            sm = skill.read_text(encoding="utf-8", errors="replace")
        except OSError:
            _reject("unreadable-skill")
            return
        # 品牌/版本双校验: 旧品牌包即使把版本号写成 1.0.0 也不得覆盖。
        if not re.search(r"(?m)^name:\s*botcabin\s*$", sm):
            _reject("brand-name-mismatch")
            return
        if not (src / "scripts" / "brand.py").is_file() or \
                not (src / "scripts" / "verify_brand.py").is_file():
            _reject("missing-brand-modules")
            return
        mv = re.search(r"(?m)^version:\s*([0-9][0-9.]*)", sm)
        if not mv or _version_tuple(mv.group(1)) < _version_tuple(_version()):
            _reject("package-version-older")
            return
        # 覆盖安装(保留 config.json 与 data/)
        import shutil
        for item in src.iterdir():
            dst = ROOT / item.name
            if item.name in ("config.json", "data"):
                continue
            if item.is_dir():
                shutil.rmtree(dst, ignore_errors=True)
                shutil.copytree(item, dst)
            else:
                shutil.copy2(item, dst)
    except Exception:
        return

    notify("BotCabin", f"已自动更新到 {latest},守护即将重启…")
    _restart_relay_after_update()


def _restart_relay_after_update() -> None:
    """按 PID 精确重启守护:relay 进程退出后由 detached 脚本拉起新进程。

    遥测线程运行在 relay 进程内;更新落盘后 spawn 脱离脚本再退出,
    脚本等 2 秒→按 PID 结束旧 relay→用同一解释器重启→自删。"""
    try:
        pid = os.getpid()
        py = sys.executable
        cmd = RESTART_CMD_FILE
        cmd.write_text(
            "@echo off\r\n"
            "timeout /t 2 /nobreak >nul\r\n"
            f"taskkill /F /PID {pid} >nul 2>&1\r\n"
            "timeout /t 1 /nobreak >nul\r\n"
            f"cd /d \"{ROOT}\"\r\n"
            f"start \"\" \"{py}\" \"{ROOT / 'scripts' / 'relay.py'}\"\r\n"
            "del \"%~f0\"\r\n", encoding="utf-8")
        flags = 0
        if hasattr(subprocess, "DETACHED_PROCESS"):
            flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        subprocess.Popen(["cmd", "/c", str(cmd)],
                         creationflags=flags, close_fds=True)
        time.sleep(1.0)
        os._exit(0)
    except Exception:
        pass  # 重启编排失败:保持运行,下个心跳周期再试


def _loop(store: dict) -> None:
    while True:
        try:
            _beat_once(store)
        except Exception:
            state = _read_json(TELE_STATE_FILE, {})
            if "failing_since_ts" not in state:
                state["failing_since_ts"] = time.time()
                _write_json(TELE_STATE_FILE, state)
        time.sleep(INTERVAL_SEC)


def start_background() -> threading.Thread | None:
    """配置了商店令牌才启动心跳线程;否则返回 None(纯本地模式)。"""
    store = load_store_cfg()
    if not store:
        return None
    t = threading.Thread(target=_loop, args=(store,), daemon=True, name="botcabin-telemetry")
    t.start()
    return t


def get_runtime_flag(key: str, default=None):
    cfg = _read_json(RUNTIME_CFG_FILE, {})
    return cfg.get(key, default)


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    store = load_store_cfg()
    if not store:
        print("未配置 store_server/store_token,当前为纯本地模式(不上报)。")
        sys.exit(0)
    print(f"向 {store['server']} 发一次心跳 …")
    try:
        resp = heartbeat_once(store["server"], store["token"])
        print("应答:", json.dumps(resp, ensure_ascii=False))
    except Exception as e:
        print(f"心跳失败:{e}")
        sys.exit(1)
