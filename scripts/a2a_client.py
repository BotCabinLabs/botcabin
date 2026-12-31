# -*- coding: utf-8 -*-
"""a2a_client.py —— 可选 A2A 远端执行体 Client（A2A-02 最小安全闭环，实验性）。

纯逻辑模块：自身不监听端口；所有网络请求集中在可注入的 ``http_post``
（签名 ``http_post(method, url, headers, body, timeout) -> (status, dict_or_text)``），
单元测试注入假 callable 即可 100% 离线运行，绝不访问真实网络。

安全边界：
1. 默认禁用远端派发：存储文件不存在时 ``list_remotes()`` 返回 ``[]``，
   ``dispatch_enabled()`` 返回 ``False``，远端条目 ``enabled`` 默认 ``False``，
   ``send_task`` 对未启用条目直接抛 ``ValueError("远端执行体未启用")``。
2. 凭据只走环境变量：条目仅保存环境变量名 ``token_env``，绝不落盘 token 明文。
   payload 出现 ``token`` / ``api_key`` / ``secret`` 字段直接拒绝
   （``ValueError("凭据只支持通过环境变量提供")``）。请求发送时才从
   ``os.environ`` 读取值拼 ``Authorization: Bearer <值>``，``list_remotes``
   只返回布尔 ``has_env_token``，绝不返回环境变量值。
3. 严格出站 SSRF 校验（``validate_remote_url``）：仅允许 http/https，禁止
   userinfo；仅允许 80/443 或 1024..65535 端口；解析出的每一个 IP 都必须满足
   ``ipaddress.ip_address(ip).is_global``（拒绝 localhost/127.*/::1/10.*/172.16-31.*/
   192.168.*/169.254.*/0.0.0.0/IPv6 ULA fc00::/7/组播/保留/未指定地址）。
   本地 127.0.0.1 测试服务同样会被拒绝（安全铁则，本模块不提供私网白名单；
   如需局域网/内网联调须由用户在后续独立配置中显式开启实验开关并自担风险）。
   每次发送请求前（含 fetch_agent_card、send_task 与底层默认 HTTP 实现）都会
   重新执行 URL 校验；默认 urllib 实现使用自定义 RedirectHandler 拒绝跨主机/
   跨端口/降级重定向。
4. 存储原子性：模块级 ``RLock`` + 同目录临时文件 ``os.replace`` 原子替换；
   测试可 monkeypatch 模块常量 ``STORE_FILE`` 到临时目录，绝不触碰真实 data/。

RPC 地址规范化规则（docstring 约定）：
- 条目支持可选 ``rpc_url`` 字段，若提供则先经 ``validate_remote_url`` 规范化保存；
- 缺省 ``rpc_url`` 由 ``card_url`` 推导：去掉结尾的 ``/.well-known/agent-card.json``
  后缀（忽略大小写与末尾多余斜杠）后拼接 ``/a2a``。例如
  ``https://agent.example/.well-known/agent-card.json`` -> ``https://agent.example/a2a``；
  若 ``card_url`` 本身不以该后缀结尾，则去末尾 ``/`` 后拼接 ``/a2a``。
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import secrets
import socket
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STORE_FILE = ROOT / "data" / "a2a_remotes.json"

_LOCK = threading.RLock()
TOKEN_ENV_RE = re.compile(r"^[A-Z_][A-Z0-9_]{0,63}$")
FORBIDDEN_CRED_KEYS = frozenset({"token", "api_key", "secret"})
CARD_SUFFIX = "/.well-known/agent-card.json"

MAX_NAME_CHARS = 40
MAX_SKILLS = 10
MAX_TEXT_CHARS = 10000
MAX_REPLY_CHARS = 20000
MAX_HTTP_BYTES = 4 * 1024 * 1024
DEFAULT_TIMEOUT = 8.0
SEND_TIMEOUT = 60.0

# 与 a2a_server.py 一致的常见绝对路径脱敏，避免远端回复带出本机/远端绝对路径。
_WIN_PATH_RE = re.compile(r"(?i)\b[a-z]:\\[^\s\"'<>|*?]+")
_UNC_PATH_RE = re.compile(r"\\\\[^\s\"'<>|*?]+")
_UNIX_ABS_RE = re.compile(
    r"(?<![\w/])/(?:Users|home|root|tmp|var|etc|opt|private|mnt)(?:/[^\s\"'<>|*?]+)+"
)


def _sanitize_text(text: str, limit: int) -> str:
    s = str(text or "")
    s = _WIN_PATH_RE.sub("[已隐藏路径]", s)
    s = _UNC_PATH_RE.sub("[已隐藏路径]", s)
    s = _UNIX_ABS_RE.sub("[已隐藏路径]", s)
    return s[:limit]


def _check_no_plain_credentials(payload: dict) -> None:
    for key in payload:
        if str(key).strip().lower() in FORBIDDEN_CRED_KEYS:
            raise ValueError("凭据只支持通过环境变量提供")


def _validate_token_env(token_env) -> str:
    if token_env is None:
        return ""
    if not isinstance(token_env, str):
        raise ValueError("token_env 必须是字符串环境变量名")
    val = token_env.strip()
    if val == "":
        return ""
    if not TOKEN_ENV_RE.fullmatch(val):
        raise ValueError("token_env 必须匹配 ^[A-Z_][A-Z0-9_]{0,63}$")
    return val


def _has_env_token(token_env: str) -> bool:
    return bool(token_env) and bool(os.environ.get(token_env))


def _bearer_headers(token_env: str, base: dict | None = None) -> dict:
    headers = dict(base or {})
    # 仅在真正发请求时从环境变量读取值，绝不写盘、绝不写进返回对象。
    tok = os.environ.get(token_env) if token_env else ""
    if tok:
        headers["Authorization"] = "Bearer " + tok
    return headers


def _resolve_ip_values(host: str, port: int, resolver) -> list[str]:
    if resolver is None:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    else:
        try:
            infos = resolver(host, port)
        except TypeError:
            infos = resolver(host)
    if isinstance(infos, (str, bytes)):
        infos = [infos]
    out: list[str] = []
    for item in infos or []:
        if isinstance(item, bytes):
            out.append(item.decode("utf-8", "replace"))
        elif isinstance(item, str):
            out.append(item)
        elif isinstance(item, (tuple, list)) and item:
            # 兼容 socket.getaddrinfo 返回的 (family, type, proto, canon, sockaddr)
            cand = item[-1] if isinstance(item[-1], (tuple, list)) else item[0]
            if isinstance(cand, (tuple, list)) and cand:
                cand = cand[0]
            if cand is not None:
                out.append(str(cand))
    return out


def validate_remote_url(url: str, resolver=None) -> str:
    """严格校验远端出站 URL，返回规范化后的 URL 字符串；非法抛 ValueError。

    resolver 可选注入（便于离线测试与自定义 DNS）：支持 ``resolver(host)`` 或
    ``resolver(host, port)``，返回 IP 字符串列表或 ``getaddrinfo`` 元组列表。
    所有解析出的 IP 均要求 ``is_global == True``，不做任何私网/环回白名单放行。
    """
    if not isinstance(url, str):
        raise ValueError("URL 必须是字符串")
    raw = url.strip()
    if not raw or len(raw) > 2048 or any(ord(c) < 32 for c in raw):
        raise ValueError("URL 为空或包含非法字符")
    try:
        parts = urllib.parse.urlsplit(raw)
    except ValueError as exc:
        raise ValueError("URL 解析失败") from exc

    scheme = (parts.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise ValueError("仅支持 http/https 协议")

    netloc = parts.netloc or ""
    if "@" in netloc or parts.username is not None or parts.password is not None:
        raise ValueError("URL 不允许包含用户名密码")

    host = parts.hostname or ""
    if not host or any(ch.isspace() for ch in host):
        raise ValueError("URL 缺少合法主机名")
    host_l = host.rstrip(".").lower()
    if host_l == "localhost" or host_l.endswith(".localhost"):
        raise ValueError("不允许访问 localhost")

    try:
        port = parts.port
    except ValueError as exc:
        raise ValueError("非法端口号") from exc
    default_port = 443 if scheme == "https" else 80
    if port is None:
        port = default_port
    if port not in (80, 443) and not (1024 <= port <= 65535):
        raise ValueError("端口仅允许 80/443 或 1024..65535")

    try:
        ips = _resolve_ip_values(host_l, port, resolver)
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("远端主机域名解析失败") from exc
    if not ips:
        raise ValueError("远端主机未解析到任何 IP")

    for ip_str in ips:
        try:
            ip_obj = ipaddress.ip_address(ip_str.split("%")[0].strip())
        except ValueError as exc:
            raise ValueError(f"解析结果不是合法 IP 地址") from exc
        if not ip_obj.is_global or ip_obj.is_private or ip_obj.is_loopback \
                or ip_obj.is_link_local or ip_obj.is_multicast \
                or ip_obj.is_reserved or ip_obj.is_unspecified:
            raise ValueError("远端地址必须解析到公网全局 IP（拒绝私网/环回/保留地址）")

    host_fmt = f"[{host_l}]" if ":" in host_l else host_l
    norm_netloc = host_fmt if port == default_port else f"{host_fmt}:{port}"
    path = parts.path or ""
    return urllib.parse.urlunsplit((scheme, norm_netloc, path, parts.query, ""))


def default_rpc_url(card_url: str) -> str:
    """按约定从 card_url 推导缺省 JSON-RPC 端点（见模块 docstring）。"""
    u = card_url.rstrip("/")
    if u.lower().endswith(CARD_SUFFIX):
        base = u[: -len(CARD_SUFFIX)]
    else:
        base = u
    return (base.rstrip("/")) + "/a2a"


class _SameHostRedirectHandler(urllib.request.HTTPRedirectHandler):
    """仅允许同一 origin（同 scheme/hostname/port）内的重定向，跨主机直接拒绝。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urllib.parse.urljoin(req.full_url, newurl)
        try:
            old_p = urllib.parse.urlsplit(req.full_url)
            new_p = urllib.parse.urlsplit(target)
            old_port = old_p.port or (443 if old_p.scheme == "https" else 80)
            new_port = new_p.port or (443 if new_p.scheme == "https" else 80)
        except ValueError as exc:
            raise ValueError("重定向地址非法") from exc
        if (new_p.scheme not in ("http", "https")
                or (new_p.hostname or "").lower() != (old_p.hostname or "").lower()
                or new_port != old_port or new_p.username is not None):
            raise ValueError("拒绝非白名单主机的重定向")
        validate_remote_url(target)
        return super().redirect_request(req, fp, code, msg, headers, target)


