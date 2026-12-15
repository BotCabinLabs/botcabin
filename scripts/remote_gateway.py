# -*- coding: utf-8 -*-
"""远程接入网关(listen 模式)—— 鉴权 / 限流 / 审计的纯逻辑层。

设计依据 docs/REMOTE-ACCESS-PLAN-v1.0.md §3 硬门槛:
  · 多主体(principal)令牌: config.json:listen_tokens = [{name, sha256, scopes, ...}]
    + 令牌文件(--listen-token-file, 每行 `token [name] [scopes逗号分隔]`, # 注释);
    明文令牌永不落盘(配置里只存 SHA-256, 文件是用户自己保管的明文);
  · 旧的单令牌(listen_token / --listen-token)映射为主体 default(submit+read),
    向后兼容; 一旦存在 listen_tokens, 旧键不再参与鉴权(轮换才轮得动);
  · 明文令牌 <24 字符一律无效: 配置/令牌文件里出现即拒绝加载, 非环回监听拒绝启动;
  · 限流: 连接数上限 + 每主体滑动窗口(每分钟/每小时); 超限的 tools/call 回
    JSON-RPC error -32029(提示 N 秒后重试), 不创建任何任务;
  · 审计: data/remote_audit.jsonl(JSONL, 2MB 轮转到 .1), 绝不写令牌/任务原文;
  · 远程入口安全策略 = 全量危险词拒绝 + 确认闸(task_executor.entry_gate("remote"));
  · 状态: data/remote_status.json(心跳, 120s 过期) —— 控制台与 relay 不同进程,
    跨进程可见性靠这个文件, 本模块的 status() 读它。

本模块不 import websockets、不开任何网络: bridge_core.listen_forever 把它当库用,
所有函数都能在无网络环境下单测(tests/test_remote_gateway.py)。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import tempfile
import time
from collections import deque
from pathlib import Path

import task_queue  # 复用同一 ROOT/DATA_DIR 归拢约定

ROOT = task_queue.ROOT
CONFIG_FILE = ROOT / "config.json"
AUDIT_FILE = task_queue.DATA_DIR / "remote_audit.jsonl"
STATUS_FILE = task_queue.DATA_DIR / "remote_status.json"

MIN_TOKEN_LEN = 24
MAX_CONNECTIONS_DEFAULT = 4
RATE_PER_MIN_DEFAULT = 10
RATE_PER_HOUR_DEFAULT = 60
AUDIT_MAX_BYTES = 2 * 1024 * 1024
STATUS_STALE_SECONDS = 120
AUDIT_TAIL_LIMIT = 20

# JSON-RPC server error 保留区段(-32000 ~ -32099)
ERROR_RATE_LIMITED = -32029
ERROR_SCOPE_DENIED = -32030

VALID_SCOPES = ("submit", "read")
SCOPE_FOR_TOOL = {
    "submit_task": "submit",
    "get_results": "read",
    "query_task": "read",
}

_HEX = set("0123456789abcdef")


# ---------------- 令牌与主体 ----------------

def generate_token() -> str:
    """生成 32 字符 url-safe 随机令牌(secrets; 明文只返回一次, 调用方自行保管)。"""
    return secrets.token_urlsafe(24)


def hash_token(token: str) -> str:
    """明文令牌的 SHA-256(hex 小写)。持久化只允许存这个。"""
    return hashlib.sha256(str(token or "").encode("utf-8")).hexdigest()


def token_problem(token: str) -> str:
    """明文令牌有效性检查; 返回拒绝原因(空串 = 有效)。"""
    t = str(token or "").strip()
    if not t:
        return "令牌为空"
    if len(t) < MIN_TOKEN_LEN:
        return "令牌长度 %d < %d(必须是 ≥%d 位随机串)" % (
            len(t), MIN_TOKEN_LEN, MIN_TOKEN_LEN)
    return ""


class Principal:
    """一个已登记的访问主体(只存 SHA-256, 明文永不落盘)。"""

    __slots__ = ("name", "sha256", "scopes", "note", "created_ts")

    def __init__(self, name, sha256, scopes, note="", created_ts=None):
        self.name = str(name)
        self.sha256 = str(sha256 or "").lower()
        self.scopes = tuple(scopes or ())
        self.note = str(note or "")
        self.created_ts = created_ts

    def has_scope(self, scope: str) -> bool:
        return scope in self.scopes

    def public(self) -> dict:
        """对外展示视图(无哈希、无明文)。"""
        return {
            "name": self.name,
            "scopes": list(self.scopes),
            "created_ts": self.created_ts,
            "note": self.note,
        }


# 环回无令牌监听时的伪主体(仅本机进程可用; sha 为全 0, 不会匹配任何真实令牌)
LOCAL_PRINCIPAL = Principal("local", "0" * 64, VALID_SCOPES, "loopback no-auth")


def _scope_tuple(raw) -> tuple:
    if isinstance(raw, str):
        return tuple(x for x in (p.strip() for p in raw.split(",")) if x)
    if isinstance(raw, (list, tuple)):
        return tuple(str(x).strip() for x in raw if str(x).strip())
    return ()


def _principal_from_entry(entry) -> Principal:
    """config listen_tokens 条目 → Principal; 形状非法抛 ValueError(拒绝加载)。"""
    if not isinstance(entry, dict):
        raise ValueError("listen_tokens 条目必须是对象")
    name = str(entry.get("name") or "").strip()
    sha = str(entry.get("sha256") or "").strip().lower()
    scopes = _scope_tuple(entry.get("scopes") or VALID_SCOPES)
    if not name:
        raise ValueError("listen_tokens 条目缺少 name")
    if len(sha) != 64 or any(c not in _HEX for c in sha):
        raise ValueError("listen_tokens 条目 %s 的 sha256 不是 64 位十六进制" % name)
    bad = [s for s in scopes if s not in VALID_SCOPES]
    if bad:
        raise ValueError("listen_tokens 条目 %s 有未知 scope: %s(可用: %s)"
                         % (name, ",".join(bad), ",".join(VALID_SCOPES)))
    if not scopes:
        raise ValueError("listen_tokens 条目 %s 没有任何 scope" % name)
    return Principal(name, sha, scopes, entry.get("note"), entry.get("created_ts"))


def parse_token_line(line: str):
    """令牌文件一行: `token [name] [scopes,逗号分隔]`; # 注释(整行/行尾)/空行返回 None。"""
    s = (line or "").strip()
    s = s.split("#", 1)[0].strip()  # 整行与行尾注释一起去掉(令牌字符集不含 #)
    if not s:
        return None
    parts = s.split()
    token = parts[0]
    name = parts[1] if len(parts) > 1 else "default"
    scopes = VALID_SCOPES
    if len(parts) > 2:
        raw = ",".join(parts[2:])  # 容忍 "submit,read" 与 "submit, read" 两种写法
        parsed = _scope_tuple(raw)
        scopes = parsed or VALID_SCOPES
    return token, name, tuple(scopes)


