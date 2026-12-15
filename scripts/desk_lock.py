# -*- coding: utf-8 -*-
"""desk_lock.py —— 桌面 UI 自动化全局锁(2026-12-15)。

多个执行体共用同一块屏幕/键盘/剪贴板。此前每个驱动的 ensure/send 都会把
自己的窗口 SetForegroundWindow：两个执行体同时跑任务、或者定时签到与任务
重叠时，窗口就会互相抢焦点，输入也可能落到错窗口。

规则: 同一时刻只允许一个执行体占用桌面(置前/键鼠/剪贴板)。
锁可重入 —— 路由层已经持有锁时，内部的 follow_up/handoff 不会自锁。
等待时通过 on_wait 回调让任务卡显示「等待桌面」。
"""
from __future__ import annotations

import contextlib
import threading

_lock = threading.RLock()
_owner = {"agent": "", "depth": 0}


def acquire(agent: str = "", on_wait=None, timeout: float | None = None) -> bool:
    """获取桌面锁; 拿不到时先调 on_wait, 再阻塞等待。"""
    got = _lock.acquire(blocking=False)
    if not got:
        if callable(on_wait):
            try:
                on_wait()
            except Exception:
                pass
        got = _lock.acquire(timeout=timeout) if timeout else _lock.acquire()
    if got:
        _owner["agent"] = agent or _owner.get("agent") or ""
        _owner["depth"] = int(_owner.get("depth") or 0) + 1
    return bool(got)


def release() -> None:
    try:
        if _owner["depth"] > 0:
            _owner["depth"] -= 1
        if _owner["depth"] == 0:
            _owner["agent"] = ""
    finally:
        _lock.release()


def current() -> str:
    """当前持有者(仅诊断/展示用; 同线程重入时返回最外层 agent)。"""
    return _owner.get("agent") or ""


@contextlib.contextmanager
def hold(agent: str = "", on_wait=None, timeout: float | None = None):
    acquire(agent, on_wait=on_wait, timeout=timeout)
    try:
        yield
    finally:
        release()