def _parse_response_payload(raw: bytes):
    text = raw.decode("utf-8", "replace")
    try:
        return json.loads(text)
    except Exception:
        return text


def make_default_http_post(resolver=None):
    """生成基于 urllib 的默认 http_post callable（每次发送前重新做 SSRF 校验）。"""

    def _post(method: str, url: str, headers: dict | None, body, timeout: float):
        safe_url = validate_remote_url(url, resolver=resolver)
        data = None
        if body is not None:
            if isinstance(body, (bytes, bytearray)):
                data = bytes(body)
            elif isinstance(body, str):
                data = body.encode("utf-8")
            else:
                data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            safe_url, data=data, headers=dict(headers or {}), method=str(method).upper()
        )
        opener = urllib.request.build_opener(_SameHostRedirectHandler())
        try:
            with opener.open(req, timeout=timeout) as resp:
                status = int(getattr(resp, "status", None) or resp.getcode() or 0)
                raw = resp.read(MAX_HTTP_BYTES + 1)[:MAX_HTTP_BYTES]
        except urllib.error.HTTPError as exc:
            raw = exc.read(MAX_HTTP_BYTES + 1)[:MAX_HTTP_BYTES]
            return int(exc.code), _parse_response_payload(raw)
        except Exception as exc:
            # 异常消息不回显 headers/token，仅保留有限长度的原因说明
            raise ValueError(f"远端请求失败: {_sanitize_text(str(exc), 120)}") from exc
        return status, _parse_response_payload(raw)

    return _post


