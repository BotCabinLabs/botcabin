# -*- coding: utf-8 -*-
"""agent_roster.py —— 所有已支持 Agent 的统一可用性快照(2026-12-17)。

来源(全部只读, 不启动应用/不联网):
  · agent_catalog: 随包支持表 + 本机只读扫描(注册表/目录/PATH/配置/npm);
  · agent_discovery: 核心 5 端的安装发现兜底(自定义目录/注册表图标);
  · agent_router.agents_overview(): 已注册执行体(含插件)的启用/默认/运行探测;
  · 插件驱动 visibility(): 例如 OpenCode/DSH 的 `installed` 字段。

统一口径(所有页面共用):
  kind        gui | cli
  installed   本机是否找到安装/可执行入口
  running     GUI: 进程/窗口存活; CLI: 仅表示进程(不作为可用门槛)
  phase       missing(未安装) | disabled(已停用) | ready(可用) | stopped(已安装未打开)
  supported   是否在随包支持表的 supported 集合中
前端只根据这些字段拼文案, 不再直接展示驱动异常原文(如「未找到 QwenWork 窗口」)。
"""
from __future__ import annotations

import threading
import time
from pathlib import Path

_LOCK = threading.Lock()
_CACHE = {"ts": 0.0, "payload": None}
_TTL = 5.0

_LABELS = {
    "workbuddy": "WorkBuddy",
    "workbuddy-ai": "WorkBuddy AI",
    "codebuddy": "CodeBuddy",
    "trae": "Trae CN",
    "qwenwork": "千问办公",
    "doubao": "豆包",
    "doubaowork": "豆包工作",
    "deepseek-harness": "DeepSeek Harness",
    "opencode": "OpenCode",
    "doubao-cli": "豆包 CLI",
    "openai-compat": "OpenAI 兼容",
    "qwenwork-cli": "千问办公 CLI",
}

_GUI_DRIVERS = {"cdp", "cb", "trae", "doubao", "doubaowork", "qwenwork"}
_CLI_DRIVERS = {"cli", "openai_compat", "module:dsh_driver",
                "module:opencode_driver"}


def invalidate_cache() -> None:
    with _LOCK:
        _CACHE["ts"] = 0.0
        _CACHE["payload"] = None


def _kind_of(name: str, catalog_item: dict | None, r: dict | None,
             plugin: dict | None) -> str:
    if catalog_item and catalog_item.get("kind") in ("gui", "cli", "plugin"):
        k = catalog_item.get("kind")
        return "cli" if k in ("cli", "plugin") else "gui"
    driver = str((r or {}).get("driver") or "")
    if plugin:
        d = str(plugin.get("driver") or driver)
        if d in ("generic_cdp", "cdp") or d.startswith("module:cdp"):
            return "gui"
        return "cli"
    if driver in _CLI_DRIVERS or driver.startswith("module:"):
        return "cli"
    return "gui"


def _phase(installed: bool, enabled: bool, kind: str, running: bool) -> str:
    if not installed:
        return "missing"
    if not enabled:
        return "disabled"
    if kind == "cli":
        return "ready"
    return "ready" if running else "stopped"


def snapshot(use_cache: bool = True) -> dict:
    now = time.monotonic()
    if use_cache:
        with _LOCK:
            cached = _CACHE.get("payload")
            if cached and now - _CACHE.get("ts", 0.0) < _TTL:
                return cached
    payload = _build()
    with _LOCK:
        _CACHE["ts"] = time.monotonic()
        _CACHE["payload"] = payload
    return payload