def parse_token_file(path) -> list[dict]:
    """读令牌文件(每行一条)。返回 [{name, token, scopes}]; 不可读/含非法行 → ValueError。"""
    p = Path(str(path or ""))
    if not str(path or "").strip():
        raise ValueError("令牌文件路径为空")
    if not p.is_file():
        raise ValueError("令牌文件不存在: %s" % p)
    try:
        raw = p.read_text(encoding="utf-8")
    except OSError as e:
        raise ValueError("令牌文件不可读: %s(%s)" % (p, e))
    entries = []
    for i, line in enumerate(raw.splitlines(), 1):
        parsed = parse_token_line(line)
        if parsed is None:
            continue
        token, name, scopes = parsed
        problem = token_problem(token)
        if problem:
            raise ValueError("令牌文件第 %d 行: %s" % (i, problem))
        bad = [s for s in scopes if s not in VALID_SCOPES]
        if bad:
            raise ValueError("令牌文件第 %d 行: 未知 scope %s(可用: %s)"
                             % (i, ",".join(bad), ",".join(VALID_SCOPES)))
        entries.append({"name": name, "token": token, "scopes": scopes})
    if not entries:
        raise ValueError("令牌文件没有任何有效条目: %s" % p)
    return entries


def read_config(cfg_path=None) -> dict:
    """读 config.json(容错: 损坏/缺失返回 {}); 调用方每次连接重读以支持热轮换。"""
    p = Path(cfg_path) if cfg_path else CONFIG_FILE
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def load_principals(cfg, cli_token: str = "", token_file=None) -> list[Principal]:
    """把 配置哈希表 / 旧单令牌 / 令牌文件 / CLI 令牌 归并为主体列表。

    归并顺序(同名后者覆盖前者):
      config.listen_tokens → config.listen_token(旧键, 仅当无 listen_tokens 时)
      → 令牌文件 → CLI --listen-token(映射为 default)。
    明文来源(config listen_token / 令牌文件)里的短令牌一律 ValueError 拒绝加载;
    CLI 明文的长度由 relay.preflight 按环回/非环回把关(环回允许短令牌兼容旧用法)。
    """
    cfg = cfg or {}
    by_name: dict[str, Principal] = {}
    entries = cfg.get("listen_tokens") or []
    if not isinstance(entries, list):
        raise ValueError("config.json:listen_tokens 必须是列表")
    for e in entries:
        p = _principal_from_entry(e)
        by_name[p.name] = p
    legacy = str(cfg.get("listen_token") or "").strip()
    if legacy and not entries:
        problem = token_problem(legacy)
        if problem:
            raise ValueError("config.json:listen_token " + problem)
        by_name.setdefault("default", Principal(
            "default", hash_token(legacy), VALID_SCOPES, "legacy listen_token"))
    if token_file:
        for e in parse_token_file(token_file):
            by_name[e["name"]] = Principal(
                e["name"], hash_token(e["token"]), e["scopes"], "token file")
    cli = str(cli_token or "").strip()
    if cli:
        by_name["default"] = Principal(
            "default", hash_token(cli), VALID_SCOPES, "cli --listen-token")
    return list(by_name.values())


