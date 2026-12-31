# -*- coding: utf-8 -*-
"""failure_ledger.py —— 本地失败账本（beta.3 B3-02 第一步，2026-12-21）。

只记录白名单粗粒度字段：ts / version / agent / error_code / category /
stage / source / retryable / duration_bucket / ui_state。
绝不记录任务正文、回复、文件路径、用户名、令牌或原始错误全文。

本阶段只做本地账本 + 默认关闭的上报开关；
开启匿名上报后只批量发送白名单字段到固定 HTTPS 端点 https://botcabin.si/api/events
（禁止重定向、拒绝非公网主机、失败静默不影响主流程）。
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
LEDGER_NAME = "failure_ledger.jsonl"
QUEUE_NAME = "failure_ledger_queue.jsonl"
PREFS_NAME = "failure_ledger_prefs.json"
MAX_EVENTS = 500
MAX_QUEUE = 200
EVENTS_URL = "https://botcabin.si/api/events"
ALLOWED_EVENT_HOSTS = ("botcabin.si", "staging.botcabin.si")
MAX_UPLOAD_BODY = 16 * 1024

_CODE_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,39}$")
_AGENT_RE = re.compile(r"^[a-z0-9][a-z0-9_\-]{0,39}$")
_SAFE_RE = re.compile(r"^[A-Za-z0-9_.:\- ]{0,60}$")
_STAGES = {"detect", "send", "wait", "collect", "health", "unknown"}
_RETRYABLE = {"TIMEOUT", "NETWORK_ERROR", "UNKNOWN"}

_lock = threading.Lock()


def _safe(value, limit: int = 60) -> str:
    s = str(value or "").strip()
    if not s or len(s) > limit or not _SAFE_RE.match(s):
        return ""
    return s


def _version() -> str:
    try:
        import brand
        return _safe(brand.version(), 40)
    except Exception:
        return ""


def bucket_duration(seconds) -> str:
    try:
        s = float(seconds)
    except (TypeError, ValueError):
        return ""
    if s < 0:
        return ""
    if s < 5:
        return "<5s"
    if s < 30:
        return "<30s"
    if s < 120:
        return "<2m"
    if s < 600:
        return "<10m"
    return ">=10m"


def _ledger_path(data_dir=None) -> Path:
    base = Path(data_dir) if data_dir is not None else DATA
    return base / LEDGER_NAME


def _prefs_path(data_dir=None) -> Path:
    base = Path(data_dir) if data_dir is not None else DATA
    return base / PREFS_NAME


def _queue_path(data_dir=None) -> Path:
    base = Path(data_dir) if data_dir is not None else DATA
    return base / QUEUE_NAME


def _event_from_rec(rec: dict) -> dict:
    """从本地账本记录提取可上报的白名单事件（不含精确 ts/任何原文）。"""
    return {
        "event": "task_failure",
        "version": rec.get("version") or "",
        "agent": rec.get("agent") or "",
        "error_code": rec.get("error_code") or "UNKNOWN",
        "category": rec.get("category") or "",
        "stage": rec.get("stage") or "unknown",
        "source": rec.get("source") or "",
        "retryable": bool(rec.get("retryable")),
        "duration_bucket": rec.get("duration_bucket") or "",
        "ui_state": rec.get("ui_state") or "",
    }


def _write_lines_atomic(path: Path, lines: list[str]) -> None:
    """队列文件原子写（调用方持 _lock）：避免并发读看到半截文件。"""
    tmp = path.with_name(path.name + ".tmp")
    if lines:
        tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
        os.replace(str(tmp), str(path))
    else:
        try:
            if tmp.is_file():
                tmp.unlink()
        except OSError:
            pass
        if path.is_file():
            path.unlink()


def _queue_append(rec: dict, data_dir=None) -> None:
    path = _queue_path(data_dir)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with _lock:
            lines = []
            if path.is_file():
                lines = [ln for ln in path.read_text(
                    encoding="utf-8", errors="replace").splitlines()
                    if ln.strip()]
            lines.append(json.dumps(_event_from_rec(rec), ensure_ascii=False))
            if len(lines) > MAX_QUEUE:
                lines = lines[-MAX_QUEUE:]
            _write_lines_atomic(path, lines)
    except OSError:
        pass


def clear_queue(data_dir=None) -> bool:
    path = _queue_path(data_dir)
    try:
        with _lock:
            if path.is_file():
                path.unlink()
        return True
    except OSError:
        return False


def pending_count(data_dir=None) -> int:
    path = _queue_path(data_dir)
    try:
        if not path.is_file():
            return 0
        return sum(1 for ln in path.read_text(
            encoding="utf-8", errors="replace").splitlines() if ln.strip())
    except OSError:
        return 0


def _resolve_public_host(host: str) -> list[str]:
    infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    return [sa[0] for _, _, _, _, sa in infos]


def validate_events_url(url: str) -> str:
    """仅允许 https + 白名单公网主机；拒绝 localhost/环回/私有/保留地址。"""
    parts = urlsplit(str(url or ""))
    if parts.scheme != "https" or not parts.hostname:
        raise ValueError("events url must be https")
    host = parts.hostname.lower().rstrip(".")
    if host not in ALLOWED_EVENT_HOSTS:
        raise ValueError("events host not allowlisted")
    if host == "localhost" or host.endswith(".localhost") or host.endswith(".local"):
        raise ValueError("private events host rejected")
    ips = _resolve_public_host(host)
    if not ips:
        raise OSError("events host resolve empty")
    for raw in ips:
        try:
            ip = ipaddress.ip_address(raw)
        except ValueError:
            raise ValueError("bad resolved ip")
        if not ip.is_global:
            raise OSError("non-public events host ip rejected")
    return parts.geturl()


def _normalize(agent: str, err, *, stage: str, source: str,
               retryable, seconds, ui_state: str) -> dict:
    if isinstance(err, dict):
        code = str(err.get("code") or "UNKNOWN").strip().upper()
        category = _safe(err.get("category"), 20)
    else:
        code, category = "UNKNOWN", ""
        if err:
            try:
                import agent_errors
                c = agent_errors.classify(str(err))
                code = str(c.get("code") or "UNKNOWN").strip().upper()
                category = _safe(c.get("category"), 20)
            except Exception:
                pass
    if not _CODE_RE.match(code):
        code = "UNKNOWN"
    a = str(agent or "").strip().lower()
    if not _AGENT_RE.match(a):
        a = ""
    st = str(stage or "unknown").strip().lower()
    if st not in _STAGES:
        st = "unknown"
    if retryable is None:
        retryable = code in _RETRYABLE
    return {
        "ts": round(time.time(), 3),
        "version": _version(),
        "agent": a,
        "error_code": code,
        "category": category,
        "stage": st,
        "source": _safe(source, 30),
        "retryable": bool(retryable),
        "duration_bucket": bucket_duration(seconds),
        "ui_state": _safe(ui_state, 30),
    }


def record_failure(agent: str, err=None, *, stage: str = "unknown",
                   source: str = "", retryable=None, seconds=None,
                   ui_state: str = "", data_dir=None) -> dict | None:
    """追加一条脱敏失败记录（白名单字段；不存在的字段一律丢弃）。"""
    rec = _normalize(agent, err, stage=stage, source=source,
                     retryable=retryable, seconds=seconds, ui_state=ui_state)
    path = _ledger_path(data_dir)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with _lock:
            lines = []
            if path.is_file():
                lines = [ln for ln in path.read_text(
                    encoding="utf-8", errors="replace").splitlines() if ln.strip()]
            lines.append(json.dumps(rec, ensure_ascii=False))
            if len(lines) > MAX_EVENTS:
                lines = lines[-MAX_EVENTS:]
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError:
        return None
    try:
        if upload_enabled(data_dir=data_dir):
            _queue_append(rec, data_dir=data_dir)
    except Exception:
        pass
    return rec


def read_recent(limit: int = 20, data_dir=None) -> list:
    """最近 N 条记录（只含白名单字段）；坏行跳过。"""
    path = _ledger_path(data_dir)
    if not path.is_file():
        return []
    try:
        raw = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    out = []
    for ln in raw[-max(1, int(limit)):]:
        try:
            obj = json.loads(ln)
        except Exception:
            continue
        if isinstance(obj, dict):
            out.append(obj)
    return out


def summary(data_dir=None, limit: int = 5) -> dict:
    """聚合摘要（只返回计数，不带任何原文字段）。"""
    rows = read_recent(MAX_EVENTS, data_dir=data_dir)
    codes: dict = {}
    agents: dict = {}
    stages: dict = {}
    for r in rows:
        code = str(r.get("error_code") or "UNKNOWN")
        agent = str(r.get("agent") or "")
        stage = str(r.get("stage") or "unknown")
        codes[code] = codes.get(code, 0) + 1
        if agent:
            agents[agent] = agents.get(agent, 0) + 1
        stages[stage] = stages.get(stage, 0) + 1
    top_codes = sorted(codes.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]
    top_agents = sorted(agents.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]
    return {
        "total": len(rows),
        "pending_upload": pending_count(data_dir=data_dir),
        "top_codes": [{"code": c, "count": n} for c, n in top_codes],
        "top_agents": [{"agent": a, "count": n} for a, n in top_agents],
        "stages": stages,
        "upload_enabled": upload_enabled(data_dir=data_dir),
    }


def clear(data_dir=None) -> bool:
    """清空本地失败账本（用户主动操作时使用）。"""
    path = _ledger_path(data_dir)
    try:
        with _lock:
            if path.is_file():
                path.unlink()
        return True
    except OSError:
        return False


CONSENT_VERSION = 1
CONSENT_CHOICES = ("granted", "declined")


def _read_prefs(data_dir=None) -> dict:
    path = _prefs_path(data_dir)
    try:
        if not path.is_file():
            return {}
        d = json.loads(path.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def upload_enabled(data_dir=None) -> bool:
    """匿名上报开关，默认 False；需用户显式同意（legacy true 视为已同意）。"""
    d = _read_prefs(data_dir)
    if not d:
        return False
    if str(d.get("consent") or "") == "declined":
        return False
    return bool(d.get("anonymous_upload") is True)


def consent_state(data_dir=None) -> dict:
    """首次启动匿名统计同意状态：required=还没做过明确选择。"""
    d = _read_prefs(data_dir)
    upload = bool(d.get("anonymous_upload") is True)
    consent = str(d.get("consent") or "").strip().lower()
    if consent not in CONSENT_CHOICES:
        # beta.4 之前没有 consent 字段：已显式开启过 true 的视为已同意，
        # 其余（默认 false/没文件）需要在首次启动时明确询问一次。
        consent = "granted" if upload else ""
    ver = 0
    try:
        ver = int(d.get("consent_version") or 0)
    except (TypeError, ValueError):
        ver = 0
    return {
        "ok": True,
        "required": consent == "" or (ver > 0 and ver < CONSENT_VERSION),
        "choice": consent,
        "consent_version": CONSENT_VERSION,
        "upload_enabled": bool(consent == "granted" and upload),
    }


def set_consent(choice, data_dir=None) -> bool:
    """记录首次启动的显式选择 accept/decline；同步实际上报开关。"""
    c = str(choice or "").strip().lower()
    if c in ("accept", "accepted", "agree", "granted", "yes", "true", "on"):
        granted = True
        consent = "granted"
    elif c in ("decline", "declined", "reject", "no", "false", "off"):
        granted = False
        consent = "declined"
    else:
        return False
    path = _prefs_path(data_dir)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "anonymous_upload": granted,
            "consent": consent,
            "consent_version": CONSENT_VERSION,
            "updated_ts": round(time.time(), 3),
        }, ensure_ascii=False, indent=1), encoding="utf-8")
        if not granted:
            clear_queue(data_dir=data_dir)
        return True
    except OSError:
        return False


def set_upload_enabled(enabled: bool, data_dir=None) -> bool:
    """设置页手动切换开关：同样视为一次明确选择并记录 consent。"""
    return set_consent("accept" if enabled else "decline", data_dir=data_dir)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "redirect blocked",
                                     headers, fp)


def post_events(payload: dict, url: str = EVENTS_URL, timeout: float = 5.0) -> dict:
    """发送一批白名单事件；不跟随重定向，失败不抛出到主流程。"""
    try:
        raw = json.dumps(payload, ensure_ascii=False,
                         separators=(",", ":")).encode("utf-8")
        if len(raw) > MAX_UPLOAD_BODY:
            return {"ok": False, "error": "body_too_large", "sent": 0}
        safe_url = validate_events_url(url)
        req = urllib.request.Request(
            safe_url, data=raw, method="POST",
            headers={"Content-Type": "application/json",
                     "User-Agent": "BotCabin-failure-ledger/1"})
        opener = urllib.request.build_opener(_NoRedirect())
        with opener.open(req, timeout=float(timeout)) as resp:
            status = int(getattr(resp, "status", 200) or 200)
            try:
                resp.read(2048)
            except Exception:
                pass
            if 200 <= status < 300:
                return {"ok": True, "status": status, "sent": len(payload.get("events") or [])}
            return {"ok": False, "status": status, "error": "http_%s" % status, "sent": 0}
    except Exception as e:
        return {"ok": False, "error": type(e).__name__, "sent": 0}


_upload_lock = threading.Lock()


def upload_pending(data_dir=None, url: str = EVENTS_URL,
                   timeout: float = 5.0, limit: int = 20) -> dict:
    """批量发送待上报队列；串行化上传，成功仅移除仍存在的已发送行。"""
    # 串行化 worker/手动 flush，避免同一快照被重复 POST 或并发写丢事件
    with _upload_lock:
        if not upload_enabled(data_dir=data_dir):
            clear_queue(data_dir=data_dir)
            return {"ok": False, "skipped": "disabled", "sent": 0,
                    "remaining": pending_count(data_dir=data_dir)}
        path = _queue_path(data_dir)
        try:
            with _lock:
                if not path.is_file():
                    return {"ok": True, "sent": 0, "remaining": 0}
                lines = [ln for ln in path.read_text(
                    encoding="utf-8", errors="replace").splitlines()
                    if ln.strip()]
        except OSError:
            return {"ok": False, "error": "read_failed", "sent": 0, "remaining": 0}
        if not lines:
            return {"ok": True, "sent": 0, "remaining": 0}
        batch_lines = lines[:max(1, int(limit))]
        events = []
        for ln in batch_lines:
            try:
                obj = json.loads(ln)
                if isinstance(obj, dict):
                    events.append(obj)
            except Exception:
                continue
        if not events:
            clear_queue(data_dir=data_dir)
            return {"ok": False, "error": "empty_batch", "sent": 0, "remaining": 0}
        # 发请求前再检查一次开关（避免网络调用期间被关闭仍外发）
        if not upload_enabled(data_dir=data_dir):
            clear_queue(data_dir=data_dir)
            return {"ok": False, "skipped": "disabled", "sent": 0,
                    "remaining": 0}
        res = post_events({"events": events}, url=url, timeout=timeout)
        if not res.get("ok"):
            return {"ok": False, "error": res.get("error") or "upload_failed",
                    "sent": 0, "remaining": pending_count(data_dir=data_dir)}
        if not upload_enabled(data_dir=data_dir):
            clear_queue(data_dir=data_dir)
            return {"ok": False, "skipped": "disabled", "sent": len(events),
                    "remaining": 0}
        # 发送期间可能又追加了新事件：加锁重读，只移除仍在前缀的已发送行
        try:
            with _lock:
                current = []
                if path.is_file():
                    current = [ln for ln in path.read_text(
                        encoding="utf-8", errors="replace").splitlines()
                        if ln.strip()]
                if current[:len(batch_lines)] == batch_lines:
                    remaining = current[len(batch_lines):]
                else:
                    remaining = list(current)
                    for b in batch_lines:
                        try:
                            remaining.remove(b)
                        except ValueError:
                            pass
                _write_lines_atomic(path, remaining)
        except OSError:
            pass
        return {"ok": True, "sent": len(events),
                "remaining": pending_count(data_dir=data_dir)}


_upload_worker_started = False
_upload_worker_lock = threading.Lock()


def start_upload_worker(interval: float = 300.0) -> None:
    """后台批量上报进程内线程（默认关闭时只空转，不发任何网络请求）。"""
    global _upload_worker_started
    with _upload_worker_lock:
        if _upload_worker_started:
            return
        _upload_worker_started = True

    def _loop():
        while True:
            time.sleep(max(30.0, float(interval)))
            try:
                if upload_enabled():
                    upload_pending()
            except Exception:
                pass

    threading.Thread(target=_loop, daemon=True,
                     name="failure-ledger-upload").start()
