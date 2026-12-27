# -*- coding: utf-8 -*-
"""credit_profiles.py —— 各执行体免费积分/签到类型元数据（beta.4 规划切片）。

区分：
  daily_checkin       每日签到（可定时 + 自动唤醒）
  monthly_benefit     订阅/赠送积分等权益（QwenWork；无每日签到，不拉起）
  free_model_tier     主要靠免费/限免模型档（CodeBuddy 等）
  provider_free       靠本机提供方/配置免费路由（DSH/OpenCode）
QwenWork 的“任务/活动领积分”若实机核实存在，按 activity_reward 单独接入，
不混入每日签到。
"""
from __future__ import annotations

import copy

_PROFILES = {
    "workbuddy": {
        "mode": "daily_checkin", "mode_label": "每日签到",
        "has_daily_checkin": True, "badge": "每日签到",
        "sources": [
            {"type": "billing_checkin", "label": "Billing 积分签到 +100/天"},
            {"type": "growth_streak", "label": "成长中心连登（能量/补签卡/抽奖）"},
            {"type": "free_model_tier", "label": "Hy4 flash 限时免费档"},
        ],
        "note": "每日签到：billing 积分（无需开窗）+ 成长中心连登；未运行且已登录可最小化唤醒",
    },
    "workbuddy-ai": {
        "mode": "unknown", "mode_label": "签到未确认",
        "has_daily_checkin": False, "badge": "未确认",
        "sources": [],
        "note": "WorkBuddy AI 国际版为独立客户端/账号；暂未确认每日签到入口，"
                "不自动拉起或执行签到",
    },
    "trae": {
        "mode": "daily_checkin", "mode_label": "每日签到",
        "has_daily_checkin": True, "badge": "每日签到",
        "sources": [
            {"type": "daily_checkin", "label": "每日签到 +100 积分（IPC/头像菜单）"},
            {"type": "subsidy_discount", "label": "模型专属补贴/闲时折扣"},
        ],
        "note": "每日签到 +100 积分；需客户端运行（可最小化唤醒）",
    },
    "doubao": {
        "mode": "daily_checkin", "mode_label": "每日签到",
        "has_daily_checkin": True, "badge": "每日签到",
        "sources": [
            {"type": "daily_checkin", "label": "每日签到活动奖励额度"},
            {"type": "free_model_tier", "label": "自动小额免费 / 2.1 Lite 限时优惠"},
        ],
        "note": "每日签到活动奖励；需客户端窗口/CDP，应用未运行可最小化唤醒",
    },
    "doubaowork": {
        "mode": "daily_checkin", "mode_label": "每日签到",
        "has_daily_checkin": True, "badge": "每日签到",
        "sources": [
            {"type": "daily_checkin", "label": "每日签到活动奖励（+200 额度文案）"},
            {"type": "free_model_tier", "label": "自动小额免费 / 2.1 Lite 限时优惠"},
        ],
        "note": "独立客户端的每日签到活动；需客户端运行（可最小化唤醒）",
    },
    "qwenwork": {
        "mode": "monthly_benefit", "mode_label": "积分权益",
        "has_daily_checkin": False, "badge": "积分权益",
        "sources": [
            {"type": "monthly_subscription", "label": "每月订阅积分"},
            {"type": "signup_gift", "label": "注册赠送积分"},
            {"type": "promotion_gift", "label": "活动/赠送积分"},
            {"type": "free_model_tier", "label": "标准模型免费档（会员限免）"},
            {"type": "activity_reward", "label": "任务/活动领积分（待实机核实）"},
        ],
        "note": "无每日签到；积分来自订阅/赠送与免费标准档；额度需客户端空闲读取，不自动拉起",
    },
    "codebuddy": {
        "mode": "free_model_tier", "mode_label": "免费模型档",
        "has_daily_checkin": False, "badge": "免费档",
        "sources": [
            {"type": "free_model_tier", "label": "Hy4 flash 限时免费 0.00x"},
            {"type": "subsidy_discount", "label": "低成本模型倍率"},
        ],
        "note": "无每日签到；可用 Hy4 flash 免费档/低成本模型节省额度",
    },
    "deepseek-harness": {
        "mode": "provider_free", "mode_label": "提供方免费路由",
        "has_daily_checkin": False, "badge": "免费路由",
        "sources": [
            {"type": "provider_free_route", "label": "DSH 内置目录 opencode-go/*-free"},
        ],
        "note": "无每日签到；免费模型来自 DSH 目录/本机配置的提供方免费路由",
    },
    "opencode": {
        "mode": "provider_free", "mode_label": "提供方免费路由",
        "has_daily_checkin": False, "badge": "免费路由",
        "sources": [
            {"type": "provider_free_route", "label": "本机 OpenCode 配置/models.dev 免费模型"},
        ],
        "note": "无每日签到；免费模型来自本机 OpenCode 配置与提供方额度",
    },
}


def profile_for(agent: str) -> dict:
    key = str(agent or "").strip().lower()
    p = _PROFILES.get(key)
    if p is None:
        return copy.deepcopy({
            "mode": "unknown", "mode_label": "未知", "has_daily_checkin": False,
            "badge": "无签到", "sources": [],
            "note": "该执行体没有每日签到/积分元数据",
        })
    return copy.deepcopy(p)


def all_profiles() -> dict:
    return {k: copy.deepcopy(v) for k, v in _PROFILES.items()}