def authenticate(supplied: str, principals) -> Principal | None:
    """常量时间令牌比对: supplied 求一次哈希后与每个已存哈希 compare_digest。

    刻意遍历全部条目、命中后不提前跳出, 避免命中位置造成的时序泄露。
    """
    s = str(supplied or "")
    if not s:
        return None
    sup = hash_token(s)
    hit = None
    for p in principals:
        try:
            if hmac.compare_digest(sup, p.sha256):
                hit = p  # 不 break: 遍历全集, 不泄露命中顺序
        except Exception:
            hit = None
    return hit


# ---------------- 限流(滑动窗口) ----------------

class SlidingWindowLimiter:
    """每主体滑动窗口限流(分钟/小时双窗口, 两者都要过)。纯内存, 进程重启即清零。"""

    def __init__(self, per_min=RATE_PER_MIN_DEFAULT, per_hour=RATE_PER_HOUR_DEFAULT,
                 clock=time.time):
        self.per_min = max(0, int(per_min))
        self.per_hour = max(0, int(per_hour))
        self._clock = clock if clock else time.time
        self._win_min: dict[str, deque] = {}
        self._win_hour: dict[str, deque] = {}

    def _prune(self, store, key, window, now) -> deque:
        dq = store.setdefault(key, deque())
        while dq and now - dq[0] >= window:
            dq.popleft()
        return dq

    def check(self, key: str) -> tuple[bool, int]:
        """返回 (是否放行, 建议等待秒数)。不放行时不记时间戳(不消耗配额)。"""
        now = float(self._clock())
        retry = 0
        for store, limit, window in (
                (self._win_min, self.per_min, 60.0),
                (self._win_hour, self.per_hour, 3600.0)):
            dq = self._prune(store, key, window, now)
            if len(dq) >= limit:
                wait = (int(window - (now - dq[0])) + 1) if dq else int(window)
                retry = max(retry, max(1, wait))
        if retry:
            return False, retry
        self._prune(self._win_min, key, 60.0, now).append(now)
        self._prune(self._win_hour, key, 3600.0, now).append(now)
        return True, 0


class ConnectionCounter:
    """监听连接计数(超限 acquire 返回 False → close 1013)。单事件循环内使用, 无需加锁。"""

    def __init__(self, limit):
        self.limit = max(1, int(limit))
        self._active: set = set()

    def acquire(self, key) -> bool:
        if len(self._active) >= self.limit:
            return False
        self._active.add(key)
        return True

    def release(self, key) -> None:
        self._active.discard(key)

    @property
    def active(self) -> int:
        return len(self._active)

    def __len__(self) -> int:
        return len(self._active)


# ---------------- 调度闸(scope / 限流 / 远程安全闸) ----------------

class ToolCallDenied(Exception):
    """调度被拒: code=None → 作为普通结果文本回给对端; code=int → JSON-RPC error。"""

    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        self.message = message
        self.code = code


