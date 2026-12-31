# -*- coding: utf-8 -*-
"""workbuddy_ai_driver.py —— WorkBuddy AI 国际版驱动（与国内版共用 UI 驱动代码）。

国际版与国内版是**两个独立客户端**（独立安装目录、独立 profile、独立账号）：
  · 国内版：WorkBuddy-app.exe / WorkBuddy.exe，CDP 9222，profile ~/.workbuddy；
  · 国际版：WorkBuddyAI-app.exe / WorkBuddyAI.exe，CDP 9224，profile ~/.workbuddy-ai。

实现方式：把 cdp_driver.py 作为独立模块实例加载（独立全局状态：端口/锁/会话柄/
进程名/停止信号），再覆写国际版配置，避免两版同时运行时状态与端口互相踩踏。
驱动核心代码仍只有 cdp_driver.py 一份。
"""
from __future__ import annotations

import importlib.util
import os
import pathlib
import sys

DEFAULT_PORT = 9224
_PORT_ENV = "BOTCABIN_WORKBUDDY_AI_CDP_PORT"


def _configured_port() -> int:
    raw = str(os.environ.get(_PORT_ENV) or "").strip()
    if raw.isdigit():
        port = int(raw)
        if 1024 <= port <= 65535:
            return port
    return DEFAULT_PORT


def _load_cdp_driver():
    path = pathlib.Path(__file__).resolve().with_name("cdp_driver.py")
    name = "cdp_driver_workbuddy_ai"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError("无法加载 cdp_driver.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    mod.CDP_PORT = _configured_port()
    mod.AGENT_NAME = "workbuddy-ai"
    mod.DISCOVERY_KEY = "workbuddy-ai"
    # JSONL 旁路观测目录隔离：国际版使用独立目录，绝不读国内版 ~/.workbuddy
    mod.JSONL_ROOT_DIR = str(pathlib.Path.home() / ".workbuddy-ai" / "projects")
    mod.LAUNCH_ENV_PORT = True
    mod.WB_EXE_NAMES = ("WorkBuddyAI-app.exe", "WorkBuddyAI.exe",
                        "WorkBuddy AI.exe")
    home = pathlib.Path.home()
    mod.WB_EXE_CANDIDATES = [
        home / "AppData/Local/Programs/WorkBuddyAI" / "WorkBuddyAI.exe",
        home / "AppData/Local/Programs/WorkBuddy AI" / "WorkBuddyAI.exe",
    ]
    mod._WB_IMAGE_NAMES = ("workbuddyai-app.exe", "workbuddyai.exe",
                           "workbuddy ai.exe")
    return mod


_DRIVER = _load_cdp_driver()


def __getattr__(name):
    return getattr(_DRIVER, name)


def __dir__():
    return sorted(set(globals()) | set(dir(_DRIVER)))