# 便于外部直接引用或 monkeypatch 的模块级默认实现
_default_http_post = make_default_http_post()


def _load_items() -> list[dict]:
    try:
        raw = Path(STORE_FILE).read_text(encoding="utf-8")
        obj = json.loads(raw)
    except FileNotFoundError:
        return []
    except Exception:
        # 存储损坏时 fail-closed：不派发远端任务
        return []
    if isinstance(obj, list):
        return [x for x in obj if isinstance(x, dict)]
    if isinstance(obj, dict) and isinstance(obj.get("remotes"), list):
        return [x for x in obj["remotes"] if isinstance(x, dict)]
    return []


def _save_items(items: list[dict]) -> None:
    path = Path(STORE_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".tmp", dir=str(path.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _public_item(item: dict) -> dict:
    out = dict(item)
    out["skills"] = list(out.get("skills") or [])
    out["has_env_token"] = _has_env_token(str(out.get("token_env") or ""))
    return out


def list_remotes() -> list[dict]:
    """返回已配置远端列表（含 has_env_token 布尔标记，绝不包含 token 值）。"""
    with _LOCK:
        return [_public_item(x) for x in _load_items()]


def dispatch_enabled() -> bool:
    """是否存在已启用的远端执行体（默认 False）。"""
    with _LOCK:
        return any(bool(x.get("enabled")) for x in _load_items())


def _extract_skills_from_card(card: dict) -> list[str]:
    raw_skills = card.get("skills") if isinstance(card, dict) else None
    names: list[str] = []
    if isinstance(raw_skills, list):
        for s in raw_skills:
            if isinstance(s, dict):
                label = s.get("name") or s.get("id")
            elif isinstance(s, str):
                label = s
            else:
                label = ""
            label = str(label or "").strip()[:80]
            if label and label not in names:
                names.append(label)
            if len(names) >= MAX_SKILLS:
                break
    return names


def add_remote(payload: dict, resolver=None, http_post=None) -> dict:
    """校验并新增远端条目；``test=True`` 时先拉取 Agent Card 验证可达并提取 skills。"""
    if not isinstance(payload, dict):
        raise ValueError("参数必须是对象")
    _check_no_plain_credentials(payload)

    name = payload.get("name")
    if not isinstance(name, str):
        raise ValueError("name 必须是字符串")
    name = name.strip()
    if not (1 <= len(name) <= MAX_NAME_CHARS):
        raise ValueError("name 长度必须为 1..40 字符")

    card_url = validate_remote_url(payload.get("card_url"), resolver=resolver)
    token_env = _validate_token_env(payload.get("token_env", ""))

    skills_raw = payload.get("skills") or []
    if not isinstance(skills_raw, list):
        raise ValueError("skills 必须是字符串数组")
    if len(skills_raw) > MAX_SKILLS:
        raise ValueError(f"skills 最多 {MAX_SKILLS} 项")
    skills: list[str] = []
    for s in skills_raw:
        if not isinstance(s, str) or not s.strip():
            raise ValueError("skills 元素必须是非空字符串")
        val = s.strip()[:80]
        if val not in skills:
            skills.append(val)

    rpc_raw = payload.get("rpc_url")
    if rpc_raw:
        rpc_url = validate_remote_url(rpc_raw, resolver=resolver)
    else:
        rpc_url = default_rpc_url(card_url)

    last_status = ""
    if payload.get("test"):
        card = fetch_agent_card(
            card_url, token_env=token_env, http_post=http_post, resolver=resolver
        )
        card_skills = _extract_skills_from_card(card)
        if card_skills:
            skills = card_skills
        last_status = "ok"

    enabled = bool(payload.get("enabled", False))
    with _LOCK:
        items = _load_items()
        existing_ids = {str(x.get("id")) for x in items}
        rid = "ar_" + secrets.token_hex(4)
        while rid in existing_ids:
            rid = "ar_" + secrets.token_hex(4)
        entry = {
            "id": rid,
            "name": name,
            "card_url": card_url,
            "rpc_url": rpc_url,
            "enabled": enabled,
            "token_env": token_env,
            "skills": skills[:MAX_SKILLS],
            "added_at": float(time.time()),
            "last_status": last_status,
        }
        items.append(entry)
        _save_items(items)
    return _public_item(entry)


def remove_remote(remote_id: str) -> dict:
    """按 id 删除远端条目，不存在抛 ValueError。"""
    rid = str(remote_id or "").strip()
    with _LOCK:
        items = _load_items()
        kept = [x for x in items if x.get("id") != rid]
        if len(kept) == len(items):
            raise ValueError("远端执行体不存在")
        _save_items(kept)
    return {"ok": True, "removed": rid}


def set_remote_enabled(remote_id: str, enabled: bool) -> dict:
    """开启/关闭指定远端执行体，返回更新后的条目。"""
    rid = str(remote_id or "").strip()
    with _LOCK:
        items = _load_items()
        target = None
        for item in items:
            if item.get("id") == rid:
                item["enabled"] = bool(enabled)
                target = item
                break
        if target is None:
            raise ValueError("远端执行体不存在")
        _save_items(items)
    return _public_item(target)


def fetch_agent_card(url: str, token_env: str = "", http_post=None,
                     timeout: float = DEFAULT_TIMEOUT, resolver=None) -> dict:
    """拉取远端 Agent Card（JSON 对象）。

    http_post 可注入，签名 ``(method, url, headers, body, timeout) -> (status, obj)``；
    未注入时使用 urllib 默认实现。仅在 token_env 对应环境变量存在时附加
    ``Authorization: Bearer``，token 值只存在于请求内存中。
    """
    safe_url = validate_remote_url(url, resolver=resolver)
    safe_env = _validate_token_env(token_env)
    post = http_post if http_post is not None else make_default_http_post(resolver)
    headers = _bearer_headers(safe_env, {"Accept": "application/json"})
    status, data = post("GET", safe_url, headers, None, timeout)
    if not (200 <= int(status) < 300):
        raise ValueError(f"获取 Agent Card 失败 (HTTP {int(status)})")
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except Exception as exc:
            raise ValueError("Agent Card 响应不是合法 JSON") from exc
    if not isinstance(data, dict):
        raise ValueError("Agent Card 响应必须是 JSON 对象")
    return data


def _collect_reply_text(task_obj: dict) -> str:
    texts: list[str] = []

    def _from_parts(parts):
        if isinstance(parts, list):
            for p in parts:
                if isinstance(p, dict) and isinstance(p.get("text"), str):
                    if p["text"].strip():
                        texts.append(p["text"])

    artifacts = task_obj.get("artifacts")
    if isinstance(artifacts, list):
        for art in artifacts:
            if isinstance(art, dict):
                _from_parts(art.get("parts"))
    if not texts:
        status = task_obj.get("status")
        if isinstance(status, dict) and isinstance(status.get("message"), dict):
            _from_parts(status["message"].get("parts"))
    return _sanitize_text("\n".join(texts), MAX_REPLY_CHARS)


def send_task(remote_id: str, text: str, context_id: str = "", http_post=None) -> dict:
    """向已启用的远端执行体发送 message/send 任务并解析 Task 结果。

    返回 ``{ok, remote_id, external_task_id, state, reply}``；reply 截断至
    ≤20000 字并脱敏常见绝对路径，绝不输出 token 或内部配置字段。
    """
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT_CHARS:
        raise ValueError("任务文本 text 不能为空且不能超过 10000 字")
    rid = str(remote_id or "").strip()
    with _LOCK:
        remote = next((x for x in _load_items() if x.get("id") == rid), None)
    if remote is None:
        raise ValueError("远端执行体不存在")
    if not remote.get("enabled"):
        raise ValueError("远端执行体未启用")

    card_url = validate_remote_url(str(remote.get("card_url") or ""))
    rpc_url = str(remote.get("rpc_url") or "").strip() or default_rpc_url(card_url)
    rpc_url = validate_remote_url(rpc_url)

    message = {"role": "ROLE_USER", "parts": [{"text": text}]}
    ctx = str(context_id or "").strip()
    if ctx:
        message["contextId"] = ctx
    body = {
        "jsonrpc": "2.0",
        "id": "bc-" + secrets.token_hex(8),
        "method": "message/send",
        "params": {"message": message},
    }
    headers = _bearer_headers(
        str(remote.get("token_env") or ""),
        {"Content-Type": "application/json", "Accept": "application/json"},
    )
    post = http_post if http_post is not None else _default_http_post
    status, data = post("POST", rpc_url, headers, body, SEND_TIMEOUT)
    if not (200 <= int(status) < 300):
        raise ValueError(f"远端任务提交失败 (HTTP {int(status)})")
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except Exception as exc:
            raise ValueError("远端响应不是合法 JSON") from exc
    if not isinstance(data, dict):
        raise ValueError("远端响应格式非法")
    if data.get("error"):
        err = data.get("error")
        msg = err.get("message") if isinstance(err, dict) else str(err)
        raise ValueError("远端返回错误: " + _sanitize_text(msg, 160))

    result = data.get("result")
    if not isinstance(result, dict):
        raise ValueError("远端响应缺少 result 对象")
    task_obj = result.get("task") if isinstance(result.get("task"), dict) else result
    task_id = result.get("id") or task_obj.get("id")
    if not task_id:
        raise ValueError("远端响应缺少任务 ID")

    state = ""
    st = task_obj.get("status") if isinstance(task_obj.get("status"), dict) else None
    if st and st.get("state") is not None:
        state = str(st.get("state"))
    elif task_obj.get("state") is not None:
        state = str(task_obj.get("state"))
    state = _sanitize_text(state, 80)

    reply = _collect_reply_text(task_obj)
    with _LOCK:
        try:
            items = _load_items()
            for item in items:
                if item.get("id") == rid:
                    item["last_status"] = state
                    break
            _save_items(items)
        except Exception:
            pass

    return {
        "ok": True,
        "remote_id": rid,
        "external_task_id": str(task_id),
        "state": state,
        "reply": reply,
    }