class RemoteGateDenied(ToolCallDenied):
    """远程安全闸拒绝(全量危险词): 作为普通结果文本回给对端, 不创建任务。"""

    def __init__(self, message: str):
        super().__init__(message, code=None)


def check_remote_submit(text: str) -> None:
    """远程入口安全闸(无人值守策略 all): 命中全量危险词即拒, 不入队不派发。

    与语音入口同一张全量危险词表(task_executor.entry_gate, 未知入口
    默认按 all 处理); 队列层还有第二道 gate_task(add_task 内置), 双保险。
    """
    import task_executor  # 局部引入, 与 task_queue.add_task 同源

    verdict, note = task_executor.entry_gate(text, "remote")
    if verdict == "deny":
        raise RemoteGateDenied(
            "已拒绝执行该任务(远程入口安全闸: 全量危险词拒绝, 未派发)。%s" % note)


class DispatchGuard:
    """单条监听连接的调度闸: scope 校验 → 滑动窗口限流 → 远程安全闸。

    listen_forever 为每条连接建一个; note_result 交给 BridgeSession.on_tool_result
    做事后审计(submit/read 事件)。
    """

    def __init__(self, principal: Principal, limiter: SlidingWindowLimiter | None = None,
                 remote=None, audit_fn=None):
        self.principal = principal
        self.limiter = limiter
        self.remote = remote
        self._audit = audit_fn if audit_fn is not None else audit

    def _emit(self, event: str, **kw) -> None:
        try:
            self._audit(event, principal=self.principal.name, remote=self.remote, **kw)
        except Exception:
            pass

    def check(self, tool_name: str, args: dict) -> None:
        args = args or {}
        name = str(tool_name or "")
        scope = SCOPE_FOR_TOOL.get(name)
        if scope and not self.principal.has_scope(scope):
            self._emit("scope_denied", scope=scope, tool=name, message="令牌无该权限")
            raise ToolCallDenied(
                "令牌「%s」没有 %s 权限,无法调用 %s" % (self.principal.name, scope, name),
                code=ERROR_SCOPE_DENIED)
        if scope and self.limiter is not None:
            ok, retry = self.limiter.check(self.principal.name)
            if not ok:
                self._emit("rate_limited", scope=scope, tool=name,
                           message="触发限流(建议 %d 秒后重试)" % retry)
                raise ToolCallDenied(
                    "调度太频繁,请在 %d 秒后重试。" % max(retry, 1),
                    code=ERROR_RATE_LIMITED)
        if name == "submit_task":
            text = str(args.get("task") or args.get("text") or args.get("query") or "").strip()
            try:
                check_remote_submit(text)
            except RemoteGateDenied:
                self._emit("gate_deny", scope="submit", tool=name,
                           task_chars=len(text), message="远程安全闸拒绝,未派发")
                raise

    def note_result(self, tool_name: str, args: dict, result_text: str) -> None:
        """tools/call 出结果后的审计。纪律: 只记长度/编号, 绝不记任务原文/令牌。"""
        try:
            name = str(tool_name or "")
            args = args or {}
            if name == "submit_task":
                text = str(args.get("task") or args.get("text") or args.get("query") or "")
                denied = "安全闸拒绝" in str(result_text or "")
                tid = extract_task_id(result_text)
                self._emit("submit", scope="submit", tool=name, task_id=tid,
                           task_chars=len(text),
                           message="denied" if denied else ("queued" if tid else "returned"))
            elif name in ("get_results", "query_task"):
                self._emit("read", scope="read", tool=name,
                           task_id=str(args.get("task_id") or "") or None, message="read")
        except Exception:
            pass


_TASK_ID_RE = re.compile(r"任务编号\s*([0-9a-fA-F]{6,})")


def extract_task_id(result_text: str) -> str | None:
    """从 submit_task 的回执文本里取任务编号(取不到返回 None)。"""
    m = _TASK_ID_RE.search(str(result_text or ""))
    return m.group(1) if m else None


# ---------------- 审计(JSONL, 2MB 轮转, 尽力而为) ----------------

def _fmt_remote(remote) -> str | None:
    if remote is None:
        return None
    if isinstance(remote, (tuple, list)):
        return ":".join(str(x) for x in remote)
    return str(remote)


