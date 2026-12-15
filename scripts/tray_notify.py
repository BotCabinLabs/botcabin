# -*- coding: utf-8 -*-
"""tray_notify.py —— 服务端 → 桌面壳托盘的单向通知队列(2026-12-14)。

桥(服务进程)和托盘(desktop_shell 进程)是两个进程, 不能直接调用 pystray。
这里用追加式 JSONL 做最小队列: 服务端 push, 壳轮询读取后调 icon.notify。
只用于「任务完成 / 失败 / 需要你处理」三类用户可见状态, 不记敏感内容。
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
QUEUE = ROOT / "data" / "tray_notify.jsonl"
_lock = threading.Lock()
_seen: dict[str, tuple[str, float]] = {}
_MIN_GAP = 8.0
_MAX_BYTES = 256 * 1024


def push(kind: str, title: str, message: str, task_id: str = "",
         status: str = "") -> bool:
    """追加一条托盘通知; 同一任务同一状态 8 秒内只写一次。"""
    key = task_id or title
    now = time.time()
    with _lock:
        prev = _seen.get(key)
        if prev and prev[0] == (status or kind) and now - prev[1] < _MIN_GAP:
            return False
        _seen[key] = (status or kind, now)
        try:
            QUEUE.parent.mkdir(parents=True, exist_ok=True)
            rec = {"ts": now, "kind": str(kind or "info"),
                   "title": str(title or "BotCabin")[:80],
                   "message": str(message or "")[:240],
                   "task_id": str(task_id or "")[:80],
                   "status": str(status or "")[:24]}
            with open(QUEUE, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            if QUEUE.stat().st_size > _MAX_BYTES:
                lines = QUEUE.read_text(encoding="utf-8",
                                        errors="replace").splitlines()[-200:]
                QUEUE.write_text("\n".join(lines) + "\n", encoding="utf-8")
            return True
        except Exception:
            return False
