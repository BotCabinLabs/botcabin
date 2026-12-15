# -*- coding: utf-8 -*-
"""brand.py —— 产品品牌单一来源(2026-12-06 定名 BotCabin)。

产品定位(docs/roadmap/POSITIONING-NO-ANCHOR.md):
「个人 AI 调度台 —— 入口是适配器, 不是锚」, 小智语音只是入口之一。

本模块把两类名字分开:
  · 技术标识 PRODUCT_ID —— 目录名/包名/注册表键/数据路径, **保持稳定**,
    不随品牌变(改名会破坏升级与用户数据路径);
  · 显示品牌 PRODUCT_NAME / PRODUCT_NAME_ZH / PRODUCT_TAGLINE —— 只改这里,
    控制台标题/侧栏/API(/api/brand)/安装文案全部跟随。

2026-12-06 定名: BotCabin。
  · BotCabin = Bot + Cabin: 一个舱室/机组, 装下你电脑上的所有 AI;
  · 中文品牌名暂不启用, 中英文对外统一使用 BotCabin;
  · Slogan: 你的 AI 机组, 都在这一舱。
入口清单见 scripts/entry_registry.json(小智=入口之一)。
"""
from __future__ import annotations

PRODUCT_ID = "botcabin"
PRODUCT_NAME = "BotCabin"
PRODUCT_NAME_ZH = "BotCabin"
PRODUCT_TAGLINE = "你的 AI 机组，都在这一舱"
PRODUCT_TAGLINE_EN = "Your AI crew, one cabin."

# 入口之一(语音); 产品本身不绑定任何硬件
ENTRY_XIAOZHI_NAME = "小智语音"


def version() -> str:
    """产品版本(与遥测/升级同源: SKILL.md 的 version 字段)。"""
    try:
        import telemetry
        return telemetry._version() or ""
    except Exception:
        return ""


def as_dict() -> dict:
    return {"id": PRODUCT_ID, "name": PRODUCT_NAME,
            "name_zh": PRODUCT_NAME_ZH,
            "tagline": PRODUCT_TAGLINE,
            "tagline_en": PRODUCT_TAGLINE_EN,
            "version": version()}