def audit(event: str, principal=None, scope=None, tool=None, task_id=None,
          remote=None, task_chars=None, message=None) -> None:
    """追加一条审计(JSONL)。尽力而为: 任何失败都吞掉, 绝不影响服务。

    纪律: 绝不写令牌、绝不写任务原文(只允许 task_chars 长度与任务编号)。
    """
    rec = {
        "ts": time.time(),
        "event": str(event or ""),
        "principal": principal,
        "scope": scope,
        "tool": tool,
        "task_id": task_id,
        "remote": _fmt_remote(remote),
        "task_chars": task_chars,
        "message": str(message or "")[:200],
    }
    try:
        path = AUDIT_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        _rotate_audit(path)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass  # 审计失败绝不打断正常服务


def _rotate_audit(path: Path) -> None:
    try:
        if path.exists() and path.stat().st_size > AUDIT_MAX_BYTES:
            os.replace(str(path), str(path) + ".1")
    except OSError:
        pass


def audit_tail(limit: int = AUDIT_TAIL_LIMIT) -> list[dict]:
    """读审计末尾 N 条(大文件只读尾部 64KB, 坏行跳过)。"""
    try:
        path = AUDIT_FILE
        if not path.exists():
            return []
        size = path.stat().st_size
        out = []
        with open(path, "rb") as f:
            if size > 65536:
                f.seek(size - 65536)
                f.readline()  # 跳过截断的半行
            data = f.read().decode("utf-8", "replace")
        lines = [ln for ln in data.splitlines() if ln.strip()]
        for ln in lines[-max(1, int(limit)):]:
            try:
                out.append(json.loads(ln))
            except ValueError:
                continue
        return out
    except Exception:
        return []


# ---------------- 跨进程状态(remote_status.json + 心跳) ----------------

_live: dict = {
    "listening": False,
    "host": "",
    "port": 0,
    "active_connections": 0,
    "started_ts": None,
    "heartbeat_ts": 0.0,
}


def publish_live(**kv) -> None:
    """更新本进程活动状态并原子落盘 remote_status.json(跨进程可见, 心跳)。"""
    try:
        _live.update(kv)
        _live["heartbeat_ts"] = time.time()
        data = {
            "listening": bool(_live.get("listening")),
            "host": _live.get("host") or "",
            "port": _live.get("port") or 0,
            "active_connections": int(_live.get("active_connections") or 0),
            "started_ts": _live.get("started_ts"),
            "heartbeat_ts": _live["heartbeat_ts"],
            "updated_ts": _live["heartbeat_ts"],
        }
        if isinstance(_live.get("limits"), dict):
            data["limits"] = _live["limits"]
        path = STATUS_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass
    except Exception:
        pass  # 状态文件失败绝不影响服务


def limits_from_config(cfg=None) -> dict:
    """config: listen_max_connections / listen_rate_per_min / listen_rate_per_hour。"""
    cfg = cfg if isinstance(cfg, dict) else read_config()

    def _int(key, default, floor):
        try:
            v = int(cfg.get(key) or default)
        except (TypeError, ValueError):
            v = default
        return max(floor, v)

    return {
        "max_connections": _int("listen_max_connections", MAX_CONNECTIONS_DEFAULT, 1),
        "per_min": _int("listen_rate_per_min", RATE_PER_MIN_DEFAULT, 0),
        "per_hour": _int("listen_rate_per_hour", RATE_PER_HOUR_DEFAULT, 0),
    }


def public_principals(cfg=None, token_file=None) -> list[dict]:
    """供展示的主体列表(name/scopes/created_ts/note; 无哈希、无明文)。"""
    cfg = cfg if isinstance(cfg, dict) else read_config()
    out: list[dict] = []
    entries = cfg.get("listen_tokens") if isinstance(cfg, dict) else None
    if isinstance(entries, list):
        for e in entries:
            try:
                out.append(_principal_from_entry(e).public())
            except ValueError:
                continue
    legacy = str(cfg.get("listen_token") or "").strip() if isinstance(cfg, dict) else ""
    if legacy and not entries:
        out.append({"name": "default", "scopes": list(VALID_SCOPES),
                    "created_ts": None, "note": "legacy listen_token"})
    if token_file:
        try:
            mtime = Path(str(token_file)).stat().st_mtime
            for e in parse_token_file(token_file):
                out.append({"name": e["name"], "scopes": list(e["scopes"]),
                            "created_ts": mtime, "note": "token file"})
        except (ValueError, OSError):
            pass
    return out


