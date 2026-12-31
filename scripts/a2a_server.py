# -*- coding: utf-8 -*-
"""Optional A2A v1.0 (HTTP+JSON simplified binding) server adapter (experimental).

Pure logic module: never binds/listens on a socket by itself. The local HTTP
Handler in configure_token.py delegates /a2a RPC and Agent Card requests here.

Safety defaults:
  - Disabled by default; remote task submission disabled by default.
  - Agent Card is public and sanitized (no local paths, CDP ports or models).
  - Every RPC requires a Bearer token (or X-A2A-Token) mapped to a registered
    remote_gateway principal; loopback is NOT exempt from token auth.
  - Sliding-window rate limit and metadata-only audit via remote_gateway.
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_SCRIPTS_DIR = str(ROOT / "scripts")
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

import remote_gateway  # noqa: E402

PREFS_FILE = ROOT / "data" / "a2a_server.json"
DEFAULT_PREFS = {"enabled": False, "allow_submit": False}
_LIMITER = remote_gateway.SlidingWindowLimiter()

MAX_TEXT_CHARS = 10000
MAX_REPLY_CHARS = 20000

_WIN_PATH_RE = re.compile(r"(?i)\b[a-z]:\\[^\s\"'<>|*?]+")
_UNC_PATH_RE = re.compile(r"\\\\[^\s\"'<>|*?]+")
_UNIX_HOME_RE = re.compile(r"(?<![\w/])/(?:Users|home|root|tmp|var)/[^\s\"'<>|*?]+")

_STATE_MAP = {
    "pending": "TASK_STATE_WORKING",
    "queued": "TASK_STATE_WORKING",
    "dispatching": "TASK_STATE_WORKING",
    "running": "TASK_STATE_WORKING",
    "confirm": "TASK_STATE_INPUT_REQUIRED",
    "awaiting_input": "TASK_STATE_INPUT_REQUIRED",
    "paused": "TASK_STATE_INPUT_REQUIRED",
    "done": "TASK_STATE_COMPLETED",
    "failed": "TASK_STATE_FAILED",
    "cancelled": "TASK_STATE_CANCELED",
    "canceled": "TASK_STATE_CANCELED",
}

_METHOD_ALIASES = {
    "getextendedagentcard": "GetExtendedAgentCard",
    "agent/getextendedagentcard": "GetExtendedAgentCard",
    "sendmessage": "SendMessage",
    "message/send": "SendMessage",
    "gettask": "GetTask",
    "tasks/get": "GetTask",
    "listtasks": "ListTasks",
    "tasks/list": "ListTasks",
    "canceltask": "CancelTask",
    "tasks/cancel": "CancelTask",
}


def _prefs_path() -> Path:
    return Path(PREFS_FILE)


def _atomic_write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp",
                                    dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(tmp_name, path)
    except Exception:
        try:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
        except OSError:
            pass
        raise


def get_prefs() -> dict:
    """Read local prefs; missing/corrupt/invalid payload fails closed."""
    try:
        p = _prefs_path()
        if not p.is_file():
            return dict(DEFAULT_PREFS)
        raw = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return dict(DEFAULT_PREFS)
        enabled = raw.get("enabled", False)
        allow_submit = raw.get("allow_submit", False)
        if not isinstance(enabled, bool) or not isinstance(allow_submit, bool):
            return dict(DEFAULT_PREFS)
        return {"enabled": enabled, "allow_submit": allow_submit and enabled}
    except Exception:
        return dict(DEFAULT_PREFS)


def save_prefs(payload: dict) -> dict:
    """Validate and atomically persist enabled / allow_submit booleans."""
    if not isinstance(payload, dict):
        raise ValueError("prefs payload must be an object")
    for key in ("enabled", "allow_submit"):
        if key in payload and not isinstance(payload[key], bool):
            raise ValueError("%s must be a boolean" % key)
    current = get_prefs()
    enabled = payload["enabled"] if "enabled" in payload else current["enabled"]
    allow_submit = (payload["allow_submit"] if "allow_submit" in payload
                    else current["allow_submit"])
    if allow_submit and not enabled:
        raise ValueError("allow_submit requires enabled=True")
    out = {"enabled": bool(enabled), "allow_submit": bool(allow_submit)}
    _atomic_write_json(_prefs_path(), out)
    return dict(out)


def _read_version() -> str:
    try:
        text = (ROOT / "SKILL.md").read_text(encoding="utf-8-sig")
        head = text[:2000]
        m = re.search(r"(?m)^version:\s*([0-9A-Za-z.\-]+)\s*$", head)
        if m:
            return m.group(1)
    except Exception:
        pass
    return "1.0.0-beta.5"


def build_agent_card(base_url: str = "") -> dict:
    url = str(base_url or "").strip() or "/a2a"
    return {
        "name": "BotCabin",
        "description": "BotCabin local task adapter exposing text tasks over A2A "
                       "v1.0. Disabled by default; requires explicit user opt-in "
                       "and Bearer token authorization.",
        "url": url,
        "version": _read_version(),
        "protocolVersion": "1.0",
        "capabilities": {
            "streaming": False,
            "pushNotifications": False,
            "stateTransitionHistory": True,
        },
        "defaultInputModes": ["text/plain"],
        "defaultOutputModes": ["text/plain"],
        "skills": [
            {
                "id": "local_task_dispatch",
                "name": "本机任务派发",
                "description": "经用户配置的本机执行体处理文本任务（需显式开启与令牌授权）",
                "tags": ["dispatch", "local"],
            }
        ],
        "securitySchemes": {
            "bearerAuth": {
                "type": "http",
                "scheme": "bearer",
                "bearerFormat": "opaque-token",
            }
        },
        "security": [{"bearerAuth": []}],
    }


def map_task_state(status: str, phase: str = "") -> str:
    s = str(status or "").strip().lower()
    if not s and phase:
        s = str(phase).strip().lower()
    return _STATE_MAP.get(s, "TASK_STATE_UNSPECIFIED")


def _sanitize_text(value, limit: int = MAX_REPLY_CHARS) -> str:
    text = str(value or "")
    text = _WIN_PATH_RE.sub("[redacted-path]", text)
    text = _UNC_PATH_RE.sub("[redacted-path]", text)
    text = _UNIX_HOME_RE.sub("[redacted-path]", text)
    return text[:limit]


def task_to_a2a(task: dict) -> dict:
    t = task if isinstance(task, dict) else {}
    tid = str(t.get("task_id") or t.get("id") or "")[:120]
    state = map_task_state(str(t.get("status") or ""), str(t.get("phase") or ""))
    reply = t.get("last_reply")
    if not isinstance(reply, str) or not reply:
        reply = t.get("reply") if isinstance(t.get("reply"), str) else ""
    reply_text = _sanitize_text(reply, MAX_REPLY_CHARS) if reply else ""
    status = {"state": state}
    if reply_text and state in ("TASK_STATE_COMPLETED", "TASK_STATE_INPUT_REQUIRED"):
        status["message"] = {"parts": [{"text": reply_text[:2000]}]}
    elif state == "TASK_STATE_FAILED":
        status["message"] = {"parts": [{"text": "Task failed."}]}
    artifacts = []
    if reply_text:
        artifacts.append({
            "artifactId": ("artifact-%s" % tid) if tid else "artifact-reply",
            "parts": [{"text": reply_text}],
        })
    try:
        turns = int(t.get("turns") or 0)
    except (TypeError, ValueError):
        turns = 0
    agent_name = str(t.get("agent") or t.get("active_agent") or "")[:80]
    out = {
        "id": tid,
        "status": status,
        "artifacts": artifacts,
        "metadata": {"agent": agent_name, "turns": max(0, turns)},
    }
    ctx = t.get("contextId") or t.get("context_id")
    if isinstance(ctx, str) and ctx:
        out["contextId"] = ctx[:120]
    return out


def _header(headers: dict, name: str) -> str:
    if not isinstance(headers, dict):
        try:
            headers = dict(headers or {})
        except Exception:
            return ""
    target = name.lower()
    for k, v in headers.items():
        if str(k).lower() == target:
            return str(v or "").strip()
    return ""


def authenticate_bearer(headers: dict):
    """Resolve a Principal from Authorization: Bearer or X-A2A-Token.

    Loopback requests are NOT special-cased: a valid >=24-char token and a
    registered principal hash match are always required.
    """
    try:
        token = ""
        auth = _header(headers, "Authorization")
        if auth:
            parts = auth.split(None, 1)
            if len(parts) == 2 and parts[0].lower() == "bearer":
                token = parts[1].strip()
        if not token:
            token = _header(headers, "X-A2A-Token")
        if len(token) < 24:
            return None
        cfg = remote_gateway.read_config()
        principals = remote_gateway.load_principals(cfg)
        return remote_gateway.authenticate(token, principals)
    except Exception:
        return None


def _audit(event: str, principal=None, scope: str | None = None,
           task_id: str | None = None, task_chars: int | None = None) -> None:
    try:
        remote_gateway.audit(event, principal=principal, scope=scope,
                             task_id=task_id, task_chars=task_chars)
    except Exception:
        pass


def _rate_check(principal) -> tuple[int, dict] | None:
    try:
        ok, retry = _LIMITER.check(principal.name)
    except Exception:
        return None
    if not ok:
        _audit("a2a_rate_limited", principal=principal)
        return 429, {"error": "rate limit exceeded", "message": "rate limit exceeded",
                     "retryAfter": int(retry or 1), "code": 429}
    return None


def _task_created_key(t: dict) -> float:
    for key in ("created_ts", "created", "create_ts", "updated_ts"):
        try:
            if t.get(key) is not None:
                return float(t.get(key))
        except (TypeError, ValueError):
            continue
    return 0.0


def _extract_text(params: dict) -> str:
    msg = params.get("message")
    if isinstance(msg, dict):
        parts = msg.get("parts")
        if isinstance(parts, list):
            for part in parts:
                if isinstance(part, dict) and isinstance(part.get("text"), str):
                    if part["text"].strip():
                        return part["text"].strip()
    text = params.get("text")
    if isinstance(text, str):
        return text.strip()
    return ""


class _RpcFault(Exception):
    def __init__(self, http_status: int, message: str, rpc_code: int | None = None):
        super().__init__(message)
        self.http_status = int(http_status)
        self.message = str(message)
        self.rpc_code = rpc_code if rpc_code is not None else _rpc_code_for(http_status)


def _rpc_code_for(http_status: int) -> int:
    return {
        400: -32602,
        401: -32001,
        403: -32030,
        404: -32004,
        429: remote_gateway.ERROR_RATE_LIMITED,
    }.get(int(http_status), -32603)


def _get_task_or_404(task_id: str) -> dict:
    import task_state
    t = task_state.get_task(task_id)
    if not isinstance(t, dict) or not t:
        raise _RpcFault(404, "task not found")
    return t


def _handle_send_message(params: dict, principal) -> dict:
    prefs = get_prefs()
    if not prefs.get("enabled"):
        _audit("a2a_submit_disabled", principal=principal, scope="submit")
        raise _RpcFault(403, "A2A server is disabled")
    if not prefs.get("allow_submit"):
        _audit("a2a_submit_disabled", principal=principal, scope="submit")
        raise _RpcFault(403, "A2A task submission is disabled")
    if not principal.has_scope("submit"):
        _audit("a2a_scope_denied", principal=principal, scope="submit")
        raise _RpcFault(403, "missing submit scope")

    text = _extract_text(params)
    if not text:
        raise _RpcFault(400, "message text is required")
    if len(text) > MAX_TEXT_CHARS:
        raise _RpcFault(400, "message text exceeds %d characters" % MAX_TEXT_CHARS)

    try:
        remote_gateway.check_remote_submit(text)
    except Exception as exc:
        _audit("a2a_gate_denied", principal=principal, scope="submit", task_chars=len(text))
        reason = str(exc).strip()[:160] or "remote task rejected by safety gate"
        raise _RpcFault(403, reason)

    rl = _rate_check(principal)
    if rl is not None:
        raise _RpcFault(rl[0], rl[1].get("error", "rate limit exceeded"))

    dispatch_payload = {
        "text": text,
        "agent": str(params.get("agent") or "").strip(),
    }
    model = params.get("model")
    if model:
        dispatch_payload["model"] = str(model).strip()

    import m2_api
    raw = m2_api.dispatch(dispatch_payload)
    if isinstance(raw, str):
        try:
            res = json.loads(raw)
        except Exception:
            res = {}
    elif isinstance(raw, dict):
        res = raw
    else:
        res = {}

    tid = str(res.get("task_id") or res.get("id") or "") if isinstance(res, dict) else ""
    if not tid:
        msg = str(res.get("message") or "dispatch rejected")[:160] if isinstance(res, dict) else "dispatch rejected"
        _audit("a2a_dispatch_failed", principal=principal, scope="submit", task_chars=len(text))
        raise _RpcFault(400, msg)

    _audit("a2a_submit", principal=principal, scope="submit", task_id=tid, task_chars=len(text))
    import task_state
    t = task_state.get_task(tid)
    if not isinstance(t, dict) or not t:
        t = {"task_id": tid, "status": res.get("status") or "pending",
             "agent": dispatch_payload["agent"], "turns": 1}
    return task_to_a2a(t)


def _handle_get_task(params: dict, principal) -> dict:
    if not principal.has_scope("read"):
        _audit("a2a_scope_denied", principal=principal, scope="read")
        raise _RpcFault(403, "missing read scope")
    tid = str(params.get("id") or "").strip()
    if not tid:
        raise _RpcFault(400, "task id is required")
    t = _get_task_or_404(tid)
    _audit("a2a_get_task", principal=principal, scope="read", task_id=tid)
    return task_to_a2a(t)


def _handle_list_tasks(params: dict, principal) -> dict:
    if not principal.has_scope("read"):
        _audit("a2a_scope_denied", principal=principal, scope="read")
        raise _RpcFault(403, "missing read scope")
    try:
        page_size = int(params.get("pageSize") or 20)
    except (TypeError, ValueError):
        page_size = 20
    if page_size <= 0:
        page_size = 20
    page_size = min(page_size, 50)
    try:
        offset = int(params.get("pageToken") or 0)
    except (TypeError, ValueError):
        offset = 0
    offset = max(0, offset)

    import task_state
    items = [t for t in task_state.tasks_snapshot() if isinstance(t, dict)]
    items.sort(key=_task_created_key, reverse=True)
    page = items[offset:offset + page_size]
    next_offset = offset + page_size
    next_token = str(next_offset) if next_offset < len(items) else ""
    _audit("a2a_list_tasks", principal=principal, scope="read")
    return {
        "tasks": [task_to_a2a(t) for t in page],
        "nextPageToken": next_token,
    }


def _handle_cancel_task(params: dict, principal) -> dict:
    prefs = get_prefs()
    if not prefs.get("enabled"):
        raise _RpcFault(403, "A2A server is disabled")
    if not principal.has_scope("submit"):
        _audit("a2a_scope_denied", principal=principal, scope="submit")
        raise _RpcFault(403, "missing submit scope")
    tid = str(params.get("id") or "").strip()
    if not tid:
        raise _RpcFault(400, "task id is required")
    _get_task_or_404(tid)
    import agent_router
    agent_router.stop_task(tid)
    _audit("a2a_cancel_task", principal=principal, scope="submit", task_id=tid)
    t = _get_task_or_404(tid)
    return task_to_a2a(t)


def handle_get_agent_card(headers: dict, base_url: str = "") -> tuple[int, dict]:
    return 200, build_agent_card(base_url)


def handle_rpc(payload: dict, headers: dict) -> tuple[int, dict]:
    is_jsonrpc = isinstance(payload, dict) and payload.get("jsonrpc") == "2.0" and "method" in payload
    rid = payload.get("id") if isinstance(payload, dict) else None
    if not isinstance(payload, dict):
        body = ({"jsonrpc": "2.0", "id": None,
                 "error": {"code": -32600, "message": "invalid request"}} if is_jsonrpc
                else {"error": "invalid request", "code": 400, "message": "invalid request"})
        return 400, body

    def _ok(result: dict) -> tuple[int, dict]:
        if is_jsonrpc:
            return 200, {"jsonrpc": "2.0", "id": rid, "result": result}
        return 200, result

    def _err(fault: _RpcFault) -> tuple[int, dict]:
        if is_jsonrpc:
            return fault.http_status, {
                "jsonrpc": "2.0", "id": rid,
                "error": {"code": fault.rpc_code, "message": fault.message},
            }
        return fault.http_status, {
            "error": fault.message, "message": fault.message, "code": fault.http_status,
        }

    try:
        method_raw = str(payload.get("method") or "").strip()
        canonical = _METHOD_ALIASES.get(method_raw.lower())
        if canonical is None:
            raise _RpcFault(400, "unsupported A2A method: %s" % method_raw[:60], -32601)
        params = payload.get("params")
        if not isinstance(params, dict):
            params = {}

        principal = authenticate_bearer(headers)
        if principal is None:
            _audit("a2a_auth_failed", principal=None)
            raise _RpcFault(401, "unauthorized: valid Bearer token required")

        if canonical == "GetExtendedAgentCard":
            rl = _rate_check(principal)
            if rl is not None:
                raise _RpcFault(rl[0], rl[1]["error"])
            return _ok(build_agent_card())
        if canonical == "SendMessage":
            return _ok(_handle_send_message(params, principal))
        if canonical == "GetTask":
            rl = _rate_check(principal)
            if rl is not None:
                raise _RpcFault(rl[0], rl[1]["error"])
            return _ok(_handle_get_task(params, principal))
        if canonical == "ListTasks":
            rl = _rate_check(principal)
            if rl is not None:
                raise _RpcFault(rl[0], rl[1]["error"])
            return _ok(_handle_list_tasks(params, principal))
        if canonical == "CancelTask":
            rl = _rate_check(principal)
            if rl is not None:
                raise _RpcFault(rl[0], rl[1]["error"])
            return _ok(_handle_cancel_task(params, principal))
        raise _RpcFault(400, "unsupported A2A method", -32601)
    except _RpcFault as fault:
        return _err(fault)
    except Exception:
        # Never leak stack traces, tokens or raw task text to callers.
        _audit("a2a_internal_error")
        return _err(_RpcFault(500, "internal A2A adapter error", -32603))
