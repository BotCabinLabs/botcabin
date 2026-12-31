# -*- coding: utf-8 -*-
"""client_events.py —— beta.4 E4/B4-26 本机控制台事件。

- 本地落 data/client_events.jsonl；远程上报复用 failure_ledger 的匿名开关，
  默认关闭；开启后只把通过 event_schema 白名单的扁平事件放进待发送队列，
  由 failure_ledger 的 HTTPS 校验/上传函数发送到官网 /api/events。
- 事件与字段必须通过 event_schema.validate_event 白名单；批量 ≤20、原始 JSON ≤16KB。
- 不保存正文/回复/路径/令牌/自定义模型原值；本地保留最近事件用于汇总。
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

import event_schema

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
EVENTS_FILE = DATA / "client_events.jsonl"
QUEUE_NAME = "client_events_queue.jsonl"
MAX_BATCH = 20
MAX_BYTES = 16 * 1024
MAX_KEEP = 5000
MAX_QUEUE = 500
_lock = threading.Lock()
_upload_lock = threading.Lock()
_worker_started = False
_worker_lock = threading.Lock()


def _queue_path() -> Path:
    return EVENTS_FILE.with_name(QUEUE_NAME)


def _remote_enabled() -> bool:
    """复用 failure_ledger 的匿名上报开关（默认关闭）。"""
    try:
        import failure_ledger
        return bool(failure_ledger.upload_enabled())
    except Exception:
        return False


def _product_version() -> str:
    try:
        import brand
        return str(brand.version() or "")[:40]
    except Exception:
        return ""


def _queue_append(events: list[dict]) -> None:
    """把已验证事件转成 Worker 白名单扁平结构，追加到待发送队列（有界）。"""
    if not events:
        return
    path = _queue_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with _lock:
            lines = []
            if path.is_file():
                lines = [ln for ln in path.read_text(
                    encoding="utf-8", errors="replace").splitlines() if ln.strip()]
            for ev in events:
                flat = {"event": ev["event"]}
                flat.update(ev.get("props") or {})
                lines.append(json.dumps(flat, ensure_ascii=False,
                                        separators=(",", ":")))
            if len(lines) > MAX_QUEUE:
                lines = lines[-MAX_QUEUE:]
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
            os.replace(str(tmp), str(path))
    except OSError:
        pass


def pending_count() -> int:
    """待远程上报的事件条数（仅本地文件读取）。"""
    path = _queue_path()
    try:
        if not path.is_file():
            return 0
        return sum(1 for ln in path.read_text(
            encoding="utf-8", errors="replace").splitlines() if ln.strip())
    except OSError:
        return 0


def clear_queue() -> bool:
    path = _queue_path()
    try:
        if path.is_file():
            path.unlink()
        return True
    except OSError:
        return False


def _j(ok: bool, **kw) -> str:
    return json.dumps(dict({"ok": ok}, **kw), ensure_ascii=False)


def _trim_if_needed() -> None:
    try:
        if EVENTS_FILE.stat().st_size <= 2 * 1024 * 1024:
            return
        lines = EVENTS_FILE.read_text(encoding="utf-8", errors="replace").splitlines()
        EVENTS_FILE.write_text("\n".join(lines[-MAX_KEEP:]) + "\n", encoding="utf-8")
    except Exception:
        pass


def record_batch(events, now: float | None = None) -> str:
    """校验并追加一批事件；返回 accepted/rejected 统计（不因单条非法失败整批）。"""
    if not isinstance(events, list):
        return _j(False, message="events 必须是数组")
    if len(events) > MAX_BATCH:
        return _j(False, message="单批最多 %d 条事件" % MAX_BATCH)
    try:
        raw_len = len(json.dumps(events, ensure_ascii=False).encode("utf-8"))
    except Exception:
        return _j(False, message="事件格式错误")
    if raw_len > MAX_BYTES:
        return _j(False, message="事件批量过大")
    now_ts = float(now if now is not None else time.time())
    accepted, rejected = [], 0
    for ev in events:
        try:
            if not isinstance(ev, dict):
                raise ValueError("event must be object")
            name = str(ev.get("event") or "").strip()
            props = ev.get("props") if isinstance(ev.get("props"), dict) else {}
            clean = event_schema.validate_event(name, props)
            accepted.append({"event": name, "props": clean, "ts": now_ts})
        except Exception:
            rejected += 1
    if accepted:
        with _lock:
            EVENTS_FILE.parent.mkdir(parents=True, exist_ok=True)
            try:
                with EVENTS_FILE.open("a", encoding="utf-8") as f:
                    for row in accepted:
                        f.write(json.dumps(row, ensure_ascii=False) + "\n")
            except Exception as e:
                return _j(False, message=str(e)[:160])
            _trim_if_needed()
        # 只有用户明确开启匿名上报后才入远程队列；未开启时零网络、零队列。
        if _remote_enabled():
            _queue_append(accepted)
    return _j(True, accepted=len(accepted), rejected=rejected)


def upload_pending(url: str | None = None, timeout: float = 5.0,
                   limit: int = MAX_BATCH) -> dict:
    """批量发送待上报语义事件；复用 failure_ledger 的 HTTPS 白名单与上传实现。"""
    with _upload_lock:
        if not _remote_enabled():
            clear_queue()
            return {"ok": False, "skipped": "disabled", "sent": 0,
                    "remaining": 0}
        path = _queue_path()
        try:
            with _lock:
                if not path.is_file():
                    return {"ok": True, "sent": 0, "remaining": 0}
                lines = [ln for ln in path.read_text(
                    encoding="utf-8", errors="replace").splitlines() if ln.strip()]
        except OSError:
            return {"ok": False, "error": "read_failed", "sent": 0,
                    "remaining": 0}
        if not lines:
            return {"ok": True, "sent": 0, "remaining": 0}
        batch_lines = lines[:max(1, min(MAX_BATCH, int(limit or MAX_BATCH)))]
        events = []
        for ln in batch_lines:
            try:
                obj = json.loads(ln)
                if not isinstance(obj, dict):
                    continue
                name = str(obj.get("event") or "").strip()
                props = {k: v for k, v in obj.items() if k != "event"}
                clean = event_schema.validate_event(name, props)
                flat = {"event": name}
                flat.update(clean)
                ver = _product_version()
                if ver and "version" not in flat:
                    flat["version"] = ver
                events.append(flat)
            except Exception:
                continue
        if not events:
            clear_queue()
            return {"ok": False, "error": "empty_batch", "sent": 0,
                    "remaining": 0}
        if not _remote_enabled():
            clear_queue()
            return {"ok": False, "skipped": "disabled", "sent": 0,
                    "remaining": 0}
        try:
            import failure_ledger
            if url:
                res = failure_ledger.post_events({"events": events}, url=url,
                                                 timeout=timeout)
            else:
                res = failure_ledger.post_events({"events": events},
                                                 timeout=timeout)
        except Exception:
            res = {"ok": False, "error": "post_failed", "sent": 0}
        if not res.get("ok"):
            return {"ok": False, "error": res.get("error") or "upload_failed",
                    "sent": 0, "remaining": pending_count()}
        if not _remote_enabled():
            clear_queue()
            return {"ok": False, "skipped": "disabled", "sent": len(events),
                    "remaining": 0}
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
                if remaining:
                    tmp = path.with_name(path.name + ".tmp")
                    tmp.write_text("\n".join(remaining) + "\n", encoding="utf-8")
                    os.replace(str(tmp), str(path))
                else:
                    try:
                        path.unlink()
                    except OSError:
                        pass
        except OSError:
            pass
        return {"ok": True, "sent": len(events), "remaining": pending_count()}


def start_upload_worker(interval: float = 300.0) -> None:
    """后台批量上报线程；默认关闭时只空转，不发任何请求。"""
    global _worker_started
    with _worker_lock:
        if _worker_started:
            return
        _worker_started = True

    def _loop():
        while True:
            time.sleep(max(30.0, float(interval)))
            try:
                if _remote_enabled():
                    upload_pending()
            except Exception:
                pass

    threading.Thread(target=_loop, daemon=True,
                     name="client-events-upload").start()


def summary(days: int = 7, now: float | None = None) -> str:
    """本地事件汇总（按事件类型计数，可按天窗口）；不返回任何原始 payload。"""
    try:
        dnum = max(1, min(90, int(days)))
    except (TypeError, ValueError):
        dnum = 7
    now_ts = float(now if now is not None else time.time())
    since = now_ts - dnum * 86400
    counts: dict[str, int] = {}
    total = 0
    try:
        if EVENTS_FILE.is_file():
            for line in EVENTS_FILE.read_text(encoding="utf-8", errors="replace").splitlines():
                try:
                    row = json.loads(line)
                except Exception:
                    continue
                if not isinstance(row, dict):
                    continue
                if float(row.get("ts") or 0) < since:
                    continue
                name = str(row.get("event") or "")
                if name not in event_schema.EVENT_FIELDS:
                    continue
                counts[name] = counts.get(name, 0) + 1
                total += 1
    except Exception:
        pass
    return _j(True, days=dnum, total=total, counts=counts,
              file=str(EVENTS_FILE.name), generated_ts=now_ts)