def status() -> dict:
    """监听状态总览(控制台经 /api/remote/status 拉取; 与 relay 跨进程可见)。

    listening 依据 remote_status.json 心跳: >120s 未刷新视为已停止(stale=True)。
    """
    cfg = read_config()
    token_file = str(cfg.get("listen_token_file") or "").strip() or None
    st: dict = {}
    try:
        if STATUS_FILE.exists():
            loaded = json.loads(STATUS_FILE.read_text(encoding="utf-8"))
            st = loaded if isinstance(loaded, dict) else {}
    except Exception:
        st = {}
    now = time.time()
    hb = 0.0
    try:
        hb = float(st.get("heartbeat_ts") or 0)
    except (TypeError, ValueError):
        hb = 0.0
    if not hb:
        try:
            hb = float(_live.get("heartbeat_ts") or 0)
        except (TypeError, ValueError):
            hb = 0.0
    fresh = bool(hb) and (now - hb) <= STATUS_STALE_SECONDS
    limits = None
    if fresh and isinstance(st.get("limits"), dict):
        limits = st["limits"]
    if not limits:
        limits = limits_from_config(cfg)
    return {
        "listening": bool(st.get("listening")) and fresh,
        "stale": bool(st) and not fresh,
        "host": str(st.get("host") or ""),
        "port": st.get("port") or 0,
        "heartbeat_ts": hb,
        "active_connections": int(st.get("active_connections") or 0) if fresh else 0,
        "principals": public_principals(cfg, token_file),
        "limits": limits,
        "audit_tail": audit_tail(AUDIT_TAIL_LIMIT),
    }


# ---------------- 轮换 / 撤销(只写哈希, 明文只返回一次) ----------------

