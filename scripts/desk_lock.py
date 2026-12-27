# -*- coding: utf-8 -*-
"""desk_lock.py —— 桌面 UI 自动化全局锁(2026-12-15; 2026-12-20 跨进程化)。

多个执行体共用同一块屏幕/键盘/剪贴板。此前每个驱动的 ensure/send 都会把
自己的窗口 SetForegroundWindow：两个执行体同时跑任务、或者定时签到与任务
重叠时，窗口就会互相抢焦点，输入也可能落到错窗口。

规则: 同一时刻只允许一个执行体占用桌面(置前/键鼠/剪贴板)。
锁可重入 —— 路由层已经持有锁时，内部的 follow_up/handoff 不会自锁。
等待时通过 on_wait 回调让任务卡显示「等待桌面」。

2026-12-20 实机教训: 只锁进程内不够。控制台桥(launcher --bridge)与常驻守护
(relay.py)是两个进程, 各自处理派发/跟进; 进程内的 RLock 与 _busy 互不可见。
实测 CodeBuddy S1 里, 守护进程的续发 worker 在桥进程还在等 CodeBuddy 回复时
把另一条跟进发进了同一个窗口(taskB 与 turn4 串台)。现在把"占用桌面"做成
跨进程文件锁: 同一时刻全机只有一个进程/线程能持有它。
"""
from __future__ import annotations

import contextlib
import os
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOCK_FILE = ROOT / "data" / "desk_lock.lock"   # 跨进程互斥锁文件(模块常量: 离线沙盒会重定向)

try:
    import msvcrt
except Exception:          # 非 Windows: 只保留进程内锁
    msvcrt = None

_lock = threading.RLock()
_owner = {"agent": "", "depth": 0}
_os_fh = None
DEFAULT_WAIT_TIMEOUT = 30.0
# 线程私有状态（M1-D 2026-12-26 两段锁拆分）：
#   depth          当前线程重入持有层数
#   yielded_agent  非空表示当前线程在等待回复期间主动让出了桌面锁
#   unbalanced     让出后重获超时（外层 release 安全忽略，避免 RuntimeError）
_tls = threading.local()


class DeskLockLost(TimeoutError):
    """等待期让出桌面锁后未能重新获得锁（fail-closed，调用方必须中止后续 UI 操作）。"""


def is_split_enabled() -> bool:
    """是否启用「发送持锁 / 等待让锁」两段拆分（默认开启；设 BOTCABIN_DESK_LOCK_SPLIT=0 可一键回退整轮持锁）。"""
    raw = str(os.environ.get("BOTCABIN_DESK_LOCK_SPLIT", "1") or "1").strip().lower()
    return raw not in ("0", "false", "off", "no")


def is_held_by_current_thread() -> bool:
    """当前线程是否正实际持有桌面锁（未让出）。"""
    return int(getattr(_tls, "depth", 0) or 0) > 0


def is_yielded_by_current_thread() -> bool:
    """当前线程是否正处于等待期让锁状态。"""
    return bool(getattr(_tls, "yielded_agent", ""))


def status() -> dict:
    """只读诊断快照（测试/排障用）。"""
    return {
        "split_enabled": is_split_enabled(),
        "holder": _owner.get("agent") or "",
        "depth": int(_owner.get("depth") or 0),
        "held_by_me": is_held_by_current_thread(),
        "yielded_agent": str(getattr(_tls, "yielded_agent", "") or ""),
    }


def _wait_timeout(timeout: float | None) -> float:
    """桌面锁默认等待上限(B4-37): 不允许无限等；环境变量可调。"""
    if timeout is None:
        raw = os.environ.get("BOTCABIN_DESK_LOCK_TIMEOUT", str(DEFAULT_WAIT_TIMEOUT))
        try:
            v = float(raw)
        except (TypeError, ValueError):
            v = DEFAULT_WAIT_TIMEOUT
    else:
        try:
            v = float(timeout)
        except (TypeError, ValueError):
            v = DEFAULT_WAIT_TIMEOUT
        if v < 0:
            v = DEFAULT_WAIT_TIMEOUT
    return max(0.0, min(300.0, v))


def _lock_byte(fh) -> None:
    """锁文件至少 1 字节(Windows 字节区间锁); 空文件先补一个字节。"""
    try:
        fh.seek(0, 2)
        if fh.tell() == 0:
            fh.write(b"\0")
            fh.flush()
    except Exception:
        pass


def _os_lock_acquire(on_wait=None, timeout: float | None = None) -> bool:
    """跨进程文件锁(阻塞, 可带超时)。拿不到锁文件(权限/只读)时退化为只锁进程内。"""
    global _os_fh
    if msvcrt is None or os.name != "nt":
        return True
    try:
        LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
        fh = open(LOCK_FILE, "a+b")
    except Exception:
        return True
    _lock_byte(fh)
    deadline = None if timeout is None else time.time() + max(0.0, float(timeout))
    warned = False
    try:
        while True:
            try:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                _os_fh = fh
                return True
            except OSError:
                if not warned:
                    warned = True
                    if callable(on_wait):
                        try:
                            on_wait()
                        except Exception:
                            pass
                if deadline is not None and time.time() >= deadline:
                    fh.close()
                    return False
                time.sleep(0.05)
    except Exception:
        try:
            fh.close()
        except Exception:
            pass
        return True


def _os_lock_release() -> None:
    global _os_fh
    fh, _os_fh = _os_fh, None
    if fh is None:
        return
    try:
        fh.seek(0)
        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
    except Exception:
        pass
    try:
        fh.close()
    except Exception:
        pass


