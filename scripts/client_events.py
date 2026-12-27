# -*- coding: utf-8 -*-
"""client_events.py —— beta.4 E4/B4-26 本机控制台事件（最小实现）。

- 只落本机 data/client_events.jsonl；默认不上传（复用 failure_ledger 远程开关语义，本模块不发网络）。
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
MAX_BATCH = 20
MAX_BYTES = 16 * 1024
MAX_KEEP = 5000
_lock = threading.Lock()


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
    return _j(True, accepted=len(accepted), rejected=rejected)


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