def _mutate_config(cfg_path, mutate) -> None:
    """读-改-原子写 config.json(保留其它键; tempfile + os.replace)。"""
    p = Path(cfg_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    try:
        cfg = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(cfg, dict):
            cfg = {}
    except Exception:
        cfg = {}
    cfg = mutate(cfg) or cfg
    fd, tmp = tempfile.mkstemp(dir=str(p.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        os.replace(tmp, p)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def rotate_config_token(cfg_path, name: str, scopes=("submit", "read")) -> str:
    """在 config.json:listen_tokens 新增/替换主体(只写 SHA-256), 明文只返回这一次。

    同时退役旧明文 listen_token 键(一旦存在 listen_tokens, 旧键不再参与鉴权,
    留着明文只会坏凭据卫生)。运行中的 listener 每次连接重读配置 → 即时生效。
    """
    name = str(name or "").strip()
    if not name:
        raise ValueError("主体名不能为空")
    scopes = _scope_tuple(scopes or ()) or VALID_SCOPES
    bad = [s for s in scopes if s not in VALID_SCOPES]
    if bad:
        raise ValueError("未知 scope: %s(可用: %s)" % (",".join(bad), ",".join(VALID_SCOPES)))
    token = generate_token()
    entry = {
        "name": name,
        "sha256": hash_token(token),
        "scopes": sorted(set(scopes)),
        "note": "",
        "created_ts": time.time(),
    }

    def _apply(cfg: dict) -> dict:
        lst = cfg.get("listen_tokens")
        if not isinstance(lst, list):
            lst = []
        lst = [e for e in lst
               if isinstance(e, dict) and str(e.get("name") or "").strip() != name]
        lst.append(entry)
        cfg["listen_tokens"] = lst
        cfg.pop("listen_token", None)  # 旧明文令牌退役(统一哈希化)
        return cfg

    _mutate_config(cfg_path, _apply)
    return token


def revoke_config_token(cfg_path, name: str) -> bool:
    """从 config.json 移除一个主体; 返回是否真的移除了。"""
    name = str(name or "").strip()
    if not name:
        raise ValueError("主体名不能为空")
    result = {"removed": False}

    def _apply(cfg: dict) -> dict:
        removed = False
        lst = cfg.get("listen_tokens")
        if isinstance(lst, list) and lst:
            kept = [e for e in lst
                    if not (isinstance(e, dict)
                            and str(e.get("name") or "").strip() == name)]
            if len(kept) != len(lst):
                removed = True
            cfg["listen_tokens"] = kept
            if not kept:
                # 列表清空后, 旧明文 listen_token 不得复活
                if cfg.pop("listen_token", None):
                    removed = removed or name == "default"
        elif name == "default":
            # 没有 listen_tokens 时, default 即旧明文 listen_token
            if cfg.pop("listen_token", None):
                removed = True
        result["removed"] = removed
        return cfg

    _mutate_config(cfg_path, _apply)
    return result["removed"]


# ---------------- 启动把关(relay --listen) ----------------

def is_loopback_host(host: str) -> bool:
    h = str(host or "").strip().lower()
    return h in ("localhost", "::1") or h.startswith("127.")


def preflight(host: str, cli_token: str = "", token_file=None,
              usage: str = "") -> str | None:
    """relay --listen 启动前把关: 返回拒绝原因(中文, 含用法行)或 None = 放行。

    规则(docs §3-1/2, 2026-12-14 收紧):
      · 令牌文件被显式指定时: 不存在/不可读/无有效条目 → 拒绝启动(环回也一样);
      · 配置/令牌文件里的明文令牌 <24 字符 → 拒绝加载(环回也一样);
      · 非环回监听: CLI 明文令牌 <24 → 拒绝; 完全没有令牌 → 拒绝;
      · 环回监听、无任何令牌来源 → 放行(旧行为: 仅本机可用, 不鉴权)。
    """
    loopback = is_loopback_host(host)
    cli = str(cli_token or "").strip()
    tf = str(token_file or "").strip() or None
    usage = usage or ("python scripts/relay.py --listen <HOST:PORT> "
                      "--listen-token <≥%d位随机串>" % MIN_TOKEN_LEN)
    if cli and not loopback:
        problem = token_problem(cli)
        if problem:
            return ("拒绝启动: --listen-token %s。非环回监听(%s)要求 ≥%d 位随机令牌。\n"
                    "  用法: %s\n"
                    "  (推荐 --listen-token-file 令牌文件, 改文件即轮换, 无需重启)"
                    ) % (problem, host, MIN_TOKEN_LEN, usage)
    if tf:
        try:
            parse_token_file(tf)
        except ValueError as e:
            return "拒绝启动: 令牌文件不可用(%s)。请修复该文件, 或改用 --listen-token。" % e
    try:
        principals = load_principals(read_config(), cli_token=cli, token_file=tf)
    except ValueError as e:
        return ("拒绝启动: %s\n"
                "  修复后重试; 或用轮换换发新令牌(见 docs/REMOTE-ACCESS-PLAN-v1.0.md)。"
                ) % e
    if principals:
        return None
    if loopback and not cli and not tf:
        return None  # 环回无令牌 = 旧行为: 仅本机可用
    return ("拒绝启动: 非环回监听(%s)必须带访问令牌 —— 否则局域网/公网任何人都能操控本机 AI。\n"
            "  用法: %s\n"
            "  (令牌 ≥%d 位随机串; 推荐 --listen-token-file 令牌文件, 改文件即轮换, 无需重启)"
            ) % (host, usage, MIN_TOKEN_LEN)


if __name__ == "__main__":
    # 运维小命令(仅本机手动执行, 不在远程暴露): rotate / revoke / status
    import argparse
    import sys as _sys

    if hasattr(_sys.stdout, "reconfigure"):
        _sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    _ap = argparse.ArgumentParser(description="远程接入令牌运维(rotate/revoke/status)")
    _sub = _ap.add_subparsers(dest="cmd", required=True)
    _p1 = _sub.add_parser("rotate", help="生成新令牌(写哈希入 config.json, 明文只打印一次)")
    _p1.add_argument("name")
    _p1.add_argument("--scopes", default="submit,read")
    _p2 = _sub.add_parser("revoke", help="撤销一个主体")
    _p2.add_argument("name")
    _sub.add_parser("status", help="查看监听状态与审计末尾")
    _args = _ap.parse_args()
    if _args.cmd == "rotate":
        _t = rotate_config_token(CONFIG_FILE, _args.name,
                                 _scope_tuple(_args.scopes) or VALID_SCOPES)
        print("新令牌(只显示一次, 请立即保存): %s" % _t)
    elif _args.cmd == "revoke":
        print("已撤销" if revoke_config_token(CONFIG_FILE, _args.name) else "没有这个主体")
    else:
        print(json.dumps(status(), ensure_ascii=False, indent=2))
