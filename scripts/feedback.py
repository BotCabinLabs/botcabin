# -*- coding: utf-8 -*-
"""feedback.py —— 站内反馈的脱敏诊断摘要（beta.2 B2-05）。

只输出足够排查问题的粗粒度信息: 版本 / 系统 / 启用与运行中的执行体名称 /
任务总数 / 最近错误码计数。绝不包含任务正文、回复、文件路径、用户名、令牌、
配置 URL 或日志原文。所有内容只在本机生成, 是否发送由用户自己决定。
"""
from __future__ import annotations

import json
import platform
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
ISSUES_URL = "https://github.com/haruki3rd/botcabin/issues/new/choose"

_ERROR_CODE_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,39}$")


def _version() -> str:
    try:
        import brand
        return str(brand.version() or "")
    except Exception:
        return ""


def _system() -> str:
    try:
        return "%s %s" % ((platform.system() or "Windows").strip(),
                          (platform.release() or "").strip())
    except Exception:
        return "Windows"


def _task_error_stats() -> tuple[int, dict[str, int]]:
    total = 0
    counts: dict[str, int] = {}
    try:
        p = DATA / "task_state.json"
        if not p.is_file():
            return 0, {}
        data = json.loads(p.read_text(encoding="utf-8-sig"))
        tasks = data.get("tasks") if isinstance(data, dict) else {}
        if not isinstance(tasks, dict):
            return 0, {}
        total = len(tasks)
        for t in tasks.values():
            if not isinstance(t, dict):
                continue
            err = t.get("error")
            if not isinstance(err, dict):
                continue
            code = str(err.get("code") or "").strip().upper()
            if code and _ERROR_CODE_RE.match(code):
                counts[code] = counts.get(code, 0) + 1
    except Exception:
        return 0, {}
    return total, counts


def _agent_names() -> tuple[list[str], list[str]]:
    enabled: list[str] = []
    running: list[str] = []
    try:
        import agent_router
        ov = agent_router.agents_overview() or {}
        rows = ov.get("agents") or []
        if isinstance(rows, dict):
            rows = list(rows.values())
        for a in rows:
            if not isinstance(a, dict):
                continue
            name = str(a.get("name") or "").strip()
            if not name:
                continue
            if a.get("enabled"):
                enabled.append(name)
            st = a.get("status")
            if isinstance(st, dict) and any(bool(st.get(k))
                                             for k in ("running", "cdp", "usable")):
                running.append(name)
    except Exception:
        pass
    return enabled, running


def _agent_compat() -> list[dict]:
    """已缓存执行体版本/兼容性（不含路径/正文；未采集则返回空，不主动探测）。"""
    try:
        import agent_versions
        snap = agent_versions.cached_snapshot() or {}
        rows = []
        for agent, info in (snap.get("agents") or {}).items():
            if not isinstance(info, dict):
                continue
            comp = info.get("compat") if isinstance(info.get("compat"), dict) else {}
            if not comp.get("version") and not comp.get("state"):
                continue
            rows.append({
                "agent": agent, "version": comp.get("version") or "",
                "tested_version": comp.get("tested_version") or "",
                "state": comp.get("state") or "unknown",
            })
        return sorted(rows, key=lambda r: r["agent"])
    except Exception:
        return []


def diagnostic_summary() -> dict:
    version = _version()
    system = _system()
    enabled, running = _agent_names()
    total, counts = _task_error_stats()
    top = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:5]
    ledger = {}
    try:
        import failure_ledger
        ledger = failure_ledger.summary(data_dir=DATA, limit=5)
    except Exception:
        ledger = {}
    compat = _agent_compat()
    untested = ["%s %s" % (r["agent"], r["version"] or "未知")
                for r in compat if r["state"] == "untested"]
    compat_line = (", ".join(untested) if untested else
                   ", ".join("%s %s" % (r["agent"], r["version"] or "未知")
                             for r in compat) or "未采集")
    lines = [
        "BotCabin 版本: %s" % (version or "未知"),
        "系统: %s" % (system or "未知"),
        "已启用执行体: %s" % (", ".join(enabled) or "无"),
        "运行中执行体: %s" % (", ".join(running) or "无"),
        "执行体版本: %s" % compat_line,
        "任务总数: %d" % total,
        "最近错误码: %s" % (", ".join("%s×%d" % (c, n) for c, n in top) or "无"),
        "失败账本: %s" % (
            ", ".join("%s×%d" % (x["code"], x["count"])
                      for x in ledger.get("top_codes") or []) or "无记录"),
    ]
    return {
        "ok": True,
        "version": version,
        "system": system,
        "enabled_agents": enabled,
        "running_agents": running,
        "agent_versions": compat,
        "task_total": total,
        "error_codes": [{"code": c, "count": n} for c, n in top],
        "failure_ledger": ledger,
        "text": "\n".join(lines),
        "issues_url": ISSUES_URL,
    }


def diagnostics_json() -> str:
    try:
        return json.dumps(diagnostic_summary(), ensure_ascii=False)
    except Exception as e:
        return json.dumps({"ok": False, "message": str(e)[:120],
                           "text": "", "issues_url": ISSUES_URL},
                          ensure_ascii=False)
