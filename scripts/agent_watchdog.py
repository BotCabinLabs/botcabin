# -*- coding: utf-8 -*-
"""agent_watchdog.py —— 执行体健康巡检 + 登录态提醒(P4, 2026-12-13)。

定位:
  · **只做监控和提醒**, 默认不自动拉起客户端(见下面为什么)。
  · 需要自动拉起时, 在 data/watchdog.json 里显式打开 `auto_launch`, 并受
    「每执行体每小时最多 N 次」预算限制。
  · 登录失效只提醒, 绝不代填凭据、不点系统安全弹窗。

为什么默认不自动拉起:
  · 各驱动在**真正派任务/签到时**已经会自动启动客户端(ensure_*) —— 那是
    "要用才开", 用户预期内;
  · 后台常驻进程每秒/每分钟把 5 个桌面客户端拉起来, 会抢内存/弹窗/干扰
    用户正在做的事, 还可能触发客户端自己的多开保护;
  · 所以默认策略是「发现没开/登录失效 → 控制台提示 + 一键启动」, 自动拉起
    作为可选能力, 由用户显式开启。

状态口径:
  ready       进程在、调试口在(纯 GUI 端只看进程)
  not_running 进程不在
  no_cdp      进程在但调试口没开(需要重启客户端才能被 CDP 驱动)
  login       最近一次失败被归类为 LOGIN_WALL(需要用户去客户端登录)
  unsupported 非 Windows(桌面客户端驱动依赖 win32)或没有探针
"""
from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATUS_FILE = ROOT / "data" / "watchdog_status.json"
CONFIG_FILE = ROOT / "data" / "watchdog.json"

# agent -> (driver module, 进程探针, CDP 探针)
# 探针都用驱动里已有的零依赖函数; 只读, 不启动任何东西。
PROBES = {
    "workbuddy": ("cdp_driver", "wb_running", "cdp_alive"),
    "workbuddy-ai": ("workbuddy_ai_driver", "wb_running", "cdp_alive"),
    "codebuddy": ("codebuddy_driver", "cb_running", "cdp_alive"),
    "trae": ("trae_driver", "trae_running", "cdp_alive"),
    "doubao": ("doubao_driver", "doubao_running", "cdp_alive"),
    "doubaowork": ("doubaowork_driver", "doubao_running", "cdp_alive"),
    "qwenwork": ("qwenwork_gui_driver", "window_alive", None),
}

DEFAULT_CONFIG = {
    "auto_launch": False,       # 默认只提醒; 打开后才自动拉起
    "interval_s": 180,
    "max_launches_per_hour": 2,
    "login_ttl_h": 24,
}

_lock = threading.Lock()
_cache: dict = {"agents": {}, "ts": 0, "launches": {}}


def _read_json(path: Path) -> dict:
    try:
        # Windows 记事本/Set-Content 会写 BOM, 统一 utf-8-sig
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}


def config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    cfg.update(_read_json(CONFIG_FILE))
    return cfg


