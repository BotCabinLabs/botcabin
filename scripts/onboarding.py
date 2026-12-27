# -*- coding: utf-8 -*-
"""onboarding.py —— 首次启动引导（beta.2 B2-01）。

职责:
  · data/onboarding.json 的状态机（new / in_progress / done / skipped）;
  · 聚合本机环境检查 + AI 应用安装发现 + 执行体运行/启用状态;
  · 选择默认执行体（写内置 registry 的 enabled/default）;
  · 给控制台 /api/onboarding/summary 与 /api/onboarding/update 提供实现。

边界:
  · 只读扫描, 不启动应用、不代登录、不改第三方配置（启动由用户点按钮走既有
    /api/agents/<name>/start）;
  · 扫描结果只留本机, 不上传; 不把“进程在跑”说成“已登录”。
"""
from __future__ import annotations

import json
import os
import platform
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
STATE_FILE = DATA / "onboarding.json"
STATE_VERSION = 1
STATUSES = ("new", "in_progress", "done", "skipped")
STEPS = 4

# 引导扫描展示的核心桌面执行体; 与执行体页「本机安装发现」保持同一口径
_CORE_AGENTS = [
    ("workbuddy", "WorkBuddy"),
    ("codebuddy", "CodeBuddy"),
    ("trae", "Trae CN"),
    ("qwenwork", "千问办公"),
    ("doubao", "豆包"),
]

_lock = threading.Lock()


def _j(ok: bool, **kw) -> str:
    return json.dumps(dict(ok=ok, **kw), ensure_ascii=False)


def _version() -> str:
    try:
        import brand
        return str(brand.version() or "")
    except Exception:
        return ""


def _system() -> str:
    try:
        s = (platform.system() or "Windows").strip()
        r = (platform.release() or "").strip()
        return (s + " " + r).strip()
    except Exception:
        return "Windows"


def _default_state() -> dict:
    return {
        "version": STATE_VERSION,
        "status": "new",
        "step": 1,
        "seen_version": "",
        "started_ts": 0,
        "completed_ts": 0,
        "skipped_ts": 0,
        "updated_ts": 0,
        "default_agent": "",
        "entry": "",
        "checklist_dismissed": False,
        "confirmed_logins": {},
    }


def _normalize(raw: dict | None) -> dict:
    out = _default_state()
    if not isinstance(raw, dict):
        return out
    status = str(raw.get("status") or "new")
    out["status"] = status if status in STATUSES else "new"
    try:
        out["step"] = max(1, min(STEPS, int(raw.get("step") or 1)))
    except Exception:
        out["step"] = 1
    out["seen_version"] = str(raw.get("seen_version") or "")[:40]
    for k in ("started_ts", "completed_ts", "skipped_ts", "updated_ts"):
        try:
            out[k] = float(raw.get(k) or 0)
        except Exception:
            out[k] = 0
    out["default_agent"] = str(raw.get("default_agent") or "")[:60]
    out["entry"] = str(raw.get("entry") or "")[:40]
    out["checklist_dismissed"] = bool(raw.get("checklist_dismissed"))
    logins = raw.get("confirmed_logins")
    if isinstance(logins, dict):
        clean = {}
        for k, v in logins.items():
            try:
                ts = float(v or 0)
            except Exception:
                continue
            if ts > 0:
                clean[str(k)[:60]] = ts
        out["confirmed_logins"] = clean
    return out


def _read_raw() -> dict | None:
    if not STATE_FILE.is_file():
        return None
    try:
        raw = json.loads(STATE_FILE.read_text(encoding="utf-8-sig"))
        return raw if isinstance(raw, dict) else None
    except Exception:
        return None


def load_state() -> dict:
    return _normalize(_read_raw())


def _save_state(state: dict) -> dict:
    st = _normalize(state)
    st["updated_ts"] = time.time()
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_name(STATE_FILE.name + ".tmp%d" % os.getpid())
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    os.replace(tmp, STATE_FILE)
    return st


def _task_count() -> int:
    try:
        p = DATA / "task_state.json"
        if not p.is_file():
            return 0
        d = json.loads(p.read_text(encoding="utf-8-sig"))
        tasks = d.get("tasks") if isinstance(d, dict) else {}
        return len(tasks) if isinstance(tasks, dict) else 0
    except Exception:
        return 0


