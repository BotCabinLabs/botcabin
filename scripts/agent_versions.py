# -*- coding: utf-8 -*-
"""agent_versions.py —— 执行体安装版本同步与升级适配（2026-12-22）。

解决的问题（用户 2026-12-22 提出）：
  · 各客户端/CLI 升级后，BotCabin 仍可能按旧目录/旧缓存找到旧版本；
  · 新版本未在本机验证包里时，需要明确标记、可继续尝试，并在失败时反馈；
  · 启动/重启后应重新扫描版本、刷新模型目录、清理旧缓存，而不是沿用内存态。

机制：
  · discover_runtime() 统一取「最新版本」候选（GUI 来自 agent_discovery 的最新
    版本排序；CLI 通过驱动 version() 查询），与 TESTED_VERSIONS 对比得到
    compat = tested / untested / unknown / missing；
  · 版本或 exe 变化时自动失效 model_catalog 动态目录、agent_overview 缓存；
  · sync_on_startup() 在桥启动时强制刷新并把变化历史写入 data/agent_versions.json；
  · roster / 首页 / 任务派发读取 compat 提示；未验证版本不阻断，只做非侵入
    标记（任务 meta/事件）并在失败时可追踪，形成“发现→提示→反馈”的闭环。
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

_FALLBACK_DATA_DIR = Path(__file__).resolve().parent.parent / "data"
_LOCK = __import__("threading").Lock()
_STATE_LOCK = __import__("threading").Lock()
_SNAPSHOT = {"ts": 0.0, "data": None}
_TTL = 20.0

# 2026-12-22 本机实测版本（测试基线；升级后不阻断，只标记 untested）
TESTED_VERSIONS = {
    "workbuddy": "5.12.3",
    # 2026-12-25 国际版 5.13.4 隔离实例实测（New Task→Send→采集反馈通过）
    "workbuddy-ai": "5.13.4",
    "codebuddy": "1.122.1",
    "trae": "2.3.54149",
    "qwenwork": "2.6.2",
    "doubao": "147.0.7727.149",
    "doubaowork": "147.0.7727.149",
    "deepseek-harness": "0.3.0-rc.4",
    "opencode": "2.1.4",
}
_GUI_AGENTS = ("workbuddy", "workbuddy-ai", "codebuddy", "trae",
               "qwenwork", "doubao", "doubaowork")
_CLI_AGENTS = ("deepseek-harness", "opencode")


def _data_dir() -> Path:
    try:
        import task_queue
        return Path(task_queue.DATA_DIR)
    except Exception:
        return _FALLBACK_DATA_DIR


def _state_file() -> Path:
    return _data_dir() / "agent_versions.json"


def normalize_version(v: str) -> str:
    s = str(v or "").strip()
    if not s:
        return ""
    s = re.sub(r"^(?:opencode|dsh|deepseek[- ]harness)\s*", "", s, flags=re.I)
    s = s.lstrip("vV")
    m = re.search(r"\d+(?:\.\d+)+(?:[-+][0-9A-Za-z.-]+)?", s)
    return m.group(0) if m else s[:40]


def _vtuple(v: str) -> tuple[int, ...]:
    nums = [int(x) for x in re.findall(r"\d+", v or "")][:4]
    return tuple(nums + [0] * (4 - len(nums))) if nums else ()


def compat_info(agent: str, version: str, exe: str = "") -> dict:
    tested = TESTED_VERSIONS.get(agent, "")
    ver = normalize_version(version)
    base = {"tested_version": tested, "version": ver, "exe": exe or ""}
    if not exe:
        base.update({"state": "missing", "note": "未检测到安装"})
        return base
    if not ver:
        base.update({"state": "unknown",
                     "note": "版本号未能读取；已按兼容模式尝试"})
        return base
    if tested and ver == tested:
        base.update({"state": "tested", "note": "版本已在实测基线内"})
        return base
    direction = "newer" if tested and _vtuple(ver) > _vtuple(tested) else "older"
    if not tested:
        base.update({"state": "untested", "direction": direction,
                     "note": "该执行体尚无实测版本基线"})
    else:
        base.update({
            "state": "untested", "direction": direction,
            "note": ("当前版本 %s 比实测基线 %s 新，尚未验证；已按兼容模式尝试，"
                     "如失败请在反馈中附上该版本号" % (ver, tested))
            if direction == "newer" else
            ("当前版本 %s 比实测基线 %s 旧，建议升级客户端；已按兼容模式尝试"
             % (ver, tested)),
        })
    return base


def _discover_runtime() -> dict:
    out: dict = {}
    try:
        import agent_discovery
        disc = agent_discovery.discover() or {}
    except Exception:
        disc = {}
    for agent in _GUI_AGENTS:
        it = disc.get(agent) or {}
        exe = str(it.get("exe") or "")
        ver = normalize_version(it.get("version") or "")
        out[agent] = {
            "kind": "gui", "exe": exe, "version": ver,
            "source": str(it.get("source") or ""),
            "compat": compat_info(agent, ver, exe),
        }
    # CLI 执行体：路径 + --version（短超时；失败不阻断）
    try:
        import dsh_driver
        exe = dsh_driver._find_exe() or ""
        ver = normalize_version(dsh_driver.version() or "") if exe else ""
        out["deepseek-harness"] = {
            "kind": "cli", "exe": exe, "version": ver, "source": "cli",
            "compat": compat_info("deepseek-harness", ver, exe),
        }
    except Exception as e:
        out["deepseek-harness"] = {
            "kind": "cli", "exe": "", "version": "", "source": "cli",
            "error": str(e)[:120],
            "compat": compat_info("deepseek-harness", "", ""),
        }
    try:
        import opencode_driver
        exe = opencode_driver._oc_exe() or ""
        ver = normalize_version(opencode_driver.version() or "") if exe else ""
        out["opencode"] = {
            "kind": "cli", "exe": exe, "version": ver, "source": "cli",
            "compat": compat_info("opencode", ver, exe),
        }
    except Exception as e:
        out["opencode"] = {
            "kind": "cli", "exe": "", "version": "", "source": "cli",
            "error": str(e)[:120],
            "compat": compat_info("opencode", "", ""),
        }
    return out


def _load_state() -> dict:
    try:
        d = json.loads(_state_file().read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _save_state(state: dict) -> None:
    try:
        p = _state_file()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name("%s.tmp%d.%d.%d" % (
            p.name, os.getpid(), __import__("threading").get_ident(),
            time.time_ns()))
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1),
                       encoding="utf-8")
        os.replace(tmp, p)
    except Exception:
        pass


def _invalidate_runtime_caches() -> None:
    try:
        import model_catalog
        model_catalog.invalidate_dynamic()
    except Exception:
        pass
    try:
        import agent_router
        agent_router.invalidate_overview_cache()
    except Exception:
        pass


def _diff_agents(old: dict, new: dict) -> list[dict]:
    changes = []
    if not isinstance(old, dict):
        return changes
    for name, cur in (new or {}).items():
        prev = old.get(name)
        if not isinstance(prev, dict):
            continue
        ov, nv = str(prev.get("version") or ""), str(cur.get("version") or "")
        oe, ne = str(prev.get("exe") or ""), str(cur.get("exe") or "")
        if (ov != nv or oe.lower() != ne.lower()) and (nv or ne):
            changes.append({
                "agent": name, "old_version": ov, "new_version": nv,
                "old_exe": oe, "new_exe": ne, "ts": time.time(),
            })
    return changes


def runtime_snapshot(force: bool = False) -> dict:
    """当前执行体版本+兼容性快照（TTL 缓存；版本变化时自动失效模型/overview 缓存）。"""
    now = time.time()
    with _LOCK:
        if not force and _SNAPSHOT.get("data") is not None \
                and now - float(_SNAPSHOT.get("ts") or 0) < _TTL:
            return json.loads(json.dumps(_SNAPSHOT["data"]))
        prev_data = _SNAPSHOT.get("data") or {}
        agents = _discover_runtime()
        prev_agents = (prev_data.get("agents") if isinstance(prev_data, dict)
                       else {}) or {}
        changes = _diff_agents(prev_agents, agents)
        payload = {
            "ok": True, "ts": now, "agents": agents,
            "tested_versions": dict(TESTED_VERSIONS),
            "changes": changes,
            "debug_hint": ("有执行体版本变化；模型目录/能力缓存已失效并重读"
                           if changes else ""),
        }
        if changes:
            _invalidate_runtime_caches()
            with _STATE_LOCK:
                st = _load_state()
                hist = st.get("history") if isinstance(st.get("history"), list) else []
                hist.extend(changes)
                st["history"] = hist[-50:]
                st["updated_ts"] = now
                st["last_changes"] = changes
                _save_state(st)
        _SNAPSHOT["ts"] = now
        _SNAPSHOT["data"] = payload
        return json.loads(json.dumps(payload))


def sync_on_startup() -> dict:
    """桥启动时强制对账：检测升级/安装变化、失效缓存、记录历史与未验证清单。"""
    old_agents = _load_state().get("agents")
    old_agents = old_agents if isinstance(old_agents, dict) else {}
    data = runtime_snapshot(force=True)
    changes = _diff_agents(old_agents, data.get("agents") or {})
    # 与进程内缓存检测到的变化合并去重（启动时进程内缓存通常为空）
    seen = {(c.get("agent"), c.get("old_version"), c.get("new_version"))
            for c in changes}
    for c in data.get("changes") or []:
        key = (c.get("agent"), c.get("old_version"), c.get("new_version"))
        if key not in seen:
            changes.append(c)
            seen.add(key)
    _invalidate_runtime_caches()
    untested = []
    for name, row in (data.get("agents") or {}).items():
        comp = row.get("compat") or {}
        if comp.get("exe") and comp.get("state") != "tested":
            untested.append({
                "agent": name, "version": comp.get("version"),
                "tested_version": comp.get("tested_version"),
                "state": comp.get("state"), "note": comp.get("note"),
            })
    now = time.time()
    with _STATE_LOCK:
        cur = _load_state()
        hist = cur.get("history") if isinstance(cur.get("history"), list) else []
        # runtime_snapshot 可能已追加过同一变化，按 key 去重
        have = {(c.get("agent"), c.get("old_version"), c.get("new_version"))
                for c in hist if isinstance(c, dict)}
        for c in changes:
            key = (c.get("agent"), c.get("old_version"), c.get("new_version"))
            if key not in have:
                hist.append(c)
                have.add(key)
        state = {
            "updated_ts": now,
            "synced_ts": now,
            "agents": data.get("agents") or {},
            "tested_versions": dict(TESTED_VERSIONS),
            "last_changes": changes,
            "history": hist[-50:],
            "untested": untested,
        }
        _save_state(state)
    return {"ok": True, "ts": now, "changes": changes, "untested": untested,
            "agents": data.get("agents") or {}}


def sync_if_changed() -> dict | None:
    """周期性轻量对账（roster 刷新时调用）：仅当版本/exe 变化返回结果。"""
    data = runtime_snapshot(force=False)
    changes = data.get("changes") or []
    if not changes:
        return None
    return {"ok": True, "changes": changes,
            "untested": [{"agent": k, **(v.get("compat") or {})}
                         for k, v in (data.get("agents") or {}).items()
                         if (v.get("compat") or {}).get("state") == "untested"]}


def runtime_for(agent: str) -> dict:
    """单个执行体的运行版本信息；未知/未采集返回 missing 结构（不抛错）。"""
    a = (agent or "").lower()
    data = runtime_snapshot(force=False)
    row = (data.get("agents") or {}).get(a)
    if row:
        return dict(row)
    tested = TESTED_VERSIONS.get(a, "")
    return {"kind": "", "exe": "", "version": "", "source": "",
            "compat": compat_info(a, "", "") | {"tested_version": tested}}


def compat_for(agent: str) -> dict:
    return dict(runtime_for(agent).get("compat") or {})


def cached_snapshot() -> dict | None:
    """只读当前已缓存的快照，不触发安装/CLI 探测（供诊断摘要等轻量读取）。"""
    with _LOCK:
        data = _SNAPSHOT.get("data")
        return json.loads(json.dumps(data)) if isinstance(data, dict) else None


def invalidate_cache() -> None:
    with _LOCK:
        _SNAPSHOT["ts"] = 0.0
        _SNAPSHOT["data"] = None