def try_file_lock(path) -> object | None:
    """非阻塞跨进程文件互斥(按给定锁文件): 拿到返回句柄; 已被别的进程/句柄持有返回 None。

    平台不支持或锁文件打不开时返回 True(视为已持有, 由 release_file_lock 忽略) ——
    保持旧行为, 不因锁文件问题阻断执行。
    """
    if msvcrt is None or os.name != "nt":
        return True
    try:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        fh = open(p, "a+b")
    except Exception:
        return True
    try:
        _lock_byte(fh)
        fh.seek(0)
        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        return fh
    except Exception:
        try:
            fh.close()
        except Exception:
            pass
        return None


def release_file_lock(handle) -> None:
    if handle is None or handle is True:
        return
    try:
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    except Exception:
        pass
    try:
        handle.close()
    except Exception:
        pass


def acquire(agent: str = "", on_wait=None, timeout: float | None = None) -> bool:
    """获取桌面锁; 拿不到时先调 on_wait, 再等待到超时(B4-37: 默认 30s)。

    `timeout=None` 也走默认超时，不再无限等待；0 表示只尝试一次。
    """
    wait = _wait_timeout(timeout)
    deadline = time.monotonic() + wait
    got = _lock.acquire(blocking=False)
    if not got:
        if callable(on_wait):
            try:
                on_wait()
            except Exception:
                pass
        got = _lock.acquire(timeout=wait) if wait > 0 else _lock.acquire(blocking=False)
    if not got:
        return False
    if _owner["depth"] == 0:
        remain = max(0.0, deadline - time.monotonic())
        if not _os_lock_acquire(on_wait=on_wait, timeout=remain):
            _lock.release()
            return False
    _owner["agent"] = agent or _owner.get("agent") or ""
    _owner["depth"] = int(_owner.get("depth") or 0) + 1
    _tls.depth = int(getattr(_tls, "depth", 0) or 0) + 1
    return bool(got)


def release() -> None:
    if getattr(_tls, "unbalanced", False):
        _tls.unbalanced = False
        return
    my_depth = int(getattr(_tls, "depth", 0) or 0)
    if my_depth <= 0:
        return
    try:
        _tls.depth = my_depth - 1
        if _owner["depth"] > 0:
            _owner["depth"] -= 1
        if _owner["depth"] == 0:
            _owner["agent"] = ""
            _os_lock_release()
    finally:
        _lock.release()


def current() -> str:
    """当前持有者(仅诊断/展示用; 同线程重入时返回最外层 agent)。"""
    return _owner.get("agent") or ""


@contextlib.contextmanager
def hold(agent: str = "", on_wait=None, timeout: float | None = None):
    if not acquire(agent, on_wait=on_wait, timeout=timeout):
        raise TimeoutError("等待桌面锁超时")
    try:
        yield
    finally:
        release()


@contextlib.contextmanager
def yield_during_wait(on_reacquire_wait=None, timeout: float | None = None):
    """等待 AI 回复期间临时释放桌面锁，让其它桌面执行体并行完成发送（M1-D 两段锁拆分）。

    行为契约：
      - 仅在当前线程正持有桌面锁（depth == 1）且未禁用 split 时真正释放；
      - 离开 with 块（无论正常返回、异常还是取消）必在 finally 中重新获取锁，
        保证外层 `_with_desk` 的 `release()` 配对且后续 UI 动作（如分叉点击）仍受保护；
      - 未持锁 / 已让出 / 禁用 split 时透明透传（no-op）。
    """
    my_depth = int(getattr(_tls, "depth", 0) or 0)
    if (not is_split_enabled()) or my_depth != 1 or getattr(_tls, "yielded_agent", ""):
        yield
        return
    agent = _owner.get("agent") or ""
    _tls.depth = 0
    _tls.yielded_agent = agent or "__unknown__"
    _owner["depth"] = 0
    _owner["agent"] = ""
    _os_lock_release()
    _lock.release()
    try:
        yield
    finally:
        _tls.yielded_agent = ""
        if not acquire(agent, on_wait=on_reacquire_wait, timeout=timeout):
            # 重获超时：标记 unbalanced 让外层 release 安全收口，同时 fail-closed 抛错阻止后续无锁 UI 操作
            _tls.unbalanced = True
            raise DeskLockLost("等待桌面锁超时：等待回复后未能重新获得桌面锁，已中止后续界面操作")


@contextlib.contextmanager
def reacquire_briefly(on_wait=None, timeout: float | None = None):
    """在 yield_during_wait() 期间临时重获桌面锁执行短 UI 动作（如非 CDP 剪贴板回退读取）。"""
    agent = str(getattr(_tls, "yielded_agent", "") or "")
    if not agent or int(getattr(_tls, "depth", 0) or 0) > 0:
        yield
        return
    if not acquire(agent, on_wait=on_wait, timeout=timeout):
        raise TimeoutError("等待桌面锁超时")
    try:
        yield
    finally:
        release()


@contextlib.contextmanager
def wait_scope(on_reacquire_wait=None, timeout: float | None = None):
    """供各 GUI 驱动在纯 CDP 后台等待回复阶段调用的安全让锁上下文。"""
    with yield_during_wait(on_reacquire_wait=on_reacquire_wait, timeout=timeout):
        yield


@contextlib.contextmanager
def brief_action_scope(on_wait=None, timeout: float | None = None):
    """供等待期内的偶发短 UI 动作（如非 CDP 剪贴板读取）临时重获桌面锁。"""
    with reacquire_briefly(on_wait=on_wait, timeout=timeout):
        yield
