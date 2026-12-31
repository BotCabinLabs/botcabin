# -*- coding: utf-8 -*-
"""tray_notify.py —— 服务端 → 桌面壳托盘的单向通知队列(2026-12-14)。

桥(服务进程)和托盘(desktop_shell 进程)是两个进程, 不能直接调用 pystray。
这里用追加式 JSONL 做最小队列: 服务端 push, 壳轮询读取后调 icon.notify。
只用于「任务完成 / 失败 / 需要你处理」三类用户可见状态, 不记敏感内容。

通知卫生(2026-12-26, 实测 592 条历史通知泄漏任务正文与本机路径后收紧):
  · push() 统一做消息脱敏: 折叠换行、抹掉本机文件系统路径、截断;
  · 同一任务同一状态 10 分钟内不重复打扰;
  · 全局每小时最多 20 条, 超出丢弃 —— 上游连续失败不再刷屏。
"""
from __future__ import annotations

import json
import re
import threading
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
QUEUE = ROOT / "data" / "tray_notify.jsonl"
_lock = threading.Lock()
_seen: dict[str, tuple[str, float]] = {}
_KEY_GAP = 600.0
_HOURLY_CAP = 20
_hour_window: list = [None, 0.0, 0]  # [queue_path, window_start, count]
_MAX_BYTES = 256 * 1024
_MAX_KEEP = 200
_QUEUE_TTL_S = 24 * 3600.0  # 托盘队列只是待展示队列，过期旧通知不留存/不重放

# Windows 盘符路径(含正/反斜杠) / UNC / 深层 URL path 一律抹掉(通知气泡不承载路径)
_PATH_RE = re.compile(
    r"[A-Za-z]:[\\/][^\s]*|\\\\[^\s]*|(?:[\w.\-]+/){2,}[\w.\-]+"
)


def sanitize_message(msg: str, limit: int = 100) -> str:
    """通知气泡文案脱敏: 抹路径、折叠空白、截断。对调用方透明, push 内统一执行。"""
    s = _PATH_RE.sub("…", str(msg or ""))
    s = " ".join(str(s).split())
    s = s.strip()
    if len(s) > limit:
        s = s[:limit - 1] + "…"
    return s


def _record_key(rec: dict) -> tuple:
    try:
        ts = float(rec.get("ts") or 0.0)
    except (TypeError, ValueError):
        ts = 0.0
    return (ts, str(rec.get("id") or ""))


def _prune_lines(lines: list[str], now: float) -> list[str]:
    """去掉过期/损坏行，只保留最近 _MAX_KEEP 条；保持追加顺序。"""
    cutoff = now - _QUEUE_TTL_S
    kept: list[tuple[float, str]] = []
    for line in lines:
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except Exception:
            continue
        if not isinstance(rec, dict):
            continue
        try:
            ts = float(rec.get("ts") or 0.0)
        except (TypeError, ValueError):
            ts = 0.0
        if ts < cutoff:
            continue
        kept.append((ts, line))
    kept.sort(key=lambda x: x[0])
    return [ln for _, ln in kept[-_MAX_KEEP:]]


def prune_stale(now: float | None = None) -> int:
    """清理过期旧通知；返回清理前后行数差。桥启动/推送时调用。"""
    now_ts = float(now if now is not None else time.time())
    with _lock:
        try:
            if not QUEUE.is_file():
                return 0
            lines = QUEUE.read_text(encoding="utf-8",
                                    errors="replace").splitlines()
            kept = _prune_lines(lines, now_ts)
            if kept == [ln for ln in lines if ln.strip()]:
                return 0
            tmp = QUEUE.with_name(QUEUE.name + ".tmp")
            if kept:
                tmp.write_text("\n".join(kept) + "\n", encoding="utf-8")
                tmp.replace(QUEUE)
            else:
                try:
                    tmp.unlink()
                except OSError:
                    pass
                QUEUE.unlink()
            return max(0, len(lines) - len(kept))
        except Exception:
            return 0


def read_new(path, after_key: tuple | None):
    """读取游标之后的新通知，返回 (records, new_cursor)。

    不依赖文件偏移量：队列轮换/截断/重写后按 (ts, id) 游标过滤，旧通知绝不会
    因为 size < pos 被整批重放；壳启动时把 cursor 设为文件末尾即可跳过历史。
    """
    p = Path(path)
    if not p.is_file():
        return [], after_key
    try:
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return [], after_key
    records: list[dict] = []
    cursor = after_key
    for line in lines:
        try:
            rec = json.loads(line)
        except Exception:
            continue
        if not isinstance(rec, dict):
            continue
        key = _record_key(rec)
        if after_key is not None and key <= after_key:
            continue
        records.append(rec)
        if cursor is None or key > cursor:
            cursor = key
    return records, cursor


def latest_key(path) -> tuple | None:
    """当前队列最新一条的游标（每次从文件读取，不做跨进程状态缓存）。"""
    _, cursor = read_new(path, None)
    return cursor


def push(kind: str, title: str, message: str, task_id: str = "",
         status: str = "") -> bool:
    """追加一条托盘通知; 同任务同状态限频 + 全局每小时限流 + 消息脱敏。"""
    key = task_id or title
    now = time.time()
    with _lock:
        prev = _seen.get(key)
        if prev and prev[0] == (status or kind) and now - prev[1] < _KEY_GAP:
            return False
        _seen[key] = (status or kind, now)
        # 全局每小时限流: 超出直接丢弃(不排队, 上游连续失败不刷屏)
        # 窗口按队列路径隔离: 测试把 QUEUE 指到临时文件时自动获得干净窗口
        q_key = str(QUEUE)
        if _hour_window[0] != q_key:
            _hour_window[0], _hour_window[1], _hour_window[2] = q_key, now, 0
        elif now - _hour_window[1] >= 3600.0:
            _hour_window[1], _hour_window[2] = now, 0
        if _hour_window[2] >= _HOURLY_CAP:
            return False
        _hour_window[2] += 1
        try:
            QUEUE.parent.mkdir(parents=True, exist_ok=True)
            rec = {"id": uuid.uuid4().hex[:16], "ts": now,
                   "kind": str(kind or "info"),
                   "title": sanitize_message(title, 60),
                   "message": sanitize_message(message),
                   "task_id": str(task_id or "")[:80],
                   "status": str(status or "")[:24]}
            with open(QUEUE, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            lines = QUEUE.read_text(encoding="utf-8",
                                    errors="replace").splitlines()
            # 每次推送顺手清过期/超量行：旧通知不会长期留在队列里等重放
            kept = _prune_lines(lines, now)
            if len(kept) != len([ln for ln in lines if ln.strip()]) or \
                    QUEUE.stat().st_size > _MAX_BYTES:
                tmp = QUEUE.with_name(QUEUE.name + ".tmp")
                tmp.write_text("\n".join(kept) + "\n", encoding="utf-8")
                tmp.replace(QUEUE)
            return True
        except Exception:
            return False


def _reset_rate_limit_state_for_tests() -> None:
    """测试专用: 清空进程内限频状态(不触碰磁盘队列)。"""
    with _lock:
        _seen.clear()
        _hour_window[0], _hour_window[1], _hour_window[2] = None, 0.0, 0