def _save(status: dict) -> None:
    STATUS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATUS_FILE.with_name("watchdog.tmp.%d" % time.time_ns())
    tmp.write_text(json.dumps(status, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    try:
        tmp.replace(STATUS_FILE)
    except OSError:
        try:
            tmp.unlink()
        except Exception:
            pass


def _call(mod_name: str, fn_name: str):
    import importlib
    mod = importlib.import_module(mod_name)
    fn = getattr(mod, fn_name, None)
    return bool(fn()) if callable(fn) else None


def classify_state(running: bool, cdp, last_code: str,
                   last_age_s: float, login_ttl_h: float = 24.0) -> str:
    """纯函数: 把探针结果 + 最近错误归类成状态(便于单测)。"""
    if (last_code or "").upper() == "LOGIN_WALL" and last_age_s < login_ttl_h * 3600:
        return "login"
    # CDP 能连上就是活着的强证据: 进程名匹配可能漏(如 "WorkBuddy AI.exe" 带空格)
    if cdp is True:
        running = True
    if not running:
        return "not_running"
    if cdp is False:
        return "no_cdp"
    return "ready"


def probe_agent(name: str) -> dict:
    spec = PROBES.get(name)
    if not spec:
        return {"agent": name, "state": "unsupported",
                "running": None, "cdp": None, "detail": "没有探针"}
    mod, run_fn, cdp_fn = spec
    if not sys.platform.startswith("win"):
        return {"agent": name, "state": "unsupported",
                "running": None, "cdp": None,
                "detail": "桌面客户端探针仅支持 Windows"}
    try:
        running = _call(mod, run_fn)
        cdp = _call(mod, cdp_fn) if cdp_fn else None
    except Exception as e:
        msg = str(e)
        # QwenWork 的纯 GUI 探针找不到窗口会抛错; 那等价于"没在运行"
        if "未找到" in msg or "not found" in msg.lower():
            running, cdp = False, None
        else:
            return {"agent": name, "state": "error", "running": None,
                    "cdp": None, "detail": msg[:120]}
    try:
        import agent_errors
        h = (agent_errors.health() or {}).get(name) or {}
        err = h.get("error") or {}
        code = (err or {}).get("code") or ""
        age = time.time() - float(h.get("ts") or 0)
    except Exception:
        code, age = "", 1e9
    state = classify_state(bool(running), cdp, code, age,
                           config().get("login_ttl_h", 24))
    detail = ""
    if state == "no_cdp":
        detail = ("应用正在运行，但尚未开启自动连接；请手动完全退出后重新打开"
                  "（BotCabin 不会自动结束进程）。")
    return {"agent": name, "state": state, "running": bool(running),
            "cdp": cdp, "last_error": code,
            "last_error_age_s": int(age) if age < 1e8 else None,
            "detail": detail}


def _launch_budget_ok(name: str, cfg: dict, now: float | None = None) -> bool:
    now = time.time() if now is None else now
    hist = [t for t in (_cache.get("launches", {}).get(name) or [])
            if now - t < 3600]
    return len(hist) < int(cfg.get("max_launches_per_hour", 2))


def _ensure(name: str) -> str:
    """按 registry 找到驱动的 ensure_* 并调用(会真的启动客户端)。"""
    reg = _read_json(ROOT / "scripts" / "agent_registry.json")
    agents = reg.get("agents", reg)
    spec = agents.get(name) or {}
    mod_map = {"cdp": "cdp_driver", "cb": "codebuddy_driver",
               "trae": "trae_driver", "doubao": "doubao_driver",
               "doubaowork": "doubaowork_driver",
               "qwenwork": "qwenwork_gui_driver"}
    mod_name = mod_map.get(spec.get("driver", ""))
    if name == "workbuddy-ai":
        mod_name = "workbuddy_ai_driver"
    if not mod_name:
        raise RuntimeError("驱动不支持启动: %s" % spec.get("driver"))
    import importlib
    mod = importlib.import_module(mod_name)
    for fn in ("ensure_wb", "ensure_cb", "ensure_trae", "ensure_doubao",
               "ensure_qwenwork", "ensure"):
        f = getattr(mod, fn, None)
        if callable(f):
            return str(f())
    raise RuntimeError("驱动无 ensure 入口")


def tick(now: float | None = None) -> dict:
    """巡检一轮: 探针 → 归类 → (可选)按预算拉起 → 落盘。"""
    now = time.time() if now is None else now
    cfg = config()
    out = {"ts": now, "agents": {}, "launches": dict(_cache.get("launches", {}))}
    for name in PROBES:
        st = probe_agent(name)
        if (cfg.get("auto_launch") and st["state"] in ("not_running", "no_cdp")
                and _launch_budget_ok(name, cfg, now)):
            try:
                st["launch"] = {"ok": True, "detail": _ensure(name)[:120]}
                out["launches"].setdefault(name, []).append(now)
                # 拉起后再探一次, 状态尽量反映真实
                st.update(probe_agent(name))
            except Exception as e:
                st["launch"] = {"ok": False, "detail": str(e)[:160]}
        out["agents"][name] = st
    out["launches"] = {k: [t for t in v if now - t < 3600]
                       for k, v in out["launches"].items()}
    with _lock:
        _cache.clear()
        _cache.update(out)
        _save(out)
    return out


def status() -> dict:
    if _cache.get("ts"):
        return dict(_cache)
    disk = _read_json(STATUS_FILE)
    return disk if disk.get("agents") else {"ts": 0, "agents": {}}


def attention() -> list[dict]:
    """需要用户处理的项(给控制台横幅用)。"""
    out = []
    for name, st in (status().get("agents") or {}).items():
        if st.get("state") in ("not_running", "no_cdp", "login", "error"):
            out.append({"agent": name, "state": st.get("state"),
                        "detail": st.get("detail") or ""})
    return out


_worker: threading.Thread | None = None


def start_worker(interval_s: float | None = None) -> None:
    """后台巡检线程(桥进程内跑; 首轮延迟 30s, 避开启动高峰)。"""
    global _worker
    if _worker and _worker.is_alive():
        return
    iv = float(interval_s or config().get("interval_s", 180))

    def loop():
        time.sleep(30)
        while True:
            try:
                tick()
            except Exception:
                pass
            time.sleep(iv)

    _worker = threading.Thread(target=loop, daemon=True, name="agent-watchdog")
    _worker.start()
