# -*- coding: utf-8 -*-
"""whats_new.py —— 更新后「本版更新了什么」轻提示（beta.2 B2-08）。

逻辑:
  · 首次全新安装: 只记录当前版本为基线, 不弹;
  · 已有任务/会话/接入配置的老用户升级: 弹出当前版本要点, 关闭后记 seen;
  · 以后版本号变化且本地要点表里有条目: 再弹一次。
不采集、不上传任何内容; 数据只落 data/whats_new.json。
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
STATE_FILE = DATA / "whats_new.json"

# 用户能感知的更新要点; 与 docs/RELEASE-NOTES-v1.0.0-beta.5.md 保持同一口径
RELEASES = {
    "1.0.0-beta.5": {
        "items": [
            "关窗不退出：点 × 只是收进托盘，签到和定时任务照常在后台跑；托盘右键「退出」才彻底关闭。",
            "左侧菜单精简到 7 个入口，页面说明更短；非中文系统自动显示英文。",
            "任务失败时直接告诉你下一步怎么做，照着点就能修好；还能把任务导出成报告。",
            "复杂任务先看 2–4 步计划再执行，可改步骤、换执行体；需要你处理的事集中在「任务中心 → 需要你」。",
            "新增模板库：常用任务存一次，下次改两个字就能再发；做完的多步任务也能存成模板。",
            "可以给项目建工作区和项目记忆，派任务时自动带上项目背景和你的偏好。",
        ]
    },
    "1.0.0-beta.4": {
        "items": [
            "失败时直接看到错误码、原因和可点击的下一步；未知错误也能一键复制脱敏诊断。",
            "首单更省步骤：引导两步完成、默认执行体自动选好，支持本地任务模板与一句话定时续跑。",
            "全新控制台与统一的模型参数面板：深色/亮色主题重做，选模型时可同屏调本单参数，设一次后自动沿用到其他支持的模型。",
            "多执行体协作更稳：自动择优派发、隔离对比与最多两步交叉复核；新增 OpenCode 原生插件/技能/MCP 发现。",
            "成功默认安静、签到更可靠：正常完成不再弹提醒，24 小时无操作自动归档；定时签到支持最小化唤醒、后台点击兜底与上游临时拒绝的有界重试。",
            "本机隐私脱敏默认关闭、模型来源更清晰；统计仅存本机，不采集正文或路径。",
        ]
    },
    "1.0.0-beta.3": {
        "items": [
            "任务结果更可靠：不确定时提示确认，失败时说明原因并给出下一步。",
            "任务内支持多执行体协作：可复核、接力或对比结果。",
            "新增豆包工作（DoubaoWork），与豆包分开管理。",
            "自动识别本机应用和模型配置，减少手动设置。",
            "归档保护与界面体验优化。",
        ]
    },
    "1.0.0-beta.2": {
        "items": [
            "全新的新手引导：首次打开用四步检查本机、查看已找到的 AI 应用、按指引登录、选一个默认执行体，然后直接发出第一个任务。",
            "执行体一次看清：WorkBuddy、Trae CN、CodeBuddy、QwenWork、豆包、DeepSeek Harness、OpenCode 统一管理；在线、离线、未安装、已停用和今日签到状态一目了然。",
            "像聊天一样跟进任务：同一任务里继续追问；执行过程折叠成简洁的「正在思考」状态行，完成后自动收起；支持搜索任务、按轮次查看记录和一键复制回复。",
            "更省心的任务控制：任务预算、定时续跑、从任意一轮分叉、任务归档、换执行体接力、离开期间摘要，以及顶栏「停止全部」一键急停。",
            "更新和启动由你决定：在设置里自行开关「开机自启」；软件会在后台检查更新，遇到必须更新时会提醒你先完成更新再继续。",
            "更顺手的反馈与帮助：控制台内可反馈问题、复制不含任务内容/路径/密钥的诊断摘要，常见问题也有直白说明。",
        ]
    }
}

_lock = threading.Lock()


def _version() -> str:
    try:
        import brand
        return str(brand.version() or "")
    except Exception:
        return ""


def _read_raw() -> dict | None:
    if not STATE_FILE.is_file():
        return None
    try:
        d = json.loads(STATE_FILE.read_text(encoding="utf-8-sig"))
        return d if isinstance(d, dict) else None
    except Exception:
        return None


def _save_state(d: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_name(STATE_FILE.name + ".tmp%d" % os.getpid())
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    os.replace(tmp, STATE_FILE)


def _existing_activity() -> bool:
    """老用户判定: 有任务、会话或配对/接入点配置(与新装空目录区分)。"""
    try:
        p = DATA / "task_state.json"
        if p.is_file():
            d = json.loads(p.read_text(encoding="utf-8-sig"))
            tasks = d.get("tasks") if isinstance(d, dict) else {}
            if isinstance(tasks, dict) and tasks:
                return True
    except Exception:
        pass
    try:
        sp = DATA / "sessions.jsonl"
        if sp.is_file() and sp.stat().st_size > 0:
            return True
    except Exception:
        pass
    try:
        cp = DATA.parent / "config.json"
        if cp.is_file():
            cfg = json.loads(cp.read_text(encoding="utf-8-sig"))
            if isinstance(cfg, dict) and (
                    str(cfg.get("tunnel_url") or "").strip()
                    or str(cfg.get("mcp_endpoint") or "").strip()):
                return True
    except Exception:
        pass
    return False


def summary_dict() -> dict:
    version = _version()
    state = _read_raw()
    items = list((RELEASES.get(version) or {}).get("items") or [])
    if state is None:
        if _existing_activity():
            return {"show": True, "version": version, "items": items,
                    "first_launch": False}
        with _lock:
            _save_state({"last_seen_version": version, "seen_ts": time.time()})
        return {"show": False, "version": version, "items": [],
                "first_launch": True}
    seen = str(state.get("last_seen_version") or "")
    if seen == version:
        return {"show": False, "version": version, "items": [],
                "first_launch": False}
    if not items:
        items = ["BotCabin 已更新到 %s。" % (version or "新版本")]
    return {"show": True, "version": version, "items": items,
            "first_launch": False}


def summary_json() -> str:
    try:
        return json.dumps(dict(ok=True, **summary_dict()), ensure_ascii=False)
    except Exception as e:
        return json.dumps({"ok": False, "show": False, "version": "",
                           "items": [], "message": str(e)[:120]},
                          ensure_ascii=False)


def mark_seen_json() -> str:
    version = _version()
    try:
        with _lock:
            _save_state({"last_seen_version": version, "seen_ts": time.time()})
        return json.dumps({"ok": True, "version": version}, ensure_ascii=False)
    except Exception as e:
        return json.dumps({"ok": False, "message": str(e)[:120]},
                          ensure_ascii=False)
