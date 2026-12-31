# -*- coding: utf-8 -*-
"""doubaowork_driver.py —— 豆包工作(DoubaoWork) 驱动门面(2026-12-21, SQ-27)。

复用 doubao_driver 的全部实现, 通过 profile_scope(DOUBAOWORK_PROFILE) 切换产品身份
(端口 9229 / 进程 DoubaoWork.exe / 页面 doubaowork-chat/chat);
不复制 10 万字节代码、不修改模块全局, contextvar 保证并发隔离。
"""
from __future__ import annotations

import inspect

import doubao_driver as _impl

DOUBAOWORK = _impl.DOUBAOWORK_PROFILE
DOUBAO_PORT = DOUBAOWORK.port
DOUBAO_HOST = DOUBAOWORK.host

_PUBLIC = (
    "doubao_running", "cdp_alive", "_find_doubao_exe", "_find_main_hwnd",
    "_chat_url", "ensure_doubao", "restart_minimized", "visibility", "page_mode", "ensure_work_page",
    "send_and_collect", "send_and_collect_follow_up", "new_chat",
    "new_chat_dialogue", "set_mode", "select_model", "select_model_chain",
    "model_chain_for", "select_effort", "select_thinking_level",
    "product_params", "_read_chip_text", "checkin",
)


def _make(name):
    fn = getattr(_impl, name)
    if inspect.iscoroutinefunction(fn):
        async def wrapper(*a, **kw):
            with _impl.profile_scope(DOUBAOWORK):
                return await fn(*a, **kw)
    else:
        def wrapper(*a, **kw):
            with _impl.profile_scope(DOUBAOWORK):
                return fn(*a, **kw)
    wrapper.__name__ = name
    wrapper.__doc__ = getattr(fn, "__doc__", None)
    wrapper.__wrapped__ = fn
    return wrapper


for _n in _PUBLIC:
    if hasattr(_impl, _n):
        globals()[_n] = _make(_n)


def stop() -> bool:
    with _impl.profile_scope(DOUBAOWORK):
        return _impl.stop()