def _build() -> dict:
    catalog = {}
    catalog_order = []
    installed_map = {}
    try:
        import agent_catalog as ac
        cat = ac.load_catalog()
        for it in cat.get("items") or []:
            if not isinstance(it, dict) or not it.get("id"):
                continue
            catalog[it["id"]] = it
            catalog_order.append(it["id"])
        scan = ac.scan_installed(cat)
        for it in scan.get("installed") or []:
            if isinstance(it, dict) and it.get("id"):
                installed_map[it["id"]] = it
    except Exception:
        catalog = {}

    discovered = {}
    try:
        import agent_discovery
        discovered = agent_discovery.discover() or {}
    except Exception:
        discovered = {}

    overview = {}
    try:
        import agent_router
        ov = agent_router.agents_overview() or {}
        for a in ov.get("agents") or []:
            if isinstance(a, dict) and a.get("name"):
                overview[str(a["name"])] = a
    except Exception:
        overview = {}

    plugins = {}
    try:
        import agent_plugin
        plugins = agent_plugin.load_plugins() or {}
    except Exception:
        plugins = {}

    names = []
    seen = set()
    # 支持表顺序优先(核心 5 端 + DSH/OpenCode + 观察项), 再补充注册表里的旧执行体
    for n in list(overview.keys()) + catalog_order:
        if n in seen:
            continue
        seen.add(n)
        # 不把观察表条目列进执行体清单(观察项只在支持表展示)
        cat_status = (catalog.get(n) or {}).get("status")
        if n not in overview and cat_status != "supported":
            continue
        if n not in overview and not installed_map.get(n):
            continue
        names.append(n)

    agents = []
    for name in names:
        it = catalog.get(name) or {}
        r = overview.get(name) or {}
        pl = plugins.get(name) if isinstance(plugins.get(name), dict) else None
        disc = discovered.get(name) if isinstance(discovered.get(name), dict) else {}
        scan = installed_map.get(name) or {}
        status = r.get("status") if isinstance(r.get("status"), dict) else {}
        kind = _kind_of(name, it or None, r, pl)
        enabled = bool(r.get("enabled")) if "enabled" in r else bool(
            pl.get("enabled") if pl else True)
        running = bool(status.get("running"))
        installed = bool(
            scan or disc.get("exe") or status.get("installed") is True
            or (kind == "gui" and running))
        if kind == "cli" and not installed and enabled and running:
            # 兼容旧驱动: 把 CLI 可执行入口存在标记为 installed
            installed = True
        phase = _phase(installed, enabled, kind, running)
        label = str(it.get("name") or _LABELS.get(name) or name)
        if name == "qwenwork":
            label = "千问办公"
        supported = bool(it and it.get("status") == "supported")
        agents.append({
            "name": name,
            "label": label,
            "kind": kind,
            "supported": supported,
            "catalog_status": str(it.get("status") or "none"),
            "driver": str(r.get("driver") or it.get("driver") or ""),
            "plugin": bool(pl is not None or r.get("plugin")),
            "installed": installed,
            "running": running,
            "enabled": enabled,
            "default": bool(r.get("default")),
            "busy": bool(r.get("busy")),
            "phase": phase,
            "probed": bool(r.get("probed")),
            "path": str(scan.get("path") or disc.get("exe") or ""),
            "version": str(disc.get("version") or ""),
            "notes": str(it.get("notes") or ""),
            "description": str(r.get("description") or ""),
            "status": status,
        })

    # 执行体版本/升级兼容性（动态同步：重启/升级后自动取最新版本）
    try:
        import agent_versions as _av
        _rt = _av.runtime_snapshot(force=False)
        _rmap = _rt.get("agents") or {}
        for a in agents:
            row = _rmap.get(a.get("name"))
            if isinstance(row, dict):
                if row.get("version"):
                    a["version"] = str(row["version"])
                if row.get("exe") and (not a.get("path") or not Path(
                        str(a.get("path"))).suffix.lower() in (".exe", ".cmd", ".bat")):
                    a["path"] = str(row["exe"])
                comp = row.get("compat") or {}
                if comp:
                    a["compat"] = dict(comp)
    except Exception:
        pass
    # 支持表顺序: 已支持项在前(按 catalog 顺序), 其他执行体按名称
    cat_index = {n: i for i, n in enumerate(catalog_order)}
    agents.sort(key=lambda a: (
        0 if a["supported"] else 1,
        cat_index.get(a["name"], 999),
        a["name"].lower(),
    ))
    supported = [a for a in agents if a["supported"]]
    return {
        "ok": True,
        "agents": agents,
        "supported": supported,
        "supported_n": len(supported),
        "installed_supported_n": sum(1 for a in supported if a["installed"]),
        "ts": time.time(),
    }
