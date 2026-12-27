# -*- coding: utf-8 -*-
"""wb_family.py —— WorkBuddy 国内版 / 国际版共用路由辅助。

两版底层共用 cdp_driver.py 的 UI 驱动代码，但作为两个独立执行体运行：
  workbuddy     WorkBuddy 国内版（CDP 9222）
  workbuddy-ai  WorkBuddy AI 国际版（CDP 9224）
"""
from __future__ import annotations

WB_AGENTS = ("workbuddy", "workbuddy-ai")


def is_workbuddy(agent: str | None) -> bool:
    return str(agent or "").strip().lower() in WB_AGENTS


def driver_for(agent: str | None):
    """返回该 WorkBuddy 执行体对应的驱动模块（国内版 cdp_driver / 国际版隔离实例）。"""
    if str(agent or "").strip().lower() == "workbuddy-ai":
        import workbuddy_ai_driver as _ai
        return _ai
    import cdp_driver as _cn
    return _cn