def _sessions_present() -> bool:
    try:
        p = DATA / "sessions.jsonl"
        return p.is_file() and p.stat().st_size > 0
    except Exception:
        return False


def _configured_entry() -> bool:
    try:
        p = DATA.parent / "config.json"
        if not p.is_file():
            return False
        cfg = json.loads(p.read_text(encoding="utf-8-sig"))
        if not isinstance(cfg, dict):
            return False
        return bool(str(cfg.get("tunnel_url") or "").strip()
                    or str(cfg.get("mcp_endpoint") or "").strip())
    except Exception:
        return False


def _has_existing_activity() -> bool:
    return _task_count() > 0 or _sessions_present() or _configured_entry()


def _data_writable() -> bool:
    try:
        DATA.mkdir(parents=True, exist_ok=True)
        probe = DATA / (".onboarding-write-test-%d" % os.getpid())
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except Exception:
        return False


def _is_running(status) -> bool:
    if not isinstance(status, dict):
        return False
    for k in ("running", "cdp", "usable"):
        if bool(status.get(k)):
            return True
    return False


def _health_map() -> dict:
    try:
        p = DATA / "agent_health.json"
        if not p.is_file():
            return {}
        d = json.loads(p.read_text(encoding="utf-8-sig"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _login_ttl_s() -> float:
    try:
        p = DATA / "watchdog.json"
        if p.is_file():
            cfg = json.loads(p.read_text(encoding="utf-8-sig"))
            if isinstance(cfg, dict) and cfg.get("login_ttl_h"):
                return float(cfg["login_ttl_h"]) * 3600
    except Exception:
        pass
    return 24 * 3600


def _login_state(name: str, running: bool, health: dict,
                 confirmed: dict, ttl_s: float, now: float) -> str:
    """登录态只做只读判断/用户确认, 不由进程在跑推断为已登录。

    · required: 最近健康账本记录到 LOGIN_WALL, 且之后用户没有确认过登录;
    · confirmed: 用户在引导里点过「我已登录」并晚于最近一次登录墙记录;
    · unknown: 应用在运行但没有足够证据(前端提示用户确认, 不冒充已登录)。
    """
    if not running:
        return "unknown"
    h = health.get(name) if isinstance(health.get(name), dict) else {}
    err = h.get("error") if isinstance(h.get("error"), dict) else {}
    code = str(err.get("code") or "").upper()
    try:
        h_ts = float(h.get("ts") or 0)
    except Exception:
        h_ts = 0.0
    try:
        c_ts = float(confirmed.get(name) or 0)
    except Exception:
        c_ts = 0.0
    if code == "LOGIN_WALL" and h_ts > 0 and (now - h_ts) < ttl_s and h_ts > c_ts:
        return "required"
    if c_ts > 0 and c_ts >= h_ts:
        return "confirmed"
    return "unknown"


def _agent_states(confirmed_logins: dict | None = None) -> tuple[list[dict], int]:
    """汇总已安装/运行/启用/登录状态; 返回 (agents, plugin_available_count)。"""
    discovered = {}
    overview = {}
    try:
        import agent_discovery
        discovered = agent_discovery.discover() or {}
    except Exception:
        discovered = {}
    try:
        import agent_router
        overview = agent_router.agents_overview() or {}
    except Exception:
        overview = {}
    ov_list = overview.get("agents") if isinstance(overview, dict) else {}
    if isinstance(ov_list, dict):
        ov_list = list(ov_list.values())
    ov_map = {}
    for a in ov_list or []:
        if isinstance(a, dict) and a.get("name"):
            ov_map[str(a["name"])] = a

    # 新手引导展示: 核心 5 端始终列出(方便看出未安装), 再加上本机实际扫描到
    # 的其它已支持 Agent(如 DeepSeek Harness / OpenCode); 未安装的扩展不占首屏。
    names = list(_CORE_AGENTS)

    confirmed = confirmed_logins if isinstance(confirmed_logins, dict) else {}
    health = _health_map()
    ttl_s = _login_ttl_s()
    now = time.time()
    out = []
    for name, label in names:
        disc = discovered.get(name) if isinstance(discovered.get(name), dict) else {}
        ov = ov_map.get(name) or {}
        status = ov.get("status")
        running = _is_running(status)
        if name == "qwenwork" and not running:
            # qwenwork 驱动没有 visibility(), 用只读 window_alive 补齐运行态
            try:
                import qwenwork_gui_driver as _qw
                running = bool(_qw.window_alive())
            except Exception:
                pass
        exe = str(disc.get("exe") or "")
        installed = bool(exe) or running
        enabled = bool(ov.get("enabled"))
        if not installed:
            state = "missing"
        elif not enabled:
            state = "disabled"
        elif running:
            state = "ready"
        else:
            state = "stopped"
        # 2026-12-16: 自动读取本机客户端已落盘的登录凭据元数据(只读,
        # 不读/不打印 token); 探测到明确状态时优先于历史健康账本, 不再让
        # 用户手动点「我已登录」。
        login_state = "unknown"
        try:
            import login_probe
            login_state = login_probe.detect_login(name, running=bool(running))
        except Exception:
            login_state = "unknown"
        if login_state not in ("confirmed", "required"):
            login_state = _login_state(name, running, health, confirmed,
                                       ttl_s, now)
        usable = bool(state == "ready" and login_state != "required")
        last_code = ""
        h = health.get(name) if isinstance(health.get(name), dict) else {}
        if isinstance(h.get("error"), dict):
            last_code = str(h["error"].get("code") or "")
        out.append({
            "name": name,
            "label": label,
            "kind": "gui",
            "installed": installed,
            "exe": exe,
            "version": str(disc.get("version") or ""),
            "running": bool(running),
            "enabled": enabled,
            "default": bool(ov.get("default")),
            "state": state,
            "login_state": login_state,
            "usable": usable,
            "last_error": last_code,
            "can_start": bool(installed and not running
                              and ov.get("driver") not in ("cli",
                                                           "openai_compat", "")),
        })

    # 追加本机发现的其它已支持执行体(CLI/插件): 按实际扫描/驱动可见性出现,
    # 不在干净机器上堆未安装项; 兼容自定义目录安装(驱动 visibility.installed)。
    try:
        import agent_catalog
        cat = agent_catalog.load_catalog()
        scan = agent_catalog.scan_installed(cat)
        core_names = {n for n, _ in _CORE_AGENTS}
        scan_map = {}
        for it in scan.get("installed") or []:
            if isinstance(it, dict) and it.get("id"):
                scan_map[it["id"]] = it
        for it in cat.get("items") or []:
            if not isinstance(it, dict):
                continue
            if it.get("status") != "supported" or it.get("id") in core_names:
                continue
            name = str(it.get("id") or "")
            if not name:
                continue
            ov = ov_map.get(name) or {}
            if not ov:
                # 支持表有但当前版本没有注册执行体: 无法调度, 不放进可用列表
                continue
            st = ov.get("status")
            ov_installed = bool(isinstance(st, dict) and (
                st.get("installed") is True or st.get("running")
                or st.get("visible")))
            scan_it = scan_map.get(name)
            if not scan_it and not ov_installed:
                continue
            kind = "cli" if it.get("kind") in ("cli", "plugin") else "gui"
            running = _is_running(st)
            installed = True
            enabled = bool(ov.get("enabled"))
            if not enabled:
                state = "disabled"
            elif kind == "cli" or running:
                state = "ready"
            else:
                state = "stopped"
            login_state = "not_required" if kind == "cli" else "unknown"
            usable = bool(state == "ready" and login_state != "required")
            label = str(it.get("name") or _extra_label(name))
            out.append({
                "name": name,
                "label": label,
                "kind": kind,
                "installed": installed,
                "exe": str((scan_it or {}).get("path") or ""),
                "version": "",
                "running": bool(running),
                "enabled": enabled,
                "default": bool(ov.get("default")),
                "state": state,
                "login_state": login_state,
                "usable": usable,
                "last_error": "",
                "can_start": bool(kind == "gui" and installed and not running
                                  and enabled),
            })
    except Exception:
        pass
    plugin_avail = 0
    try:
        cache = json.loads((DATA / "agent_scan_cache.json").read_text(
            encoding="utf-8-sig"))
        plugin_avail = len(cache.get("candidates") or [])
    except Exception:
        plugin_avail = 0
    return out, plugin_avail


def _extra_label(name: str) -> str:
    labels = {
        "doubao-cli": "豆包 CLI",
        "openai-compat": "OpenAI 兼容",
        "qwenwork-cli": "千问办公 CLI",
        "deepseek-harness": "DeepSeek Harness",
        "opencode": "OpenCode",
    }
    return labels.get(name, name)


def summary_dict() -> dict:
    raw = _read_raw()
    state = _normalize(raw)
    has_tasks = _task_count() > 0
    has_existing = has_tasks or _sessions_present() or _configured_entry()
    auto_start = state["status"] == "in_progress" or (
        state["status"] == "new" and not has_existing)
    show_checklist = (state["status"] in ("new", "in_progress", "skipped")
                      and not has_tasks
                      and not state.get("checklist_dismissed")
                      and not (state["status"] == "new" and has_existing))
    checks = [
        {"key": "service", "label": "本机服务", "ok": True, "detail": "运行中"},
    ]
    writable = _data_writable()
    checks.append({
        "key": "data_dir", "label": "数据目录", "ok": writable,
        "detail": "可写" if writable else "无法写入数据目录，请检查磁盘权限",
    })
    try:
        agents, plugin_avail = _agent_states(state.get("confirmed_logins") or {})
    except Exception:
        agents, plugin_avail = [], 0
    ready = [a for a in agents if a.get("usable")]
    ready_count = len(ready)
    recommended = ""
    if ready:
        recommended = ready[0]["name"]
    else:
        installed = [a for a in agents if a["installed"] and a["enabled"]]
        if installed:
            recommended = installed[0]["name"]
        elif state["default_agent"]:
            recommended = state["default_agent"]
        else:
            enabled = [a for a in agents if a["enabled"]]
            if enabled:
                recommended = enabled[0]["name"]
    version = _version()
    checks.append({
        "key": "version", "label": "当前版本", "ok": True,
        "detail": version or "未知",
    })
    default_agent = state["default_agent"] or next(
        (a["name"] for a in agents if a.get("default")), "")
    checkin = []
    try:
        import recurring
        checkin = recurring.checkin_overview()
    except Exception:
        checkin = []
    return {
        "state": state,
        "auto_start": bool(auto_start),
        "show_checklist": bool(show_checklist),
        "has_tasks": bool(has_tasks),
        "version": version,
        "system": _system(),
        "checks": checks,
        "agents": agents,
        "ready_count": ready_count,
        "recommended_agent": recommended,
        "default_agent": default_agent,
        "plugin_available": plugin_avail,
        "checkin": checkin,
        "steps": {
            "env_ok": all(c["ok"] for c in checks),
            "agent_ok": ready_count > 0,
            "has_task": has_tasks,
        },
    }


def summary_json() -> str:
    try:
        return _j(True, **summary_dict())
    except Exception as e:
        return _j(False, message=str(e)[:160], state=_default_state(),
                  auto_start=False, show_checklist=False, checks=[], agents=[],
                  ready_count=0, checkin=[],
                  steps={"env_ok": False, "agent_ok": False,
                         "has_task": False},
                  has_tasks=False, version="", system=_system())


def _clamp_step(v) -> int:
    try:
        return max(1, min(STEPS, int(v)))
    except Exception:
        return 1


def update_state(payload: dict) -> str:
    """引导状态写操作; 只接受白名单 action。"""
    payload = payload if isinstance(payload, dict) else {}
    action = str(payload.get("action") or "").strip()
    if action not in ("start", "step", "skip", "complete", "reset", "choose",
                      "dismiss_checklist", "mark_login", "checkin_prefs",
                      "quick_start"):
        return _j(False, message="未知操作: %s" % (action or "(空)"))
    with _lock:
        state = load_state()
        now = time.time()
        if action == "checkin_prefs":
            prefs = payload.get("items")
            if not isinstance(prefs, dict):
                return _j(False, message="缺少签到设置")
            try:
                import recurring
                opts = recurring.set_checkin_prefs(prefs)
            except Exception as e:
                return _j(False, message=str(e)[:160])
            return _j(True, message="签到设置已保存", checkin=opts,
                      state=state)
        if action == "dismiss_checklist":
            state["checklist_dismissed"] = True
            st = _save_state(state)
            return _j(True, state=st)
        if action == "mark_login":
            agent = str(payload.get("agent") or "").strip()
            if not agent or len(agent) > 60 or not all(
                    c.isalnum() or c in "_-" for c in agent):
                return _j(False, message="缺少或非法的执行体名称")
            logins = dict(state.get("confirmed_logins") or {})
            logins[agent] = now
            state["confirmed_logins"] = logins
            st = _save_state(state)
            return _j(True, message="已记录登录确认", agent=agent, state=st)
        if action == "choose":
            agent = str(payload.get("agent") or "").strip()
            if not agent:
                return _j(False, message="缺少执行体名称")
            try:
                import agent_router
                r = agent_router.set_default(agent)
            except Exception as e:
                r = {"ok": False, "message": str(e)[:160]}
            if not r.get("ok"):
                return _j(False, message=r.get("message") or "设置默认执行体失败")
            state["default_agent"] = agent
            state["updated_ts"] = now
            st = _save_state(state)
            return _j(True, message="已设为默认执行体", agent=agent, state=st)
        if action == "reset":
            st = _default_state()
            st["status"] = "in_progress"
            st["seen_version"] = _version()
            st["started_ts"] = now
            st = _save_state(st)
            return _j(True, message="已重置引导", state=st)
        if action == "start":
            state["status"] = "in_progress"
            state["step"] = _clamp_step(payload.get("step") or state["step"])
            state["seen_version"] = _version()
            if not state.get("started_ts"):
                state["started_ts"] = now
            st = _save_state(state)
            return _j(True, state=st)
        if action == "step":
            state["status"] = "in_progress"
            state["step"] = _clamp_step(payload.get("step") or 1)
            state["seen_version"] = _version()
            if not state.get("started_ts"):
                state["started_ts"] = now
            st = _save_state(state)
            return _j(True, state=st)
        if action == "skip":
            state["status"] = "skipped"
            state["skipped_ts"] = now
            st = _save_state(state)
            return _j(True, message="已跳过新手引导", state=st)
        if action == "quick_start":
            # beta.4 M5: 合并 onboarding POST —— 一次提交默认执行体 + 签到偏好 + 完成引导。
            agent = str(payload.get("agent") or "").strip()
            if not agent:
                return _j(False, message="缺少执行体名称")
            try:
                import agent_router
                r = agent_router.set_default(agent)
            except Exception as e:
                r = {"ok": False, "message": str(e)[:160]}
            if not r.get("ok"):
                return _j(False, message=r.get("message") or "设置默认执行体失败")
            checkin = None
            prefs = payload.get("checkin_prefs")
            if isinstance(prefs, dict) and prefs:
                try:
                    import recurring
                    checkin = recurring.set_checkin_prefs(prefs)
                except Exception as e:
                    return _j(False, message=str(e)[:160])
            state["default_agent"] = agent
            if "entry" in payload:
                state["entry"] = str(payload.get("entry") or "")[:40]
            state["status"] = "done"
            state["step"] = STEPS
            state["completed_ts"] = now
            state["seen_version"] = _version()
            if state.get("started_ts") == 0:
                state["started_ts"] = now
            state["updated_ts"] = now
            st = _save_state(state)
            return _j(True, message="准备完成", agent=agent,
                      checkin=checkin, state=st)
        # complete
        state["status"] = "done"
        state["step"] = STEPS
        state["completed_ts"] = now
        state["seen_version"] = _version()
        if state.get("started_ts") == 0:
            state["started_ts"] = now
        if "default_agent" in payload:
            state["default_agent"] = str(payload.get("default_agent") or "")[:60]
        if "entry" in payload:
            state["entry"] = str(payload.get("entry") or "")[:40]
        st = _save_state(state)
        return _j(True, message="引导已完成", state=st)
