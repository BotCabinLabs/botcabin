# -*- coding: utf-8 -*-
"""agent_router.py —— 任务路由器(v0.9)。

职责:把过闸(gate_task)后的任务按 agent_registry.json 分发给对应执行体,
并回收结果。当前注册:workbuddy(CDP 驱动);CLI 执行体(opencode 等)v1.0 接入。

设计原则(multi-agent-lean-architecture.md):
  - 差异=数据:新执行体只需在 registry 加一个条目;
  - 桥=投递+回传:不做任务拆分/编排;
  - 单并发:每个执行体同一时刻一条任务(WB 单会话限制)。
"""
from __future__ import annotations

import copy
import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REGISTRY_FILE = Path(__file__).resolve().parent / "agent_registry.json"
TELEMETRY_FILE = Path(__file__).resolve().parent.parent / "data" / "model_telemetry.jsonl"
# 续发 worker 的跨进程互斥锁文件(桥进程与 relay 守护各有一个 worker, 同一轮只能有一个在跑)
FOLLOWUP_LOCK_FILE = ROOT / "data" / "followup_worker.lock"
try:
    from cdp_driver import _dbg  # 调试日志:追加 data/bridge.log
except Exception:
    def _dbg(msg):
        pass
try:
    import task_state  # 任务状态机(权威状态源,v1.1.0)
except Exception:
    task_state = None
try:
    import model_catalog  # 模型参数目录: 上下文/输入上限/按上下文择模(2026-12-13)
except Exception:
    model_catalog = None
import wb_family  # WorkBuddy 国内版/国际版执行体与驱动选择

_lock = threading.Lock()
_busy: dict[str, bool] = {}
_busy_owner: dict[str, str] = {}
_busy_tasks: dict[str, set[str]] = {}
_stopped_tasks: set[str] = set()  # 已被用户 stop 的 task_id，防止分叉自动应答再投
_busy_lock = threading.Lock()


def _mark_task_stopped(task_id: str) -> None:
    with _busy_lock:
        _stopped_tasks.add(task_id)
        if len(_stopped_tasks) > 512:
            _stopped_tasks.clear()
            _stopped_tasks.add(task_id)


def _clear_task_stopped(task_id: str) -> None:
    with _busy_lock:
        _stopped_tasks.discard(task_id)


def _try_claim_busy(agent: str, task_id: str = "", allow_parallel: bool = False) -> bool:
    """占用执行体忙标志（B4-37：busy 按 task_id 集合归属）。

    默认保持串行语义（handoff/follow_up/review 等同时只允许一个回合）；
    仅 _deliver_impl 对并行执行体（WB/豆包）传 allow_parallel=True 追加任务。
    """
    with _busy_lock:
        already = bool(_busy.get(agent))
        if already and not (allow_parallel and agent in _PARALLEL_AGENTS):
            return False
        _busy[agent] = True
        tid = str(task_id or "")
        if tid:
            _busy_tasks.setdefault(agent, set()).add(tid)
            if not _busy_owner.get(agent):
                _busy_owner[agent] = tid
        return True


def _release_busy(agent: str, task_id: str | None = None) -> None:
    """释放 busy 归属；有 task_id 时只移除自己，空集合才清 busy。"""
    with _busy_lock:
        tid = str(task_id) if task_id is not None else ""
        if tid:
            tasks = _busy_tasks.get(agent)
            if tasks is not None:
                tasks.discard(tid)
                if tasks:
                    if _busy_owner.get(agent) not in tasks:
                        _busy_owner[agent] = next(iter(tasks))
                    return
                _busy_tasks.pop(agent, None)
            else:
                # 兼容旧代码/直接写 _busy 的路径：owner 不是自己时不要误清
                owner = _busy_owner.get(agent)
                if owner and owner != tid:
                    return
        else:
            _busy_tasks.pop(agent, None)
        _busy[agent] = False
        _busy_owner.pop(agent, None)


def _has_other_busy_owner(agent: str, task_id: str) -> bool:
    """该执行体是否还有 task_id 之外的任务在占用（诊断/分叉守卫用）。"""
    with _busy_lock:
        tasks = _busy_tasks.get(agent)
        if tasks:
            return any(t != task_id for t in tasks)
        owner = _busy_owner.get(agent)
        return bool(_busy.get(agent) and owner and owner != task_id)


_TASK_META: dict[str, dict] = {}  # task_id -> {agent, complexity, model}(观测记录用)
_fu_worker = None  # FollowUpWorker 单例(FR-C03)
_fu_wake = threading.Event()   # 有新跟进入队 → 立刻唤醒 worker(不等 30s 周期)


def kick_follow_up_worker() -> None:
    """控制台/接口刚入队一条跟进: 让续发 worker 马上跑一轮(2026-12-14)。"""
    _fu_wake.set()


def _remember_cli_session(task_id: str, ad) -> str:
    """把 CLI 适配器刚完成会话的 session_id 落到任务 meta，供续发/重启后续接。"""
    try:
        drv = getattr(ad, "driver", None)
        fn = getattr(drv, "last_session_id", None)
        sid = str(fn() or "") if callable(fn) else ""
        if sid and task_state is not None:
            task_state.set_meta(task_id, "session_id", sid)
        return sid
    except Exception:
        return ""


def _mark_version_untested(task_id: str, agent: str) -> None:
    """版本同步(2026-12-22): 执行体版本不在实测基线内时非阻断标记任务与事件。

    普通派发/接力/对比/分叉种子续接都调用；异常吞掉，不影响主流程。
    """
    try:
        if task_state is None or not task_id or not agent:
            return
        import agent_versions as _av
        comp = _av.compat_for(agent)
        if comp.get("state") in ("tested", "missing") \
                or not (comp.get("version") or ""):
            return
        task_state.set_meta(task_id, "version_untested", {
            "agent": agent,
            "version": comp.get("version"),
            "tested_version": comp.get("tested_version"),
            "state": comp.get("state"),
            "note": comp.get("note") or "",
        })
        task_state.add_event(
            task_id, "version", "执行体版本未验证",
            "%s: 当前 %s（基线 %s），按兼容模式尝试" % (
                agent, comp.get("version"),
                comp.get("tested_version") or "未登记"))
    except Exception:
        pass

# 执行体状态探测会逐个连本机 CDP 端口；应用未开时每次 connect 可能要等满
# 超时。串行探测 6~8 个执行体会把「执行体」页拖到 10s+。
# 这里并行探测 + 10s 缓存：首次最慢约等于单个 driver 的超时，之后秒开。
_OVERVIEW_TTL = 10.0
_overview_cache: dict = {"ts": 0.0, "payload": None, "refreshing": False,
                         "gen": 0}
_overview_lock = threading.Lock()
_overview_refresh_lock = threading.Lock()
_DRIVER_MODS = {"cdp": "cdp_driver", "cb": "codebuddy_driver",
                "trae": "trae_driver",
                "doubao": "doubao_driver",
                "doubaowork": "doubaowork_driver",
                "qwenwork": "qwenwork_gui_driver",
                "cli": "cli_driver", "cli_doubao": "cli_driver",
                "openai_compat": "openai_compat_driver",
                "opencode": "opencode_driver"}


def invalidate_overview_cache() -> None:
    with _overview_lock:
        _overview_cache["ts"] = 0.0
        _overview_cache["payload"] = None
        _overview_cache["gen"] = int(_overview_cache.get("gen") or 0) + 1

_REGISTRY_CACHE: dict = {"key": None, "data": None}
_REGISTRY_CACHE_LOCK = threading.Lock()


def invalidate_registry_cache() -> None:
    """清空路由注册表缓存，并联动清空适配层默认模型缓存（E7/A3）。"""
    with _REGISTRY_CACHE_LOCK:
        _REGISTRY_CACHE["key"] = None
        _REGISTRY_CACHE["data"] = None
    try:
        import agent_adapter as _aa
        _aa.invalidate_registry_cache()
    except Exception:
        pass


def _registry_sig() -> tuple:
    """registry 缓存键：agent_registry.json (path, mtime_ns, size) + 插件覆盖层签名。

    插件层保留原有 5s 轮询热插拔语义（先走 load_plugins 自身的缓存检查，再把
    _cache_ts 与插件开关覆盖文件 STATE_FILE 的 mtime 纳入键）。
    """
    try:
        st = REGISTRY_FILE.stat()
        base = (str(REGISTRY_FILE), st.st_mtime_ns, st.st_size)
    except OSError:
        base = (str(REGISTRY_FILE), 0, 0)
    try:
        import agent_plugin as _ap
        _ap.load_plugins()
        sf = _ap.STATE_FILE
        sst = sf.stat() if sf.is_file() else None
        plug = (str(sf), sst.st_mtime_ns if sst else 0,
                float(getattr(_ap, "_cache_ts", 0.0) or 0.0))
    except Exception:
        plug = ("", 0, 0.0)
    return base + (plug,)


def _registry() -> dict:
    """内置 agent_registry.json + plugins/*.plugin.json 合并(内置同名优先)。

    插排机制(v2,2026-11-26):新执行体丢一个 manifest 进 plugins/ 即注册,
    带缓存自动重载,免重启守护。
    E7/A3: 按 (path, mtime_ns, size) + 插件签名做进程内缓存，返回深拷贝避免
    调用方原地修改污染缓存；缓存重载/显式失效时联动适配层默认模型缓存。
    """
    key = _registry_sig()
    with _REGISTRY_CACHE_LOCK:
        ent = _REGISTRY_CACHE
        if ent["data"] is not None and ent["key"] == key:
            return copy.deepcopy(ent["data"])
    try:
        data = json.loads(REGISTRY_FILE.read_text(encoding="utf-8"))
        builtin = data if isinstance(data, dict) else {}
    except Exception:
        builtin = {}
    try:
        import agent_plugin
        merged = agent_plugin.merged_registry(builtin)
    except Exception:
        merged = builtin
    with _REGISTRY_CACHE_LOCK:
        _REGISTRY_CACHE["key"] = key
        _REGISTRY_CACHE["data"] = merged
    try:
        import agent_adapter as _aa
        _aa.invalidate_registry_cache()
    except Exception:
        pass
    return copy.deepcopy(merged)


def registered_agents() -> list[str]:
    return [k for k, v in _registry().items() if v.get("enabled")]


def default_agent() -> str:
    reg = _registry()
    for k, v in reg.items():
        if v.get("enabled") and v.get("default"):
            return k
    enabled = registered_agents()
    return enabled[0] if enabled else "workbuddy"


def set_enabled(agent: str, enabled: bool) -> dict:
    """启用/禁用执行体的路由开关(写 registry;不做进程启停管理)。

    保护:不允许禁用最后一个启用的执行体(否则语音任务无去处)。
    修正(2026-12-05): 此前把**合并后的全量 registry**(含插件追加项)整体
    回写进内置文件 —— 插件条目被固化进内置表并反过来遮蔽插件 manifest,
    导致插件中心的开关成了假开关(doubaox 实锤)。现改为:
      插件执行体 → 写 manifest 开关(agent_plugin.set_plugin_enabled);
      内置执行体 → 只写内置条目(剔除 plugin 标记项), 不再污染。
    """
    reg = _registry()
    if agent not in reg:
        return {"ok": False, "message": f"执行体 {agent} 未注册"}
    if not enabled:
        others = [k for k, v in reg.items() if k != agent and v.get("enabled")]
        if not others:
            return {"ok": False, "message": "至少保留一个启用的执行体"}
    try:
        import agent_plugin as _ap
        if agent in _ap.load_plugins():
            res = _ap.set_plugin_enabled(agent, enabled)
            if res.get("ok"):
                invalidate_overview_cache()
                invalidate_registry_cache()
            return res
    except Exception:
        pass
    try:
        data = json.loads(REGISTRY_FILE.read_text(encoding="utf-8")) or {}
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    builtin = {k: v for k, v in data.items()
               if not (isinstance(v, dict) and v.get("plugin"))}
    if agent not in builtin:
        return {"ok": False, "message": f"执行体 {agent} 不在内置注册表"}
    builtin[agent]["enabled"] = bool(enabled)
    try:
        REGISTRY_FILE.write_text(json.dumps(builtin, ensure_ascii=False, indent=2),
                                 encoding="utf-8")
        invalidate_overview_cache()
        invalidate_registry_cache()
        return {"ok": True, "agent": agent, "enabled": bool(enabled)}
    except Exception as e:
        return {"ok": False, "message": f"写入失败:{e}"}


def set_default(agent: str) -> dict:
    """设置默认执行体(首次引导/执行体页)。

    内置执行体 → 写内置 registry 的 default(并清除插件默认标记);
    插件执行体 → 启用 manifest 并写 default=true, 同时清掉内置/其它插件 default,
                  让路由、引导和执行体页显示同一个默认(仍不把插件固化进内置表)。
    选默认时一并启用该执行体, 不清掉其它执行体的启用状态。
    """
    name = str(agent or "").strip().lower()
    reg = _registry()
    if name not in reg:
        return {"ok": False, "message": f"执行体 {name} 未注册"}
    try:
        data = json.loads(REGISTRY_FILE.read_text(encoding="utf-8")) or {}
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    builtin = {k: v for k, v in data.items()
               if not (isinstance(v, dict) and v.get("plugin"))}

    is_plugin = False
    try:
        import agent_plugin as _ap
        is_plugin = name in _ap.load_plugins()
    except Exception:
        is_plugin = False

    if is_plugin:
        try:
            import agent_plugin as _ap
            # 先清掉内置默认(保留 enabled 状态), 再启用并设为插件默认
            if builtin:
                for k, v in builtin.items():
                    if isinstance(v, dict):
                        v["default"] = False
                REGISTRY_FILE.write_text(
                    json.dumps(builtin, ensure_ascii=False, indent=2),
                    encoding="utf-8")
            _ap.set_plugin_enabled(name, True)
            res = _ap.set_plugin_default(name, True)
            if not res.get("ok"):
                return res
            invalidate_overview_cache()
            invalidate_registry_cache()
            return {"ok": True, "agent": name, "message": "已设为默认执行体",
                    "plugin": True}
        except Exception as e:
            return {"ok": False, "message": f"写入失败:{e}"}

    if name not in builtin or not isinstance(builtin.get(name), dict):
        return {"ok": False, "message": f"执行体 {name} 不在内置注册表"}
    for k, v in builtin.items():
        if isinstance(v, dict):
            v["default"] = (k == name)
    builtin[name]["enabled"] = True
    try:
        REGISTRY_FILE.write_text(json.dumps(builtin, ensure_ascii=False, indent=2),
                                 encoding="utf-8")
        try:
            import agent_plugin as _ap
            _ap.clear_plugin_defaults()
        except Exception:
            pass
        invalidate_overview_cache()
        invalidate_registry_cache()
        return {"ok": True, "agent": name, "message": "已设为默认执行体"}
    except Exception as e:
        return {"ok": False, "message": f"写入失败:{e}"}


def _probe_entry(entry: dict, r: dict) -> dict:
    """探测单个执行体的运行状态；失败时保留 entry 并标记未探测。"""
    if not entry["enabled"]:
        return entry
    drv = entry["driver"]
    try:
        if drv == "cdp":
            entry["status"] = wb_family.driver_for(entry.get("name")).wb_visibility()
            entry["probed"] = True
        elif drv == "cb":
            from codebuddy_driver import cb_running, cdp_alive
            entry["status"] = {
                "running": cb_running(),
                "cdp": cdp_alive(timeout=0.8),
                "visible": cb_running(),  # CB 常驻可见窗口
            }
            entry["probed"] = True
        elif r.get("plugin"):
            # 插件执行体: generic_cdp 走通用驱动探状态; module:x 自定义驱动
            # 若实现了 visibility() 也在这里探(以前漏了 → DSH 没有状态)。
            try:
                import importlib
                import agent_plugin
                mod_name = agent_plugin.driver_module_name(r)
                if mod_name:
                    mod = importlib.import_module(mod_name)
                    if hasattr(mod, "visibility"):
                        entry["status"] = mod.visibility()
                        entry["probed"] = True
                else:
                    from cdp_generic_driver import get_driver
                    entry["status"] = get_driver(r).visibility()
                    entry["probed"] = True
            except Exception:
                pass
        else:
            mod_name = _DRIVER_MODS.get(drv)
            if mod_name:
                import importlib
                mod = importlib.import_module(mod_name)
                if hasattr(mod, "visibility"):
                    entry["status"] = mod.visibility()
                    entry["probed"] = True
    except Exception:
        pass
    return entry


def _overview_with_busy(payload: dict, *, stale: bool = False,
                        age: float = 0.0) -> dict:
    out = copy.deepcopy(payload)
    for a in out.get("agents", []):
        a["busy"] = bool(_busy.get(a.get("name")))
    if stale:
        out["stale"] = True
        out["age_s"] = round(max(0.0, age), 1)
    return out


def _build_overview_payload() -> dict:
    reg = _registry()
    default = default_agent()
    agents = []
    probes = []
    for name, r in reg.items():
        entry = {
            "name": name,
            "driver": r.get("driver", ""),
            "enabled": bool(r.get("enabled")),
            "default": bool(r.get("default")),
            "model_prefix": r.get("model_prefix", ""),
            "description": r.get("description", ""),
            "busy": bool(_busy.get(name)),
            "probed": False,
        }
        agents.append(entry)
        if entry["enabled"]:
            probes.append((entry, r))

    if probes:
        # 线程数封顶 8，避免插件很多时开过多 socket。
        with ThreadPoolExecutor(max_workers=min(8, len(probes)),
                                 thread_name_prefix="agent-probe") as pool:
            list(pool.map(lambda pair: _probe_entry(pair[0], pair[1]), probes))
    return {"agents": agents, "default": default}


def _refresh_overview_sync() -> dict:
    """同步探测并写缓存；并发调用会串行化并在拿到锁后复用新缓存。"""
    with _overview_refresh_lock:
        with _overview_lock:
            cached = _overview_cache.get("payload")
            age = time.monotonic() - float(_overview_cache.get("ts") or 0.0)
            gen = int(_overview_cache.get("gen") or 0)
            if cached and age < _OVERVIEW_TTL:
                return _overview_with_busy(cached)
        payload = _build_overview_payload()
        with _overview_lock:
            if int(_overview_cache.get("gen") or 0) == gen:
                _overview_cache["ts"] = time.monotonic()
                _overview_cache["payload"] = copy.deepcopy(payload)
            _overview_cache["refreshing"] = False
        return payload


def _overview_background_refresh() -> None:
    try:
        _refresh_overview_sync()
    except Exception:
        pass
    finally:
        with _overview_lock:
            _overview_cache["refreshing"] = False


def agents_overview() -> dict:
    """全部执行体的注册信息 + 运行状态(配置页「执行体」卡数据源)。

    状态探测只做本机只读 visibility；多个执行体并行探测，结果缓存 10 秒。
    缓存过期时先返回 stale 快照并后台单飞刷新（stale-while-revalidate），
    避免首页/执行体页在慢探测期间被阻塞；首次冷读仍需等待一次探测。
    """
    now = time.monotonic()
    with _overview_lock:
        cached = _overview_cache.get("payload")
        age = now - float(_overview_cache.get("ts") or 0.0)
        if cached and age < _OVERVIEW_TTL:
            return _overview_with_busy(cached)
        if cached:
            if not _overview_cache.get("refreshing"):
                _overview_cache["refreshing"] = True
                threading.Thread(target=_overview_background_refresh,
                                 daemon=True,
                                 name="agent-overview-refresh").start()
            return _overview_with_busy(cached, stale=True, age=age)
    return _refresh_overview_sync()


# 话题句 vs 指令句(2026-12-18 F-ROUTE-03): 「写一篇关于豆包的介绍/比较 Trae 和
# Cursor/如何安装 OpenCode」只是正文主题，不该被当成点名执行体；只有出现明确的
# 指派子句(用/让/交给/use/ask …)时才按点名路由。
_TOPIC_START_RE = re.compile(
    r"^\s*(?:(?:请|麻烦|帮我)\s*)?"
    r"(?:写一篇关于|写一篇|写一份关于|介绍(?:一下|下)?|比较|对比|"
    r"分析(?:一下)?|说明(?:一下)?|如何|怎么|怎样|安装|什么是|有哪些|"
    r"说说|讲讲|学一下|了解|查一下|research|compare|how\s+to\s+install|"
    r"what\s+is|introduction\s+to|write\s+(?:an?\s+)?(?:intro|introduction|"
    r"article|report)\s+about)", re.I)
_DIRECTIVE_CLAUSE_RE = re.compile(
    r"(?:^|[，,。;；\n])\s*(?:(?:请|麻烦|帮我)\s*)?"
    r"(?:用|使用|让|叫|交给|找|由|通过)\s*"
    r"[^，,。;；\n]{1,24}?"
    r"(?:帮|来|去|做|写|跑|处理|总结|调试|整理|继续|看|改|生成|分析|"
    r"检查|执行|完成|回答|回复|学习|翻译|画|设计|试)"
    r"|(?:^|[，,。;；\n])\s*(?:use|ask|let|have|tell|route\s+to|send\s+to)\s+"
    r"[a-z0-9][a-z0-9 _-]{0,24}?"
    r"(?:\s+to|for|help|do|write|run|check|fix|summarize|continue)", re.I)


def _is_topic_mention(text: str) -> bool:
    """文本以介绍/比较/教程等话题句式开头且无明确指派子句 → 不按产品名路由。"""
    t = (text or "").strip()
    if not t or not _TOPIC_START_RE.match(t):
        return False
    return not _DIRECTIVE_CLAUSE_RE.search(t)


def _infer_agent(text: str) -> str:
    """任务文本点名执行体时路由给点名者(v1.0.2):「让 CodeBuddy …」由 CB 本体
    执行,不再由默认执行体代劳;未点名走默认。点名者未启用时回退默认,不拒单。
    ASR 变体(v1.0.3):cobody/code boddy/扣德巴迪 等听写走样照样命中。
    v1.0.4:Trae 点名(ASR 常把 Trae 听成「车/踹/tar」等)。
    v1.1.1:Qoder 点名(「扣德/寇德」两字单独出现判 Qoder;三字「扣德巴迪」
    判 CodeBuddy —— 检查顺序:先 CB 长词,再 Qoder 短词,长词优先防误吞)。
    v1.1.2 词边界(v1.1.2 实测事故:「打开 .../trae_check.ps1」这类**文件名**
    曾被当成点名 Trae,把委托任务路由给了 Trae):英文名前后必须是边界,
    路径/文件名形态(trae_driver.py、trae-check.ps1、qoder_driver)不触发。
    v1.1.5(F-ROUTE-03): 话题句(介绍/比较/如何安装某产品)不误当点名。
    """
    t = (text or "").lower()
    reg = _registry()
    if _is_topic_mention(text):
        return default_agent()
    # 插件执行体点名(v2 插排机制):manifest.match 规则(en 词边界/zh/asr 子串)
    try:
        import agent_plugin
        for pname, m in agent_plugin.load_plugins().items():
            pr = reg.get(pname) or {}
            if pr.get("enabled") and agent_plugin.match_agent(m, text):
                return pname
    except Exception:
        pass
    boundary = r"(?<![a-z0-9])(%s)(?![a-z0-9_\-])"
    # WorkBuddy 点名(2026-12-18 补齐缺失规则):英文名/空格变体/常见听写走样。
    # 豆包工作(DoubaoWork) 点名必须排在豆包之前: 「豆包工作」包含「豆包」。
    if (re.search(boundary % r"doubaowork|doubao work|doubao-work", t)
            or "\u8c46\u5305\u5de5\u4f5c" in t) \
            and (reg.get("doubaowork") or {}).get("enabled"):
        return "doubaowork"
    # 国际版(WorkBuddy AI)必须先于国内版判断：文本里含 "workbuddy ai"/
    # "workbuddyai"/"workbuddy 国际版" 时不能被泛化的 workbuddy 抢走。
    if (re.search(boundary % r"workbuddy[\s-]?ai|workbuddyai", t)
            or ("workbuddy" in t and ("国际版" in t or "international" in t))) \
            and (reg.get("workbuddy-ai") or {}).get("enabled"):
        return "workbuddy-ai"
    if (re.search(boundary % r"workbuddy(?![\s-]?ai)|work buddy|workbudy", t)
            or "\u6c83\u514b\u5df4\u8fea" in t
            or "\u6c83\u5df4\u8fea" in t) \
            and (reg.get("workbuddy") or {}).get("enabled"):
        return "workbuddy"
    # 千问办公(QwenWork)点名(2026-12-18 补齐):中英文产品名。
    if (re.search(boundary % r"qwenwork|qwen work|qianwen work|qwenworkcn", t)
            or "\u5343\u95ee\u529e\u516c" in t) \
            and (reg.get("qwenwork") or {}).get("enabled"):
        return "qwenwork"
    if (re.search(boundary % r"codebuddy|code buddy|cobody|code boddy", t)
            or "\u6263\u5fb7\u5df4\u8fea" in t or "\u5bc7\u5fb7\u5df4\u8fea" in t) \
            and (reg.get("codebuddy") or {}).get("enabled"):
        return "codebuddy"
    if (re.search(boundary % r"trae", t)
            or "\u7fe0\u6ce2" in t or "\u8e29\u96f7" in t) \
            and (reg.get("trae") or {}).get("enabled"):
        return "trae"
    # 豆包点名(v1.1.4):「豆包」「doubao」;ASR 变体「豆宝/都包」
    # 显式提到「豆包工作/doubao work」但豆包工作未启用时，不再误路由到豆包。
    _mentions_work = ("\u8c46\u5305\u5de5\u4f5c" in (text or "")
                      or re.search(boundary % r"doubaowork|doubao work|doubao-work", t))
    if not _mentions_work and (
            re.search(boundary % r"doubao", t)
            or "\u8c46\u5305" in t or "\u8c46\u5b9d" in t or "\u90fd\u5305" in t) \
            and (reg.get("doubao") or {}).get("enabled"):
        return "doubao"
    return default_agent()


# ---------------- 任务复杂度 → 模型选型(v1.1.1) ----------------
#
# 实测 WB 模型清单(2026-11-24 CDP 枚举,含价格倍率):
#   免费/极低档: Hy4 flash 0.00x(限时免费) / GLM-5.3-Flash 0.08x / Space-Bunny 0.08x
#               / MiniMax-M3.1-Flash 0.08x / Xiaomi MiMo-V2.6-Pro 0.13x
#   中档:       DeepSeek-V4.1-Flash 0.11x / Step-5-Preview 0.33x / Hy4 0.29x / GLM-5.3 0.69x
#   高档:       Kimi-K3.1-Pro 0.97x / Kimi-K2.8-Preview 0.77x / DeepSeek-V4-Pro 0.51x
#               / GLM-5.2 0.79x / Kimi-K3 1.62x
# 选型原则: 简单任务零消耗(免费档);复杂任务按能力挑中高档,价格可接受即选;
#           点名模型(「用 Kimi 做…」)直接尊重用户指定。

# 简单任务特征: 单一动作/单文件/无依赖链
_SIMPLE_MARKERS = ("打开", "几点", "几号", "今天", "现在", "新建文件夹",
                   "新建一个文件夹", "截图", "打开文件", "念一下", "搜索",
                   "查一下", "翻译", "朗读", "音量", "关机前确认", "时间")
# 复杂任务特征: 多步/多文件/工程性/设计性/长链路
# v1.1.3 扩充(实测漏判:「做一个单文件网页」被判 medium): 交付物类词 + 约束动词计数。
_COMPLEX_MARKERS = ("实现", "重构", "设计", "分析", "完整", "全部", "所有", "部署", "上线",
                    "主页", "网站", "页面", "网页", "项目", "工程", "测试用例", "矩阵", "规划",
                    "调研", "报告", "总结成文", "批量", "遍历", "调试", "修复并", "更新",
                    "改造", "生成", "编写", "开发", "工具", "组件", "表单", "图表",
                    "可视化", "接口", "api", "爬取", "解析", "统计", "上传", "下载")
# 约束动词: 一句话里对交付物提出多项要求(要求/需要/支持/处理/确保/包含)时,
# 即使没有复杂词也按 complex 处理 —— "做一个X,要求A、B、C" 是典型工程任务。
_CONSTRAINT_MARKERS = ("要求", "需要", "支持", "处理", "确保", "包含")
# 中间档特征: 单文件多步,或涉及代码
_MEDIUM_MARKERS = ("脚本", "代码", "函数", "修复", "改一下", "调整", "优化", "写一个")


def _estimate_complexity(text: str) -> str:
    """粗估任务复杂度: simple / medium / complex。

    规则简明可解释(不做 LLM 打分,避免额外消耗):
    - 命中复杂词 ≥2 个,或文本长 >120 字,或含步骤序号 → complex
    - 命中简单词且无复杂词 → simple
    - 其余 → medium
    """
    t = text or ""
    tl = t.lower()
    n_complex = sum(1 for w in _COMPLEX_MARKERS if w in tl)
    n_medium = sum(1 for w in _MEDIUM_MARKERS if w in tl)
    n_simple = sum(1 for w in _SIMPLE_MARKERS if w in tl)
    n_constraint = sum(1 for w in _CONSTRAINT_MARKERS if w in t)
    has_steps = ("1." in t or "①" in t or "第一步" in t)
    if n_complex >= 2 or len(t) > 120 or has_steps:
        return "complex"
    if n_complex >= 1 and (n_medium or len(t) > 60):
        return "complex"
    # v1.1.3: 交付物类任务 + 多项约束 → complex(实测漏判修复)
    if n_complex >= 1 and n_constraint >= 2:
        return "complex"
    if n_constraint >= 3:
        return "complex"
    # 口算/常识快问快答(v1.1.5 实测修复:「豆包 7+8=几」零标记词会落 medium,
    # 导致豆包链错过 Lite 免费档):纯算式或「=几」且无任何复杂/中等词 → simple
    import re as _re
    if n_complex == 0 and n_medium == 0 and (
            _re.search(r"\d+\s*[+\-*/×÷]\s*\d+", t) or "=几" in t or "等于几" in t):
        return "simple"
    if n_simple >= 1 and n_complex == 0 and n_medium == 0:
        return "simple"
    if n_medium >= 1 or n_complex == 1:
        return "medium"
    return "medium"


# ---------------- 超时分级(KI-20261220-04, 2026-12-20) ----------------
# 实测: CodeBuddy 调研任务 300s 超时即丢结果、千问办公数据管道 238s 贴线。注册表单一
# timeout 对长输出/多步开发偏紧, 一律拉长又会拖慢挂死任务的失败反馈。这里按任务档位
# 给出可解释的超时, 并把档位证据记到任务上(控制台/排障能看到“这单给了多久、为什么”)。
_LONG_OUTPUT_MARKERS = ("调研", "研究报告", "统计", "排行榜", "榜单", "前 50", "前50",
                        "top 50", "top50", "详细报告", "完整报告", "对比分析", "全网")
TIMEOUT_ENV = "BOTCABIN_TASK_TIMEOUT_SCALE"


def _env_timeout_scale() -> float:
    try:
        v = float(os.environ.get(TIMEOUT_ENV, "1") or 1)
    except (TypeError, ValueError):
        return 1.0
    return min(max(v, 0.1), 5.0)


def _num_or(reg: dict, key: str, default: float) -> float:
    try:
        v = float(reg.get(key, default))
    except (TypeError, ValueError):
        return default
    return default if v != v or v <= 0 else v


def task_timeout(reg: dict, text: str, agent: str = "") -> tuple[float, dict]:
    """按任务档位给出执行超时(秒)与档位证据。

    档位(显式规则, 不做 LLM 打分):
      long    正文 > 1500 字, 或命中长输出类词(调研/报告/统计/榜单…) → base × 2.0
      complex 多步骤/长文本开发任务(_estimate_complexity == complex)  → base × 1.5
      base    其余                                               → base
    可配置: 注册表 timeout_long_factor / timeout_complex_factor / timeout_scale / timeout_max;
    环境变量 BOTCABIN_TASK_TIMEOUT_SCALE(0.1~5)整体缩放, 临时加长不用改代码。
    """
    base = max(30.0, _num_or(reg, "timeout", 180.0))
    t = text or ""
    tl = t.lower()
    if len(t) > 1500 or any(m in tl for m in _LONG_OUTPUT_MARKERS):
        tier = "long"
        factor = _num_or(reg, "timeout_long_factor", 2.0)
    elif _estimate_complexity(t) == "complex":
        tier = "complex"
        factor = _num_or(reg, "timeout_complex_factor", 1.5)
    else:
        tier, factor = "base", 1.0
    scale = _num_or(reg, "timeout_scale", 1.0) * _env_timeout_scale()
    cap = max(60.0, _num_or(reg, "timeout_max", 1800.0))
    eff = max(30.0, min(cap, base * factor * scale))
    return eff, {"base": base, "tier": tier, "factor": factor,
                 "scale": round(scale, 3), "effective": round(eff, 1),
                 "chars": len(t), "agent": agent or ""}


def _record_timeout_tier(task_id: str, info: dict, key: str = "timeout_tier") -> None:
    if task_state is None:
        return
    try:
        task_state.set_meta(task_id, key, info)
    except Exception:
        pass


# 每档的候选模型(按性价比排序: 能力达标的前提下选便宜的)
# 能力依据(公开基准的大盘认知,非精确评测):
#   - DeepSeek-V4-Pro: 代码/综合强,0.51x 性价比高 → complex 首选
#   - Kimi-K3.1-Pro: 长上下文/写作强,0.97x → complex 备选(长文档任务)
#   - GLM-5.2: 均衡,0.79x → complex 兜底
#   - DeepSeek-V4.1-Flash: 代码小任务快且便宜,0.11x → medium 首选
# 价格倍率(2026-11-24 已从模型下拉 UI 枚举核验): 见 wb_tasks/model_calib/ 报告。
# 校准修正(2026-11-24,价格驱动;质量实测因模型切换失效待人工补跑):
#   - medium 第 2/3 位对调: Step-5-Preview(0.33x) 提到 GLM-5.3(0.69x) 之前,消除价格倒挂
#   - complex 第 3/4 位对调: Kimi-K2.8-Preview(0.77x) 提到 GLM-5.2(0.79x) 之前(影响微小)
_MODEL_TIERS = {
    "simple": ["Hy4 flash", "GLM-5.3-Flash", "Space-Bunny", "MiniMax-M3.1-Flash"],
    "medium": ["DeepSeek-V4.1-Flash", "Step-5-Preview", "GLM-5.3"],
    "complex": ["DeepSeek-V4-Pro", "Kimi-K3.1-Pro", "Kimi-K2.8-Preview", "GLM-5.2"],
}


# ---------------- 任务类型 → 模型（2026-12-12 起，与复杂度正交） ----------------
# 复杂度回答"要多强"，任务类型回答"谁更擅长"：代码任务优先代码强的档，写作
# 优先长文强的档。只有 complex 才走 by_task（普通任务仍按价格优先），避免日常
# 小事被路由到贵档。规则显式可读，不做 LLM 打分（不额外消耗额度）。
_TASK_TYPES = (
    ("translation", ("翻译", "translate", "译成", "英文版")),
    ("extraction", ("提取", "抽取", "整理成", "转成", "json", "字段", "识别",
                    "统计", "表格")),
    ("code", ("代码", "函数", "脚本", "重构", "调试", "bug", "报错", "接口",
              "api", "实现", "算法", "sql", "正则", "单元测试", "编译", "类",
              "组件", "前端", "后端", "数据库")),
    ("long_context", ("长文", "全文", "附件", "pdf", "文档里", "这份资料",
                      "报告里", "通读", "总结这份")),
    ("writing", ("写", "文案", "说明", "报告", "总结", "润色", "邮件", "介绍",
                 "短文", "文章", "标题", "推广", "演讲稿", "文案稿")),
    ("reasoning", ("计算", "多少", "推理", "逻辑", "证明", "分析", "对比",
                   "评估", "方案", "为什么", "原因")),
)


def classify_task_type(text: str) -> str:
    """按关键词判定任务类型（code/writing/reasoning/extraction/
    translation/long_context/general）。顺序即优先级：翻译→抽取→代码→长文→
    写作→推理。只用于复杂任务的模型倾向，普通任务不改变低价档。"""
    t = (text or "").lower()
    for name, kws in _TASK_TYPES:
        n = sum(1 for k in kws if k in t)
        if n:
            return name
    return "general"


def model_candidate_groups(text: str, agent: str = "workbuddy",
                           complexity: str | None = None) -> list[list[str]]:
    """这次投递在该执行体上依次考虑的模型, 按优先级分组(2026-12-13)。

    与 _deliver_impl 的选模顺序一致: 点名别名 → [复杂任务的 by_task] → [复杂度档];
    豆包用它驱动自己的档位链(点名 + 兜底顺序)。每组内部按价格/擅长排, 前面的组
    优先。没有配置返回 []。pick_model 据此挑装得下文本的那个。
    """
    reg = _registry().get(agent) or {}
    mm = reg.get("models") or {}
    if agent in ("doubao", "doubaowork"):
        try:
            mod = __import__("doubaowork_driver" if agent == "doubaowork"
                             else "doubao_driver")
            return [list(mod.model_chain_for(
                text, complexity or _estimate_complexity(text)))]
        except Exception:
            pass
    if mm:
        t = (text or "").lower()
        named = mm.get("named") or {}
        # 精确别名优先(长的在前,防「seed-code」被「seed」截胡)
        for alias in sorted(named, key=len, reverse=True):
            if alias and alias in t:
                return [[named[alias]]]
        tiers = mm.get("tiers") or {}
        level = complexity or _estimate_complexity(text)
        groups = []
        if level == "complex":
            groups.append(list((mm.get("by_task") or {}).get(
                classify_task_type(text)) or []))
        groups.append(list(tiers.get(level) or tiers.get("simple") or []))
        return groups
    if not wb_family.is_workbuddy(agent):
        return []
    m = _pick_wb_model(text, complexity)
    return [[m]] if m else []


def pick_model(text: str, agent: str = "workbuddy",
               complexity: str | None = None) -> str | None:
    """按任务类型 + 复杂度选模型(v2.4 全执行体)。

    优先级:注册表 models 配置(点名别名→复杂任务的 by_task→复杂度档)→
    WB 内置校准档 → None。
    complexity(M-7 2026-12-05): effort 显式覆盖 —— low→simple/medium→medium/
    high·ultra·max→complex; 缺省=按文本自动估复杂度。
    by_task(2026-12-12): 复杂任务按"谁更擅长这类"选第一个; 普通任务不看类型,
    只按价格档 —— 日常小事不许被路由到贵模型。
    按上下文择模(2026-12-13): 每组候选取**装得下这段文本**的第一个 —— 装不下的
    (超过模型上下文 / 实测失败点)跳过, 同组里实测通过范围内的优先; 这一组全
    装不下才看下一组。全都装不下返回链首, 由输入长度闸(_size_gate)明确拒绝。
    额度耗尽降级(2026-12-21): 该执行体付费档已报过 QUOTA_EXHAUSTED(agent_errors.quota_blocked)
    时不再按复杂度/擅长挑付费档 —— 直接从目录的免费模型里选(纯查表, 不依赖大模型); 目录里
    没有免费模型则照旧走原逻辑(失败时明确落 QUOTA_EXHAUSTED)。
    """
    if model_catalog is not None:
        try:
            import agent_errors as _ae_q
            if _ae_q.quota_blocked(agent):
                _qm = model_catalog.free_model(agent, text or "")
                if _qm:
                    return _qm
        except Exception:
            pass
    groups = model_candidate_groups(text, agent, complexity)
    for chain in groups:
        m = model_catalog.pick_fitting(agent, chain, text)
        if m:
            return m
    for chain in groups:
        if chain:
            return chain[0]
    return None


def _pick_wb_model(text: str, complexity: str | None = None) -> str | None:
    t = (text or "").lower()
    # 用户点名模型优先(部分常用别名)。
    # 判序:先精确别名(deepseek flash / glm pro / 免费 / hy4),再宽松别名(kimi /
    # deepseek / glm / miniMax),避免「deepseek flash」被宽松的「deepseek」抢走。
    named = (
        # 精确别名 → 具体档位(校准/精细点名用)
        (any(v in t for v in ("deepseek flash", "ds flash", "v4.1")) and "DeepSeek-V4.1-Flash") or
        (any(v in t for v in ("glm pro", "glm5.3")) and "GLM-5.3") or
        (any(v in t for v in ("glm flash", "glm5.3 flash")) and "GLM-5.3-Flash") or
        (any(v in t for v in ("step-5", "step5")) and "Step-5-Preview") or
        (any(v in t for v in ("k2.8", "kimi preview")) and "Kimi-K2.8-Preview") or
        (("mimo" in t) and "MiniMax-M3.1-Flash") or
        (("免费" in text or "hy4" in t) and "Hy4 flash") or
        # 宽松别名 → 各系默认档
        ("kimi" in t and "Kimi-K3.1-Pro") or
        ("deepseek" in t and "DeepSeek-V4-Pro") or
        ("glm" in t and "GLM-5.3") or
        ("miniMax" in t.lower() and "MiniMax-M3.1-Flash")
    )
    if named:
        return named
    level = complexity or _estimate_complexity(text)
    return (_MODEL_TIERS.get(level) or [None])[0]


# effort(M-7) → 复杂度档覆盖: low 用轻模型省钱快速, high+ 用强模型
# (全 agent 通用 —— registry tiers / WB 内置档 / doubao 链都按此三档组织)
_EFFORT_TO_COMPLEXITY = {"low": "simple", "medium": "medium",
                         "high": "complex", "ultra": "complex",
                         "max": "complex"}


def _effort_complexity(effort: str | None) -> str | None:
    return _EFFORT_TO_COMPLEXITY.get((effort or "").lower()) or None


def _set_task_model(task_id: str, model: str | None) -> None:
    """选档结果写回任务记录(任务卡"模型"列数据源, M-7)。"""
    if model and task_state is not None:
        try:
            task_state.set_meta(task_id, "model", str(model))
        except Exception:
            pass


def _quota_fallback_model(agent: str, attempted_model: str | None,
                          text: str = "") -> str | None:
    """额度耗尽的确定性降级目标(纯查表, 不依赖大模型):
    目录里该执行体的免费模型; 本次用的已是免费档 / 该执行体没有免费模型 → None。"""
    try:
        if model_catalog is None or not agent:
            return None
        if attempted_model:
            _info = model_catalog.model_info(agent, attempted_model)
            if _info and _info.get("free"):
                return None            # 已经在免费档上跑, 再降没有意义
        fm = model_catalog.free_model(agent, text or "")
        if fm and fm != (attempted_model or ""):
            return fm
    except Exception:
        pass
    return None


def _record_telemetry(task_id: str, agent: str, complexity: str,
                      model: str | None, ok: bool, seconds: float) -> None:
    """遥测埋点:每单成功/失败各追加一行到 data/model_telemetry.jsonl。

    只做追加,不做任何路由/选型决策;写失败不影响主流程(静默吞掉)。
    """
    try:
        tel_path = TELEMETRY_FILE
        line = {
            "ts": time.time(),
            "task_id": task_id,
            "agent": agent,
            "complexity": complexity,
            "model": model,
            "ok": ok,
            "seconds": round(seconds, 3),
        }
        with open(tel_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(line, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _resolve_op_model(task: dict | None, target_agent: str,
                      explicit_model: str | None = None) -> str | None:
    """B4-40/M2: 复核/接力/对比继承原模型；目标目录不支持该模型则不强行切。

    显式参数优先；否则取任务 model / 最近 agent_run 的 model；仅当目标执行体
    目录里能查到该模型且未被目录标记 blocked 才继承，避免把 A 家模型名硬塞给 B 家。
    """
    if explicit_model:
        return str(explicit_model)
    t = task or {}
    cand = str(t.get("model") or "").strip()
    if not cand:
        for run in reversed(t.get("agent_runs") or []):
            if isinstance(run, dict) and str(run.get("model") or "").strip():
                cand = str(run.get("model")).strip()
                break
    if not cand:
        return None
    try:
        if model_catalog is not None:
            info = model_catalog.model_info(target_agent, cand)
            if info and not model_catalog.model_blocked(target_agent, info):
                return cand
    except Exception:
        pass
    return None


def _tiers_from_task(task: dict | None) -> dict:
    """从任务 meta 提取请求过的产品档位（context/thinking/max）。"""
    t = task or {}
    out: dict = {}
    arr = t.get("tiers")
    if isinstance(arr, list):
        for it in arr:
            if not isinstance(it, dict):
                continue
            kind = str(it.get("kind") or "").strip()
            if kind == "context" and it.get("level"):
                out["context_tier"] = str(it.get("level"))
            elif kind == "thinking" and it.get("level"):
                out["thinking_level"] = str(it.get("level"))
            elif kind == "max" and "on" in it:
                out["max_mode"] = bool(it.get("on"))
    for k in ("context_tier", "thinking_level", "max_mode"):
        if k not in out and t.get(k) not in (None, ""):
            out[k] = t.get(k)
    return out


def _resolve_op_tiers(task: dict | None, target_agent: str,
                      model: str | None = None,
                      explicit: dict | None = None) -> dict:
    """M2-B: 复核/接力/对比继承任务级档位，显式覆盖优先。

    只保留目标执行体声明支持、且目标模型参数确认可用的档位；
    不支持的档位不硬塞（避免把原模型档位强加给别的执行体导致拒发）。
    model 未显式给出时用目标默认模型解析；无法确认模型能力时不继承档位。
    """
    raw = _tiers_from_task(task)
    if isinstance(explicit, dict):
        for k in ("context_tier", "thinking_level", "max_mode"):
            v = explicit.get(k)
            if v is not None and v != "":
                raw[k] = v
    if not raw:
        return {}
    try:
        import agent_adapter
        caps = agent_adapter.get_adapter(target_agent).capabilities() or {}
        ctl = (caps.get("tier_controls") or {}).get("switch") or {}
    except Exception:
        ctl = {}
    eff_model = model
    if not eff_model:
        try:
            import agent_adapter as _aa
            eff_model = _aa.registry_default_model(target_agent)
        except Exception:
            eff_model = None
    info = None
    try:
        if model_catalog is not None and eff_model:
            info = model_catalog.model_info(target_agent, eff_model)
    except Exception:
        info = None
    # 无法确认目标模型能力时，不继承模型相关档位（避免把 960K/high 硬塞给不支持端）
    if not info:
        return {}
    out: dict = {}
    ct = str(raw.get("context_tier") or "").strip()
    if ct and ctl.get("context"):
        tiers = [str(x).strip().lower()
                 for x in ((info or {}).get("context_tiers") or [])]
        if ct.lower() in tiers:
            out["context_tier"] = ct
    tl = str(raw.get("thinking_level") or "").strip()
    if tl and ctl.get("thinking"):
        levels = [str(x).strip().lower()
                  for x in ((info or {}).get("thinking_levels") or [])]
        if tl.lower() in levels:
            out["thinking_level"] = tl
    mm = raw.get("max_mode")
    if mm is not None and ctl.get("max"):
        if (info or {}).get("max_mode"):
            out["max_mode"] = bool(mm)
    return out


# 瞬态错误标记(v2.3 统一重试):界面未就绪/发送竞态/面板抖动是间歇性的;
# 额度/订阅类是永久错误,重试无意义,不重试。
_TRANSIENT = ("发送未生效", "请先打开", "首次启动", "聊天面板", "输入框未就绪",
              "面板未能打开", "CDP 投递失败", "发送按钮", "调试口未能启动",
              "无可驱动页面")
_PERMANENT = ("额度", "积分不足", "积分用尽", "配额", "余额不足", "订阅",
              "out of credits", "credits", "quota", "insufficient",
              "限流", "429", "rate limit", "too many requests",
              "请求太频繁", "请求过于频繁", "模型切换未验证",
              "登录墙", "请先登录", "请重新登录", "登录已过期", "未登录", "login",
              "模型已失效", "模型当前不可用", "当前模型不可用", "当前账号不可用",
              "账号受限", "账号被限制", "账户受限", "account has been restricted",
              "unusual activity on this account", "11140",
              "凭据", "api key",
              # 2026-12-13 实测: 输入超过模型上下文时 Trae 直接回这张错误卡,
              # 原样重试只会再被拒一次(每次都白等一轮)
              "上下文长度已超过最大限制", "context length")

# B4-38/M2: 只有“确认未发出/未执行”的瞬态错误才允许自动重投一次；
# 可能已产生部分输出/副作用的错误一律转人工或让用户确认。
_SAFE_RETRY_MARKERS = ("请先打开", "首次启动", "聊天面板", "输入框未就绪",
                       "面板未能打开", "发送按钮", "调试口未能启动",
                       "无可驱动页面")
_RETRY_BLOCK_MARKERS = ("超时", "部分", "已发送", "已提交", "已写入", "已执行",
                        "可能已", "不确定", "发送后", "校验失败", "聊天区未出现",
                        "发送未生效", "停止", "uncertain", "partial", "timeout",
                        "already sent", "maybe")


def _normalize_reply_result(result: dict) -> dict:
    """把「整段只是账号/额度提示」的“成功回复”改判为失败。

    有些执行体把客户端提示当普通回复返回（WorkBuddy 积分提示、国际版账号
    受限提示 "Your account has been restricted..." / 11140）。只认整段提示，
    避免误伤正文里引用这些词的任务结果。
    """
    if not isinstance(result, dict) or not result.get("ok"):
        return result
    sp = str(result.get("speak") or "").strip()
    if not sp:
        return result
    try:
        import agent_errors as ae
        if ae.is_quota_notice_reply(sp) or ae.is_account_restricted_reply(sp):
            return {"ok": False, "speak": "执行失败:" + sp}
    except Exception:
        pass
    return result


def _can_auto_retry(result: dict) -> bool:
    if not isinstance(result, dict) or result.get("ok"):
        return False
    if result.get("uncertain") or result.get("partial_text") or result.get("waiting_user"):
        return False
    if result.get("stopped"):
        return False
    code = str(result.get("code") or result.get("error_code") or "").strip().upper()
    if code in ("UNCERTAIN", "TIMEOUT", "STOPPED", "MODEL_SWITCH_FAIL",
                "QUOTA_EXHAUSTED", "RATE_LIMITED", "BUSY", "FALLBACK_FORBIDDEN",
                "ACCOUNT_RESTRICTED"):
        return False
    speak = str(result.get("speak") or "")
    low = speak.lower()
    if any(m.lower() in low for m in _RETRY_BLOCK_MARKERS):
        return False
    if any(p in low for p in _PERMANENT):
        return False
    return any(m in speak for m in _SAFE_RETRY_MARKERS)


def _retry_after_seconds(speak: str) -> float | None:
    """从 429/限流文本里解析 Retry-After 秒数（无则 None）。"""
    try:
        import re as _re
        m = _re.search(r"retry[-_ ]?after\s*[:=]?\s*(\d+(?:\.\d+)?)",
                       str(speak or ""), _re.I)
        if m:
            return max(0.0, min(3600.0, float(m.group(1))))
        m2 = _re.search(r"retry[-_ ]?after\s*[:=]?\s*([A-Z][a-z]{2},[^\n]+?GMT)",
                        str(speak or ""), _re.I)
        if m2:
            from email.utils import parsedate_to_datetime
            dt = parsedate_to_datetime(m2.group(1).strip())
            if dt is not None:
                return max(0.0, min(3600.0, dt.timestamp() - time.time()))
    except Exception:
        pass
    return None


def _skill_gate(skill: str | None, agent: str | None,
                source: str) -> tuple[str, str]:
    """技能风险闸(2026-12-12): 按技能目录的风险标签 + 入口分级。

    技能菜单里有会付款、对外发布、操作电脑的条目(WorkBuddy 的
    weixinpay-pay、Trae 的一键部署/飞书系列、豆包的抖音商城订单…)。
    文本安全闸只看任务正文, 看不见"调用了哪个技能", 这里补上:
      payment          涉及付款/下单/兑换 —— 只有控制台(有确认弹窗)可调用;
      external/system  会在外部系统或本机桌面留下操作 —— 无人值守入口拒绝;
      目录里没有的名字  风险未知 —— 无人值守入口同样拒绝。
    """
    if not skill:
        return "pass", "no-skill"
    try:
        import task_executor as _te
        unattended = _te.entry_policy(source).get("deny") == "all"
    except Exception:
        unattended = True
    try:
        from agent_adapter import get_adapter
        info = get_adapter(agent or "").skill_info(skill)
    except Exception:
        info = None
    tags = set((info or {}).get("tags") or [])
    name = (skill or "").strip().lstrip("/")
    if "payment" in tags and source != "console":
        return "deny", "技能「%s」涉及付款/下单, 只能在控制台确认后调用" % name
    if unattended:
        if tags & {"external", "system"}:
            return "deny", ("技能「%s」会在外部系统或本机桌面产生操作, "
                            "无人值守入口不能调用" % name)
        if info is None:
            return "deny", ("技能「%s」不在该执行体的技能目录里(风险未知), "
                            "无人值守入口不能调用" % name)
    return "pass", "tags=" + (",".join(sorted(tags)) or "-")


# ---- 输入长度闸(2026-12-13) ---------------------------------------------
# 参与改派的执行体: 能对话、在模型参数目录里、并且**登记过输入上限**的。
# QwenWork 的上限还没测(要前台焦点), 不知道会不会也静默截断 —— 不参与改派。
_SIZE_REROUTE_DRIVERS = ("cdp", "cb", "trae", "doubao", "doubaowork")


def _agents_that_fit(text: str, exclude: str) -> list[dict]:
    """启用且装得下这段文本的执行体(注册表顺序), 各自用低价档。

    没点名执行体的长文本不该因此跑到贵模型上, 所以固定按 simple 档选。
    """
    out = []
    for name, r in _registry().items():
        if name == exclude or not r.get("enabled"):
            continue
        if r.get("driver") not in _SIZE_REROUTE_DRIVERS:
            continue
        if not model_catalog.agent_limits(name).get("input_chars"):
            continue
        m = pick_model(text, name, complexity="simple")
        if m and model_catalog.fits(name, m, text)["level"] != "block":
            out.append({"agent": name, "model": m})
    return out


def _size_deny_speak(agent: str, model: str | None, fit: dict, text: str) -> str:
    """拒绝时说清楚: 为什么装不下、换成什么能发、以及兜底办法。"""
    labels = model_catalog.AGENT_LABELS
    label = labels.get(agent, agent)
    # 是执行体本身装不下(输入框上限), 还是这个模型装不下(上下文/实测失败点):
    # 前者与选了哪个模型无关, 不提模型名, 免得让人以为是模型的问题
    agent_level = model_catalog.fits(agent, None, text)["level"] == "block"
    msg = "文本太长, %s%s发不出去 —— %s。" % (
        label, "" if agent_level or not model else "(%s) " % model,
        "; ".join(fit["reasons"]))
    tips = []
    alts = _agents_that_fit(text, exclude=agent)
    if alts:
        tips.append("可以改用: " + "、".join(
            "%s(%s)" % (labels.get(a["agent"], a["agent"]), a["model"])
            for a in alts[:3]))
    elif not agent_level:
        # 同一个端上换模型能不能发(已知不可用的不提)
        same = [m["id"] for m in model_catalog.catalog_for(agent)
                if m["id"] != model
                and not model_catalog.model_blocked(agent, m)
                and model_catalog.fits(agent, m["id"], text)["level"] != "block"]
        if same:
            tips.append("在%s上换用 %s 可以发出" % (label, "、".join(same[:3])))
    tips.append("或者把内容拆成几段分次发送, 或存成文件作为附件发送")
    return msg + " " + "; ".join(tips) + "。"


def _size_gate(text: str, agent: str, model_override: str | None = None,
               effort: str | None = None, pinned: bool = True) -> dict:
    """输入长度闸: 这段文本能不能经 (执行体, 将要用的模型) 发出去。

    返回 {action, agent, model, fit, note[, speak]}:
      pass     发得出去。model = 需要钉住的模型(链首选装不下、已顺延到装得下的
               那个), 否则 None; 超出实测范围时 note 里带 warn 说明。
      reroute  没点名执行体、默认的装不下 → 改派到一个装得下的(低价档)。
      deny     发不出去: 点名了执行体, 或者没有启用的执行体装得下。speak 里写明
               原因和可行的替代。**任何情况下都不截断后发送。**
    """
    if not text:
        return {"action": "pass", "agent": agent, "model": None, "fit": None}
    complexity = _effort_complexity(effort)
    plan = model_override or pick_model(text, agent, complexity=complexity)
    fit = model_catalog.fits(agent, plan, text)
    if fit["level"] != "block":
        note = None
        if fit["warn"]:
            note = {"level": "warn", "warn": fit["warn"], "model": plan,
                    "chars": fit["chars"], "est_tokens": fit["est_tokens"]}
            _dbg("size gate WARN [%s] %s" % (agent, fit["warn"][:140]))
        # 链首选装不下、已顺延到装得下的那个 → 钉住模型, 让后面每条投递路径
        # (驱动分支和能力路径)都用到同一个。链首选装得下就不钉: effort 档位等
        # 原有选模逻辑保持不变。
        natural = next((g[0] for g in model_candidate_groups(
            text, agent, complexity) if g), None)
        pin = None
        if model_override is None and plan and plan != natural and \
                model_catalog.fits(agent, natural, text)["level"] == "block":
            pin = plan
        return {"action": "pass", "agent": agent, "model": pin, "fit": fit,
                "note": note}
    if not pinned:
        alt = _agents_that_fit(text, exclude=agent)
        if alt:
            _dbg("size gate REROUTE %s -> %s (%s): %s" % (
                agent, alt[0]["agent"], alt[0]["model"],
                " / ".join(fit["reasons"])[:120]))
            return {"action": "reroute", "agent": alt[0]["agent"],
                    "model": alt[0]["model"], "fit": fit, "from": agent,
                    "note": {"from": agent, "to": alt[0]["agent"],
                             "model": alt[0]["model"],
                             "reasons": fit["reasons"],
                             "chars": fit["chars"]}}
    return {"action": "deny", "agent": agent, "model": plan, "fit": fit,
            "speak": _size_deny_speak(agent, plan, fit, text)}


def _failure_stage(code: str) -> str:
    c = str(code or "").upper()
    if c in ("SAFETY_GATE", "SKILL_GATE", "INPUT_TOO_LONG",
             "TIER_SWITCH_FAILED", "PREFLIGHT_REJECT", "AGENT_BUSY"):
        return "detect"
    if c in ("SEND_FAIL", "PERMISSION", "LOGIN_WALL", "MODEL_SWITCH_FAIL",
             "ATTACH_FAIL", "EXE_NOT_FOUND", "DEBUG_PORT_FAIL",
             "NO_DRIVABLE_PAGE", "DISABLED", "WINDOW_NOT_FOUND"):
        return "send"
    if c in ("TIMEOUT", "COLLECT_EMPTY", "USER_INTERRUPTED", "STOPPED",
             "CONTEXT_TOO_LONG", "UNCERTAIN"):
        return "wait"
    return "collect"


def _record_failure_ledger(agent: str, err, *, stage: str = "",
                           source: str = "", seconds=None,
                           ui_state: str = "") -> None:
    """B3-02 T1: 所有直接落 failed 的路径都补一笔本地脱敏失败账本。"""
    try:
        import failure_ledger
        code = err.get("code") if isinstance(err, dict) else ""
        st = stage or _failure_stage(str(code or ""))
        failure_ledger.record_failure(agent, err, stage=st, source=source,
                                      seconds=seconds, ui_state=ui_state)
    except Exception:
        pass


def _reject_result(agent: str, msg: str, *, code: str = "",
                   stage: str = "detect", source: str = "",
                   task_id: str = "") -> dict:
    """拒绝类失败统一返回 + 记失败账本（B3-02 T1 覆盖直接返回路径）。"""
    msg = str(msg or "")
    err_code = str(code or "").strip().upper()
    if err_code:
        err = {"code": err_code}
    else:
        try:
            import agent_errors
            err = agent_errors.classify(msg)
        except Exception:
            err = {"code": "UNKNOWN"}
    _record_failure_ledger(agent, err, stage=stage, source=source,
                           ui_state="blocked")
    out = {"ok": False, "speak": msg}
    if code:
        out["code"] = code
    return out


_SAFE_NEED_RE_RE = re.compile(r"[A-Za-z0-9\\/:_\-]")


def _notify_needs_user(task_id: str, text: str, reason: str) -> None:
    """任务需要用户处理: 托盘气泡 + needs_action 元数据(2026-12-14)。

    同一任务只提醒一次, 避免每次轮询重复弹。
    通知卫生(2026-12-26 L6 评审): 气泡只带安全的静态中文原因标签(如
    「执行体在等你选择」), 绝不把任务提示词/执行体回复正文/路径拼进
    Windows 气泡; text 参数仅为兼容旧调用保留、不进入通知。
    """
    try:
        if task_state is not None:
            t = task_state.get_task(task_id) or {}
            if t.get("needs_user_notified"):
                return
            task_state.set_meta(task_id, "needs_user_notified", time.time())
        del text  # 兼容旧签名; 正文不进入系统通知
        import telemetry
        _lab = str(reason or "").strip()
        # 安全闸: 仅接受短中文标签; 含 ASCII/路径/过长疑似正文一律降级为通用文案
        if (not _lab or len(_lab) > 24
                or _SAFE_NEED_RE_RE.search(_lab)):
            _lab = "请在任务中心查看并处理"
        telemetry.notify("BotCabin 需要你处理", _lab)
    except Exception:
        pass


def _mark_waiting(task_id: str, agent: str, model: str | None = None) -> None:
    """执行体已开始处理: 记录等待回复阶段, 供首页/任务详情显示耗时。"""
    if task_state is None:
        return
    try:
        task_state.set_phase(
            task_id, "waiting_reply", "已交给执行体，等待回复",
            "%s · %s" % (agent, model or "自动"))
    except Exception:
        pass


def _desk_wait_note(task_id: str, agent: str) -> None:
    try:
        if task_state is not None and task_id:
            task_state.set_phase(task_id, "waiting_desk", "等待桌面",
                                 "%s 排队：另一个执行体正在使用桌面输入" % (agent or ""))
    except Exception:
        pass


# 不触碰桌面窗口/键盘的执行体不占用桌面锁(否则 CLI/HTTP 任务会把 GUI 任务
# 堵在 waiting_desk，最长等 driver 超时)。未知/未来插件仍默认走桌面锁。
_DESK_FREE_DRIVERS = frozenset({
    "cli", "cli_doubao", "openai_compat", "opencode", "dsh",
    "module:opencode_driver", "module:dsh_driver",
})


def _needs_desk_lock(agent: str) -> bool:
    try:
        r = _registry().get(agent) or {}
        drv = str(r.get("driver") or "")
    except Exception:
        return True
    return drv not in _DESK_FREE_DRIVERS


def _with_desk(agent: str, task_id: str, fn):
    """在全局桌面锁内执行一个 UI 动作(多个执行体不互相抢焦点)。

    2026-12-19 修正: 等待桌面锁期间任务可能已被用户 stop/pause/close；
    拿到锁后立即重检状态，若已取消/暂停/归档则直接放弃，不再覆盖状态或抢窗口。
    2026-12-23 B4-37: 等待有超时（desk_lock 默认 30s），超时返回结构化错误，
    不再无限卡在 running/waiting_desk。
    2026-12-25 M1-D 部分收口: CLI/HTTP 等不触碰桌面的执行体直接执行，不占桌面锁；
    GUI 执行体仍需整轮持锁，等待回复期间释放锁的完整拆分留 beta.5。
    """
    if not _needs_desk_lock(agent):
        return fn()
    import desk_lock
    try:
        acquired = desk_lock.acquire(agent, on_wait=lambda: _desk_wait_note(task_id, agent))
    except Exception:
        acquired = False
    if not acquired:
        return {"ok": False, "code": "DESK_LOCK_TIMEOUT",
                "speak": "等待桌面锁超时：另一个执行体仍占用桌面，请稍后重试"}
    try:
        if task_state is not None and task_id:
            try:
                t_cur = task_state.get_task(task_id) or {}
                if t_cur.get("lifecycle") == task_state.LIFECYCLE_CLOSED:
                    return {"ok": False, "code": "TASK_CLOSED", "aborted": True,
                            "speak": "任务已归档，取消执行"}
                st_cur = t_cur.get("status")
                if st_cur in ("cancelled", "paused"):
                    return {"ok": False, "code": st_cur.upper(), "aborted": True,
                            "speak": f"任务在等待桌面锁期间已{('暂停' if st_cur == 'paused' else '停止')}，取消执行"}
            except Exception:
                pass
        return fn()
    finally:
        desk_lock.release()


def _record_session(task_id: str, agent: str, text: str, result: dict,
                    t0: float, meta: dict, record: bool = True,
                    turn: int | None = None) -> None:
    """会话柄入档(标题 → 任务元数据 + sessions 记录)。

    2026-12-14 从 deliver 收尾提前到分叉处置**之前**: 分叉的自动续答走
    follow_up, 而 follow_up 靠会话记录/标题定向 —— 收尾才写等于路由层
    "知道答案却发不出去", 只能把能自动答的问题也丢给用户。

    2026-12-19 修正: 接力/分叉会再走 obs.append_turn, 两次都写 sessions.jsonl
    会产生重复轮次记录并导致 conversation 轮次错位; 这里支持 record=False
    只更新会话标题元数据，并支持显式 turn 编号。
    """
    try:
        import agent_observability as obs
        # v2.8 会话柄入档(修复 follow_up 断链): title 供跟进定向。
        # 2026-12-14 修正: 只有 WorkBuddy(cdp 驱动)才有"按标题定向"的会话柄;
        # 其他执行体若去读 cdp 的标题, 会读到 WorkBuddy 当前会话(“你好，你是谁”),
        # 拿它给 CodeBuddy 定向就会打开不存在的会话、发送三级全失败。
        _sess_title = ""
        _sess_id = ""
        try:
            reg = _registry().get(agent) or {}
        except Exception:
            reg = {}
        if reg.get("driver") == "cdp":
            try:
                _wd = wb_family.driver_for(agent)
                _sess_title = _wd.last_session_title() or ""
                _sess_id = _wd.last_session_id() or ""
            except Exception:
                _wd = None
                pass
            if not _sess_title and _wd is not None:
                # 兜底: 活动标题读空(切换时滞) → 读侧栏最新卡片标题。
                # 2026-12-20 实机: 最新卡片若仍是新建前的那个会话, 说明新会话卡
                # 还没进侧栏 —— 宁可不记(之后按无句柄降级续发), 也不把别的会话
                # 当成本任务句柄(实测第 4 轮切回时打开了别的会话)。
                try:
                    import asyncio as _aio
                    _cand = _aio.run(_wd._latest_session_title_async()) or ""
                    if _cand and _cand != _wd._TITLE_BEFORE_NEW_CHAT:
                        _sess_title = _cand
                except Exception:
                    pass
        if _sess_title and task_state is not None:
            try:
                task_state.set_meta(task_id, "session_title", _sess_title)
                if _sess_id:
                    task_state.set_meta(task_id, "session_id", _sess_id)
            except Exception:
                pass
        # beta.5 地基：写入 JSONL 旁路证据等级（E2 终态 vs E4 DOM 猜测）与精确 session_id。
        try:
            if reg.get("driver") == "cdp" and task_state is not None:
                ev = getattr(_wd, "_LAST_TURN_EVIDENCE", None) or {}
                if isinstance(ev, dict) and ev.get("evidence"):
                    task_state.set_meta(task_id, "turn_evidence", {
                        "evidence": str(ev.get("evidence") or "")[:40],
                        "confidence": str(ev.get("confidence") or "")[:12],
                        "stop_reason": str(ev.get("stop_reason") or "")[:32],
                    })
                    if not _sess_id and ev.get("session_id"):
                        task_state.set_meta(task_id, "session_id", str(ev.get("session_id")))
        except Exception:
            pass
        if record:
            obs.record_session(task_id, agent, text,
                               result, time.monotonic() - t0,
                               complexity=meta.get("complexity") or "",
                               model=meta.get("model"), title=_sess_title,
                               turn=turn)
    except Exception:
        pass


# 路由层自动续答轮数上限: 超过说明执行体在反复追问, 交人。
_FORK_AUTO_ROUNDS = 2


def _defer_fork(task_id: str, agent: str, reply: str, fork: dict,
                note: str = "") -> dict:
    """自动答不了的分叉: 选择 → 交用户选; 确认/澄清 → 失败并给可执行指引。

    两种都落决策账本(decisions, decision=deferred)、needs_action 元数据和
    「需处理」提醒 —— 不再悄悄挂着等人翻历史。
    """
    import decisions as _dc
    state = fork.get("state")
    q = (fork.get("question") or "")[:200]
    try:
        _dc.record(task_id, agent, fork, "deferred", reason=note or q)
        task_state.set_meta(task_id, "fork_pending", {
            "state": state, "question": q[:120],
            "options": [str(o)[:80] for o in (fork.get("options") or [])][:6]})
    except Exception:
        pass
    if state == "asking_choice":
        try:
            task_state.set_meta(task_id, "needs_action", {
                "kind": "choice",
                "reason": (note or q or "执行体在等你选择")[:200]})
            task_state.add_event(task_id, "fork", "等你选择", (note or q)[:200])
        except Exception:
            pass
        _notify_needs_user(task_id, "", "执行体在等你选择")
        return {"status": task_state.AWAITING_INPUT,
                "speak": "[需你选择·%s] %s" % (state, reply), "error": None}
    # 确认/澄清无法在安全前提下自动回答: 不再无限等待, 直接失败并给出
    # 可执行指引(用户可在卡上直接补充/确认, 或改任务后重派)。
    kind = ("CONFIRM_REQUIRED" if state == "asking_confirmation"
            else "MISSING_INFO")
    label = "需要人工确认" if kind == "CONFIRM_REQUIRED" else "缺少必要信息"
    err = {"code": kind, "category": "bridge", "label": label, "hint": q,
           "rule": "fork_policy"}
    try:
        task_state.add_event(task_id, "fork", "无法自动决策：" + label,
                             (note or q)[:200])
        task_state.set_meta(task_id, "needs_action", {
            "kind": ("confirm" if kind == "CONFIRM_REQUIRED" else "info"),
            "reason": (note or q or label)[:200]})
    except Exception:
        pass
    _notify_needs_user(task_id, "", label)
    _dbg("task %s fork %s -> deferred to user (no safe auto-answer)"
         % (task_id, state))
    return {"status": "failed",
            "speak": ("[%s] %s\n%s" % (label, q or reply[:200],
                                       "请补充/确认后重派, 或在客户端手动处理。")),
            "error": err}


def _settle_fork(task_id: str, reply: str, task_text: str, agent: str,
                 model: str | None = None, rounds: int | None = None) -> dict:
    """一轮回复后的分叉处置(2026-12-14): 能安全自动答就同会话续答。

    每一步落决策账本与任务事件。返回 {status, speak, error}:
      · 回复末尾没有真的在等用户 → done;
      · 选择卡: 命中"用户对同一张卡的历史选择"→ 自动续答, 否则交用户选;
      · 确认/澄清: 白名单/任务文本给得出安全答案 → 自动续答(≤ rounds 轮),
        给不出 → failed(CONFIRM_REQUIRED / MISSING_INFO), 进「需处理」。
    """
    import agent_fork as _af
    import decisions as _dc
    max_rounds = _FORK_AUTO_ROUNDS if rounds is None else int(rounds)
    ctx = {"task_id": task_id, "agent": agent, "model": model}
    cur = reply or ""
    for rnd in range(max_rounds + 1):
        f = _af.detect(cur)
        state = f.get("state")
        if state not in ("asking_choice", "asking_confirmation",
                         "asking_clarification") \
                or not _af.is_actionable_fork(cur):
            return {"status": "done", "speak": cur, "error": None}
        # 2026-12-19 修正: 任何分叉动作前先校验任务是否已被 stop/pause/close，
        # 或执行体是否已被其他 task_id 占用，避免停止后仍挂 awaiting_input 或误点新任务。
        with _busy_lock:
            _was_stopped = task_id in _stopped_tasks
        _other_owner = _has_other_busy_owner(agent, task_id)
        if _was_stopped:
            return {"status": "cancelled", "speak": cur, "error": None}
        if task_state is not None:
            try:
                _t_sf = task_state.get_task(task_id) or {}
                _st_sf = _t_sf.get("status")
                if _t_sf.get("lifecycle") == task_state.LIFECYCLE_CLOSED or \
                        _st_sf in ("cancelled", "paused"):
                    return {"status": _st_sf or "cancelled", "speak": cur, "error": None}
            except Exception:
                pass
        if rnd >= max_rounds:
            return _defer_fork(task_id, agent, cur, f,
                               note="自动续答 %d 轮后执行体仍在追问" % max_rounds)
        if _other_owner:
            return _defer_fork(task_id, agent, cur, f,
                               note="执行体已切换至新任务，转交用户确认")
        remember = (_dc.remembered_choice(agent, f)
                    if state == "asking_choice" else None)
        if state == "asking_choice" and not remember:
            return _defer_fork(task_id, agent, cur, f)
        auto = _af.auto_respond(f, task_text=task_text, ctx=ctx)
        if not auto:
            return _defer_fork(task_id, agent, cur, f)
        if state == "asking_choice" and task_state is not None:
            # 有历史选择可自动点时也写入 fork_pending：follow_up 会走真实
            # 选项点击路径（WorkBuddy 卡片视图不能按普通输入框续发）。
            try:
                task_state.set_meta(task_id, "fork_pending", {
                    "state": state,
                    "question": (f.get("question") or "")[:120],
                    "options": [str(o)[:80]
                                for o in (f.get("options") or [])][:6]})
            except Exception:
                pass
        kind_label = _dc.KIND_LABEL.get(state, state)
        try:
            task_state.add_event(task_id, "fork", "自动决策·" + kind_label,
                                 (auto or "")[:200])
        except Exception:
            pass
        _dbg("task %s fork[%s] auto-decision round %d: %s"
             % (task_id, state, rnd + 1, (auto or "")[:60]))
        r = follow_up(task_id, auto, agent=agent, settle=False,
                      _reentry=bool(_busy.get(agent)))
        if not r.get("ok"):
            return _defer_fork(task_id, agent, cur, f,
                               note="自动续答没有发出：" + (r.get("speak") or "")[:120])
        cur = r.get("speak") or ""
    return _defer_fork(task_id, agent, cur, _af.detect(cur))


def _validate_tiers(agent: str, context_tier: str | None,
                    thinking_level: str | None, max_mode: bool | None) -> dict:
    """只校验声明是否支持, 不操作 UI(2026-12-14)。

    真正的切换必须在新会话/选模型之后执行, 否则会被产品重置; 这里提前拒绝
    明确不支持的组合, 避免把任务发出去后才发现。
    """
    try:
        import agent_adapter
        ad = agent_adapter.get_adapter(agent)
        caps = ad.capabilities()
        ctl = (caps.get("tier_controls") or {}).get("switch") or {}
        if context_tier and not ctl.get("context"):
            return {"ok": False, "err": "%s 不支持切上下文档位" % agent}
        if thinking_level and not ctl.get("thinking"):
            return {"ok": False, "err": "%s 不支持切思考强度" % agent}
        if max_mode is not None and not ctl.get("max"):
            return {"ok": False, "err": "%s 不支持 Max 开关" % agent}
        return {"ok": True}
    except Exception as e:
        return {"ok": False, "err": str(e)[:200]}


def _apply_tiers(agent: str, model: str | None, context_tier: str | None,
                 thinking_level: str | None, max_mode: bool | None) -> dict:
    """把**任务级**产品档位应用到执行体(2026-12-13)。

    每一项都必须回读成功; 任何一项失败都返回 ok=False, 由调用方明确拒绝投递 ——
    绝不「切档失败但照样用默认档发出去」(那样用户以为用了 960K, 实际 300K)。
    顺序: 先切档位(部分端会连带把模型设为当前模型), 模型本身由调用方选定。
    """
    try:
        import agent_adapter
        ad = agent_adapter.get_adapter(agent)
        caps = ad.capabilities()
        ctl = (caps.get("tier_controls") or {}).get("switch") or {}
        drv = ad.driver
        applied = []
        if context_tier:
            if not ctl.get("context"):
                return {"ok": False, "err": "%s 不支持切上下文档位" % agent}
            r = drv.select_context_tier(context_tier, model)
            rec = r.get("context") or {}
            if not rec.get("changed"):
                fixed = str(rec.get("fixed") or "")
                if fixed and fixed.lower() == context_tier.lower():
                    applied.append({"kind": "context", "level": context_tier,
                                    "fixed": fixed})
                else:
                    return {"ok": False, "err": rec.get("err") or "上下文没切过去"}
            else:
                applied.append({"kind": "context", "level": context_tier})
        if thinking_level:
            if not ctl.get("thinking"):
                return {"ok": False, "err": "%s 不支持切思考强度" % agent}
            fn = getattr(drv, "select_thinking_level", None)
            if fn is None:
                # 豆包的推理强度走 select_effort(low/medium/high/ultra/max)
                fn = getattr(drv, "select_effort", None)
            if fn is None:
                return {"ok": False, "err": "%s 驱动没有切思考强度的方法" % agent}
            if getattr(fn, "__name__", "") == "select_effort":
                r = fn(thinking_level)
            else:
                r = fn(thinking_level, model)
            if isinstance(r, str):
                # 豆包 select_effort 返回字符串("verified:…"), 视为成功
                applied.append({"kind": "thinking", "level": thinking_level,
                                "raw": r[:80]})
            else:
                rec = r.get("thinking") or {}
                if not rec.get("changed"):
                    # 固定档模型(Hy4 系思考固定 High): 目标档恰好等于固定值
                    # 就算已生效, 不能因为「没有滑杆」判失败。
                    fixed = str(rec.get("fixed") or "")
                    if fixed and fixed.lower() == thinking_level.lower():
                        applied.append({"kind": "thinking", "level": thinking_level,
                                        "fixed": fixed})
                    else:
                        return {"ok": False,
                                "err": rec.get("err") or "思考强度没切过去"}
                else:
                    applied.append({"kind": "thinking", "level": thinking_level})
        if max_mode is not None:
            if not ctl.get("max"):
                return {"ok": False, "err": "%s 不支持 Max 开关" % agent}
            r = drv.set_max_mode(bool(max_mode), model)
            rec = r.get("max") or {}
            if not rec.get("changed") and not rec.get("note"):
                return {"ok": False, "err": rec.get("err") or "Max 没切过去"}
            applied.append({"kind": "max", "on": bool(max_mode)})
        return {"ok": True, "applied": applied}
    except Exception as e:
        return {"ok": False, "err": str(e)[:200]}


def _preserve_paused_turn(task_id: str, raw_text: str, result: dict,
                          seconds: float) -> None:
    """暂停中完成的首轮：保留用户状态 paused，但落盘回复与 turn 记录。"""
    if not isinstance(result, dict) or not result.get("ok"):
        return
    try:
        reply = result.get("speak") or ""
        task_state.record_first_turn(task_id, raw_text, reply, seconds)
        task_state.update_task(task_id, last_reply=reply[:2000])
        task_state.add_event(task_id, "turn", "第 1 轮完成（任务暂停中）",
                             reply[:120])
    except Exception:
        pass


# ---------------- beta.4 M3 (B4-10): 调度/排队一句理由 ----------------
# 模板化、只含规则名+用户可读执行体名；绝不包含 task_id/路径/提示词/模型原值。
_ROUTE_TEMPLATES = {
    "explicit_agent": "显式指定执行体 → {agent}",
    "explicit_model": "已指定模型 → 交由 {agent} 执行",
    "auto": "自动路由 → 未点名执行体，默认交给 {agent}",
    "handoff": "手动接力 → {agent}",
    "reroute_size": "自动路由 → 原文太长，改派装得下的执行体 {agent}",
    "fallback_model": "自动路由 → 付费额度已用完，改用免费档",
    "wait_busy": "排队中：{agent} 正在处理另一条任务",
    "wait_desktop": "排队中：等待另一个执行体释放桌面输入",
    "rate_limited": "限流冷却中：稍后重试 {agent}",
    "cold_start": "尚未接入可用执行体，请先安装或打开应用",
}


def _agent_display(agent: str) -> str:
    try:
        if model_catalog is not None:
            lbl = (getattr(model_catalog, "AGENT_LABELS", None) or {}).get(agent)
            if lbl:
                return str(lbl)
    except Exception:
        pass
    return "该执行体"


_ROUTE_KIND_ALIAS = {
    "handoff": "explicit_agent",
    "reroute_size": "auto",
    "fallback_model": "auto",
    "wait_busy": "wait_desktop",
    "cold_start": "cold_start",
}


def route_reason(kind: str, agent: str = "") -> dict:
    key = str(kind or "")
    tpl = _ROUTE_TEMPLATES.get(key)
    if not tpl:
        return {"kind": "", "text": ""}
    out_kind = _ROUTE_KIND_ALIAS.get(key, key)
    return {"kind": out_kind, "text": tpl.format(agent=_agent_display(agent))}


def _set_route_reason(task_id: str, kind: str, agent: str = "") -> None:
    if task_state is None or not task_id:
        return
    rr = route_reason(kind, agent)
    if not rr.get("text"):
        return
    try:
        rr = dict(rr, ts=time.time())
        task_state.set_meta(task_id, "route_reason", rr)
    except Exception:
        pass


def _privacy_guard_outbound(text: str, task_id: str, agent: str | None,
                            op: str = "dispatch",
                            attachments: list[str] | None = None) -> tuple[bool, str, dict]:
    """beta.5 B5-P2/P3/P4 出站隐私防火墙（默认关闭；开启后严格 fail-closed，异常绝不放行原文）。"""
    try:
        import privacy_firewall as _pf
    except Exception as e:
        # 模块缺失且无法确认是否开启时，按安全默认 fail-closed
        _err_msg = f"隐私防火墙模块不可用，已阻断外发（fail-closed）：{str(e)[:80]}"
        return False, "", {"code": "SECRET_BLOCKED", "message": _err_msg,
                           "sensitivity": "secret", "rule_hits": {"module_error": 1}}
    try:
        active = _pf.is_active()
    except Exception as e:
        return False, "", {"code": "SECRET_BLOCKED",
                           "message": f"隐私防火墙状态读取异常，已阻断外发（fail-closed）：{str(e)[:80]}",
                           "sensitivity": "secret", "rule_hits": {"prefs_error": 1}}
    if not active:
        return True, text, {}
    try:
        res = _pf.guard_outbound(
            text, task_id=task_id, agent=agent or "", op=op, attachments=attachments
        )
    except Exception as e:
        try:
            _dbg("privacy firewall ERROR (fail-closed) [%s]: %s" % (op, str(e)[:120]))
        except Exception:
            pass
        res = {
            "ok": False,
            "action": "blocked_vault_error",
            "blocked": True,
            "code": "SECRET_BLOCKED",
            "sensitivity": "secret",
            "rule_hits": {"firewall_error": 1},
            "message": f"隐私防火墙检查异常，已阻断外发（fail-closed）：{str(e)[:80]}",
        }
    if res.get("blocked"):
        code = str(res.get("code") or "SECRET_BLOCKED")
        msg = str(res.get("message") or "隐私防火墙已阻止本次外发")
        try:
            _dbg("privacy firewall BLOCK [%s] %s (%s)" % (op, code, agent or ""))
        except Exception:
            pass
        if task_state is not None and op == "dispatch":
            try:
                if not task_state.get_task(task_id):
                    task_state.create_task(task_id, agent, "[隐私防火墙已阻断外发]", None)
                task_state.set_status(task_id, "failed", msg)
                task_state.set_meta(task_id, "error", {
                    "code": code,
                    "category": "flow",
                    "label": "隐私防火墙阻断" if code == "SECRET_BLOCKED" else "仅本地模式阻断",
                    "hint": msg,
                    "action": {"action": "none", "label": "知道了"},
                    "actions": [{"action": "none", "label": "知道了"}],
                })
                task_state.set_meta(task_id, "privacy", {
                    "redacted": False,
                    "blocked": True,
                    "sensitivity": res.get("sensitivity") or "secret",
                    "rule_hits": res.get("rule_hits") or {},
                    "placeholder_count": 0,
                })
            except Exception:
                pass
        _record_failure_ledger(agent, {"code": code, "category": "flow"},
                               stage="detect", source=op, ui_state="blocked")
        return False, "", res
    out_text = str(res.get("redacted_text") if res.get("redacted_text") is not None else text)
    if res.get("action") == "redacted" and task_state is not None and task_id:
        try:
            task_state.set_meta(task_id, "privacy", {
                "redacted": True,
                "sensitivity": res.get("sensitivity") or "confidential",
                "rule_hits": res.get("rule_hits") or {},
                "placeholder_count": int(res.get("placeholder_count") or 0),
            })
        except Exception:
            pass
    return True, out_text, res


def deliver(task_id: str, text: str, agent: str | None = None,
            model_override: str | None = None,
            effort: str | None = None,
            source: str | None = None,
            attachments: list[str] | None = None,
            skill: str | None = None,
            mode: str | None = None,
            context_tier: str | None = None,
            thinking_level: str | None = None,
            max_mode: bool | None = None,
            auto_continue: bool = True,
            model_explicit: bool | None = None) -> dict:
    """投递入口(v2.5): 系统性意图判定 → 状态机流转 → 瞬态重试 → 会话/用量记录。

    ① 意图判定(task_state.classify):延续请求自动路由到同会话续发;
      WB 忙碌中 → 跟进排队不打断;
    ② 全新任务 → 新任务隔离投递(状态机 queued→dispatching→…);
    ③ 完成后落状态(done/failed)+会话存档。
    effort(M-7 2026-12-05): 推理强度 low/medium/high/ultra/max;
      尽力而为语义 —— 执行体不支持时静默跳过, 不阻断投递。
    source(2026-12-05): 来源入口(xiaozhi/console/mcp/recurring…, 见
      scripts/entry_registry.json)。所有投递路径在此必经入口级安全闸,
      策略按入口分级; 来源写入任务元数据。缺省按 console。"""
    from cdp_driver import _dbg
    t0 = time.monotonic()
    _inferred_agent = None
    if not agent:
        _inferred_agent = _infer_agent(text)
    agent_resolved = agent or _inferred_agent
    _explicit_model = (model_override is not None if model_explicit is None
                       else bool(model_explicit))
    _route_kind = ("explicit_agent" if agent else
                   ("explicit_model" if model_override is not None else "auto"))

    # 已归档任务只读：排队中的派发/重试若在归档后才执行，绝不能 create_task
    # 重置状态或 set_status(running) 把 closed 任务重新拉活（2026-12-22 fuzzer 实锤）。
    if task_state is not None:
        try:
            _prev = task_state.get_task(task_id)
            if _prev and _prev.get("lifecycle") == task_state.LIFECYCLE_CLOSED:
                return {"ok": False, "code": "TASK_CLOSED",
                        "speak": "任务 %s 已归档，不能重新派发" % task_id}
        except Exception:
            pass

    # ⓪ 入口级安全闸(2026-12-05, 所有投递路径必经): 放在脱敏前执行，确保基于路径/金额的安全规则不被脱敏致盲
    src = (source or "").strip() or "console"
    try:
        import task_executor as _te
        verdict, gate_note = _te.entry_gate(text, src)
    except Exception:
        verdict, gate_note = "pass", "gate_unavailable"
    if verdict == "deny":
        msg = "任务被安全闸拒绝:" + gate_note
        _dbg("entry gate DENY [%s] %s" % (src, gate_note))
        if task_state is not None:
            try:
                if not task_state.get_task(task_id):
                    task_state.create_task(task_id, agent_resolved, "[安全闸拒绝]",
                                           model_override)
                task_state.set_meta(task_id, "source", src)
                task_state.set_status(task_id, "failed", msg)
                task_state.set_meta(task_id, "error",
                                    {"code": "SAFETY_GATE", "category": "bridge",
                                     "label": "安全闸拒绝", "hint": gate_note,
                                     "rule": "entry_gate"})
            except Exception:
                pass
        _record_failure_ledger(agent_resolved, {"code": "SAFETY_GATE",
                                                 "category": "bridge"},
                               stage="detect", source=src, ui_state="blocked")
        return {"ok": False, "speak": msg}

    # ⓪·2 技能风险闸: 文本闸看不见"调用了哪个技能", 付款/对外操作类技能按入口分级
    if skill:
        s_verdict, s_note = _skill_gate(skill, agent_resolved, src)
        if s_verdict == "deny":
            msg = "技能调用被安全闸拒绝:" + s_note
            _dbg("skill gate DENY [%s] %s" % (src, s_note))
            if task_state is not None:
                try:
                    if not task_state.get_task(task_id):
                        task_state.create_task(task_id, agent_resolved, "[技能安全闸拒绝]",
                                               model_override)
                    task_state.set_meta(task_id, "source", src)
                    task_state.set_status(task_id, "failed", msg)
                    task_state.set_meta(task_id, "error",
                                        {"code": "SKILL_GATE", "category": "bridge",
                                         "label": "技能安全闸拒绝", "hint": s_note,
                                         "rule": "skill_gate"})
                except Exception:
                    pass
            _record_failure_ledger(agent_resolved, {"code": "SKILL_GATE",
                                                     "category": "bridge"},
                                   stage="detect", source=src,
                                   ui_state="blocked")
            return {"ok": False, "speak": msg}

    # ① 系统性意图判定: 先确定最终目标任务 id，再在最终 task_id 下执行出站隐私防火墙，
    #    避免按新 task_id 脱敏却把占位符塞进旧任务会话导致占位符错配。
    _cont = None
    if task_state is not None and auto_continue and src not in ("recurring", "schedule"):
        try:
            _cont = task_state.resolve_continuation(text, agent=agent)
        except Exception:
            _cont = None
    _eff_tid = (_cont.get("task_id") or task_id) if _cont else task_id
    _eff_agent = ((_cont.get("agent") or agent_resolved) if _cont else agent_resolved) or ""

    # ⓪·0 出站隐私防火墙（beta.5 B5-P2/P3/P4，含附件扫描，默认关闭；开启后 fail-closed）
    _pf_ok, text, _pf_meta = _privacy_guard_outbound(
        text, task_id=_eff_tid, agent=_eff_agent,
        op=("follow_up" if _cont else "dispatch"),
        attachments=attachments,
    )
    if not _pf_ok:
        return {
            "ok": False,
            "code": _pf_meta.get("code") or "SECRET_BLOCKED",
            "speak": _pf_meta.get("message") or "隐私防火墙已阻止外发",
        }

    if _cont:
        target = _cont.get("task_id") or ""
        _tst = _cont.get("status")
        if _tst == "paused":
            return {"ok": False, "code": "TASK_PAUSED", "task_id": target,
                    "continued": True,
                    "speak": f"任务 {target} 已暂停，请先在任务中心恢复再继续。"}
        target_agent = (_cont.get("agent") or agent_resolved or "")
        if _tst in (task_state.QUEUED, task_state.DISPATCHING,
                    task_state.RUNNING):
            n = task_state.queue_follow_up(target, text)
            _dbg("follow_up queued for %s (n=%s)" % (target, n))
            try:
                kick_follow_up_worker()
            except Exception:
                pass
            return {"ok": True, "queued": n, "task_id": target,
                    "continued": True, "waiting_turn": True,
                    "speak": f"任务 {target} 还在执行中,本次跟进已排队"
                             f"(第 {n} 条),该单完成后自动续发"}
        _dbg("intent=continue -> %s (%s)" % (target, _tst))
        result = follow_up(target, text, agent=target_agent)
        if isinstance(result, dict):
            result = dict(result)
            result.setdefault("task_id", target)
            result.setdefault("continued", True)
        return result

    # ①·5 额度耗尽自动降级(2026-12-21, 确定性离线规则, 不依赖任何大模型):
    #   状态: agent_errors.quota_blocked(agent) —— 该执行体付费档报过 QUOTA_EXHAUSTED 且
    #         还没等到付费档成功记录; 表: model_catalog 的 free 标记(静态目录)。
    #   规则: 付费额度已知耗尽 + 本次没显式点名模型 → 直接选目录里的免费档, 不再先撞付费档;
    #         该执行体目录里没有免费档 → 不降级(照旧执行, 失败会明确落 QUOTA_EXHAUSTED)。
    _auto_fb_from = None
    if model_override is None:
        try:
            import agent_errors as _ae_qs
            if _ae_qs.quota_blocked(agent_resolved) and model_catalog is not None:
                _qm0 = model_catalog.free_model(agent_resolved, text or "")
                if _qm0:
                    _auto_fb_from = ""
                    model_override = _qm0
        except Exception:
            pass

    # ② 全新任务(含项目记忆注入 FR-C08 + 建链 FR-C06)
    # 项目 memory.md 自动携带(2026-12-13 提前到建任务之前): 发给执行体的正文是
    # 注入后的 text, 任务记录里仍存原文 raw_text(任务中心显示/跟进取路径用原文)。
    # 提前是为了让下面的输入长度闸量到**真正要发出去的**文本 —— 注入的记忆
    # 同样占输入框。
    raw_text = text
    memory_info: dict = {}
    try:
        import agent_memory
        text, memory_info = agent_memory.inject_memory_with_meta(text)
    except Exception:
        pass
    # 若项目记忆注入了额外文本，再过一遍出站隐私防火墙（已有占位符不受影响）
    if memory_info and text != raw_text:
        _pf_ok2, text, _pf_meta2 = _privacy_guard_outbound(
            text, task_id=task_id, agent=agent_resolved, op="dispatch"
        )
        if not _pf_ok2:
            return {
                "ok": False,
                "code": _pf_meta2.get("code") or "SECRET_BLOCKED",
                "speak": _pf_meta2.get("message") or "隐私防火墙已阻止外发",
            }
        if _pf_meta2.get("action") == "redacted":
            _pf_meta = _pf_meta2
    # ⓪·3 输入长度闸(2026-12-13): 文本装不进执行体的输入框/模型上下文时不再
    #    发出去。此前 WorkBuddy/CodeBuddy 超过 100,000 字会被输入框**静默截断**
    #    (界面无提示): 任务看着发出去了, 实际只发了前半段; Trae/豆包超过模型
    #    上下文会报错或答非所问。没点名执行体 → 改派一个装得下的(低价档);
    #    点名了 → 明确拒绝并给出可行的替代。任何情况下都不截断后发送。
    size = _size_gate(text, agent_resolved, model_override, effort,
                      pinned=bool(agent) or agent_resolved != default_agent())
    if size["action"] == "deny":
        msg = "任务没有发出:" + size["speak"]
        _dbg("size gate DENY [%s] %s" % (src, " / ".join(
            size["fit"]["reasons"])[:160]))
        if task_state is not None:
            try:
                if not task_state.get_task(task_id):
                    task_state.create_task(task_id, agent_resolved, raw_text,
                                           model_override)
                task_state.set_meta(task_id, "source", src)
                task_state.set_status(task_id, "failed", msg)
                task_state.set_meta(task_id, "error",
                                    {"code": "INPUT_TOO_LONG", "category": "bridge",
                                     "label": "文本过长", "hint": size["speak"],
                                     "rule": "size_gate",
                                     "chars": size["fit"]["chars"],
                                     "est_tokens": size["fit"]["est_tokens"]})
            except Exception:
                pass
        _record_failure_ledger(agent_resolved, {"code": "INPUT_TOO_LONG",
                                                 "category": "bridge"},
                               stage="detect", source=src,
                               ui_state="blocked")
        return {"ok": False, "speak": msg, "code": "INPUT_TOO_LONG"}
    if size["action"] == "reroute":
        agent_resolved = size["agent"]
        _route_kind = "reroute_size"
    if size.get("model"):
        model_override = size["model"]

    # ⓪·4 任务级产品档位(2026-12-14 修正): 这里只做**能力校验**, 不碰 UI。
    #     真正的切换必须在各执行体新建会话/选完模型之后进行 —— 提前切会被
    #     新会话重置; CodeBuddy 在没有聊天面板时还会直接找不到控件。
    if context_tier or thinking_level or max_mode is not None:
        tier = _validate_tiers(agent_resolved, context_tier,
                               thinking_level, max_mode)
        if not tier["ok"]:
            msg = "任务没有发出:产品档位不支持 —— " + str(tier.get("err") or "")
            _dbg("tier validate FAILED [%s] %s" % (agent_resolved, tier.get("err")))
            if task_state is not None:
                try:
                    if not task_state.get_task(task_id):
                        task_state.create_task(task_id, agent_resolved, raw_text,
                                               model_override)
                    task_state.set_meta(task_id, "source", src)
                    task_state.set_status(task_id, "failed", msg)
                    task_state.set_meta(task_id, "error",
                                        {"code": "TIER_SWITCH_FAILED",
                                         "category": "bridge",
                                         "label": "档位不支持",
                                         "hint": str(tier.get("err") or ""),
                                         "rule": "tier_switch"})
                except Exception:
                    pass
            _record_failure_ledger(agent_resolved, {
                "code": "TIER_SWITCH_FAILED", "category": "bridge"},
                stage="detect", source=src, ui_state="blocked")
            return {"ok": False, "speak": msg, "code": "TIER_SWITCH_FAILED"}

    if task_state is not None:
        _preserved_dispatch_meta = {}
        try:
            _pre_ct = task_state.get_task(task_id)
            if _pre_ct and _pre_ct.get("lifecycle") == task_state.LIFECYCLE_CLOSED:
                return {"ok": False, "code": "TASK_CLOSED",
                        "speak": "任务 %s 已归档，不能重新派发" % task_id}
            # beta.4 G4: 异步派发受理后、worker 进入 deliver 前用户可能已停止/暂停；
            # create_task 会把状态重置为 dispatching，必须先拒绝，避免复活已取消任务。
            _pre_st = str((_pre_ct or {}).get("status") or "")
            if _pre_st in ("cancelled", "paused"):
                return {"ok": False,
                        "code": "CANCELLED" if _pre_st == "cancelled" else "PAUSED",
                        "speak": ("任务已停止，不再投递" if _pre_st == "cancelled"
                                  else "任务已暂停，不再投递")}
            if isinstance(_pre_ct, dict):
                for _mk in ("worktree", "worktree_path", "worktree_branch", "route_decision"):
                    if _pre_ct.get(_mk) is not None:
                        _preserved_dispatch_meta[_mk] = _pre_ct.get(_mk)
        except Exception:
            pass
        task_state.create_task(task_id, agent_resolved, raw_text, model_override)
        _set_route_reason(task_id, _route_kind, agent_resolved)
        try:
            task_state.set_meta(task_id, "model_explicit", bool(_explicit_model))
            # beta.4 M10: 本地可观测字段 model_source（explicit / auto / auto_fallback）
            task_state.set_meta(task_id, "model_source",
                                "explicit" if _explicit_model
                                else ("auto_fallback" if _auto_fb_from is not None
                                      else "auto"))
            for _mk, _mv in _preserved_dispatch_meta.items():
                task_state.set_meta(task_id, _mk, _mv)
            if _pf_meta and _pf_meta.get("action") == "redacted":
                task_state.set_meta(task_id, "privacy", {
                    "redacted": True,
                    "sensitivity": _pf_meta.get("sensitivity") or "confidential",
                    "rule_hits": _pf_meta.get("rule_hits") or {},
                    "placeholder_count": int(_pf_meta.get("placeholder_count") or 0),
                })
        except Exception:
            pass
        # 版本同步(2026-12-22): 当前安装版本不在实测基线内时非阻断标记，
        # 任务卡/事件可追踪；失败时作为反馈线索（反馈流程见 FEATURE-POINT-SOP）。
        _mark_version_untested(task_id, agent_resolved)
        if size.get("note"):
            # 改派记录 / 超出实测范围的告警: 任务卡可追溯"为什么换了执行体/模型"
            try:
                task_state.set_meta(task_id, "size_gate", size["note"])
            except Exception:
                pass
        # effort(M-7): create_task 会覆盖 dispatch 受理时的登记, 补写
        if effort:
            try:
                task_state.set_meta(task_id, "effort", effort)
            except Exception:
                pass
        # 任务级产品档位: 记录用户要求的档位; 投递分支只有在回读验证通过后
        # 才会成功返回, 所以任务成功即代表这些档位已生效。
        _tiers_req = []
        if context_tier:
            _tiers_req.append({"kind": "context", "level": context_tier})
        if thinking_level:
            _tiers_req.append({"kind": "thinking", "level": thinking_level})
        if max_mode is not None:
            _tiers_req.append({"kind": "max", "on": bool(max_mode)})
        if _tiers_req:
            try:
                task_state.set_meta(task_id, "tiers", _tiers_req)
            except Exception:
                pass
        # 记忆携带(2026-12-14): 任务详情里能看到这单带了哪份 memory.md
        if memory_info:
            try:
                task_state.set_meta(task_id, "memory", {
                    "injected": True,
                    "chars": memory_info.get("chars") or 0,
                    "path": memory_info.get("path") or "",
                    "source": "memory.md",
                })
            except Exception:
                pass
        # 能力参数(2026-12-10): 附件/技能/模式同样会被 create_task 覆盖, 补写
        for _k, _v in (("attachments", attachments), ("skill", skill),
                       ("mode", mode)):
            if _v:
                try:
                    task_state.set_meta(task_id, _k, _v)
                except Exception:
                    pass
        # 来源入口入档(2026-12-05): 任务可追溯"从哪个入口来"
        try:
            task_state.set_meta(task_id, "source", src)
        except Exception:
            pass
        if _auto_fb_from is not None:
            try:
                task_state.set_meta(task_id, "model_fallback", {
                    "from": _auto_fb_from, "to": str(model_override or ""),
                    "reason": "QUOTA_EXHAUSTED", "ts": time.time()})
                task_state.add_event(task_id, "model", "付费额度已耗尽，自动改用免费档",
                                     str(model_override or ""))
            except Exception:
                pass
            _set_route_reason(task_id, "fallback_model", agent_resolved)

    # beta.4 M2-B: 429 跨进程冷却/熔断闸门 —— 冷却期内不再打上游，直接失败并给出可重试时间
    try:
        import agent_errors as _ae_cd
        _cd = _ae_cd.rate_gate(agent_resolved, str(model_override or ""))
    except Exception:
        _cd = None
    if _cd:
        _left = int(_cd.get("remaining_s") or 1)
        _cd_msg = "请求被限流，冷却中（约 %d 秒后可重试）" % _left
        try:
            if task_state is not None:
                task_state.set_status(task_id, task_state.FAILED, _cd_msg)
                task_state.set_meta(task_id, "error", {
                    "code": "RATE_LIMITED", "category": "account",
                    "label": "请求被限流", "hint": _cd_msg,
                    "retry_after": _left, "rule": "rate_cooldown"})
                task_state.set_meta(task_id, "rate_limit", {
                    "retry_after": _left, "ts": time.time(),
                    "action": "wait_retry",
                    "cooldown_until": _cd.get("until"),
                    "failures": int(_cd.get("count") or 0),
                    "circuit_open": bool(_cd.get("circuit_open")),
                    "half_open": bool(_cd.get("half_open")),
                    "half_open_busy": bool(_cd.get("half_open_busy")),
                    "phase": _cd.get("phase") or ("half_open_busy"
                                                  if _cd.get("half_open")
                                                  else "open")})
                task_state.add_event(task_id, "rate_limit",
                                     "限流冷却中，暂不投递",
                                     "约 %d 秒后可重试" % _left)
                _set_route_reason(task_id, "rate_limited", agent_resolved)
        except Exception:
            pass
        _record_failure_ledger(agent_resolved, {"code": "RATE_LIMITED",
                                                 "category": "account"},
                               stage="detect", source=src, ui_state="blocked")
        return {"ok": False, "speak": _cd_msg, "code": "RATE_LIMITED"}

    # ②·pre 执行前置判定(必经闸门, 2026-12-01 用户定则成文):
    #   先判执行体当前状态与任务归属, 再决定 继续接上/新会话/排队。
    pf = preflight(agent_resolved, task_id)
    _dbg("preflight %s[%s]: %s (%s)"
         % (task_id, agent_resolved, pf["action"], pf.get("reason", "")))
    try:
        if task_state is not None:
            task_state.set_meta(task_id, "preflight",
                                {"action": pf["action"],
                                 "reason": pf.get("reason", "")})
    except Exception:
        pass
    if pf["action"] == "reject":
        _rej_reason = pf.get("reason") or "前置判定拒绝投递"
        if "正在处理" in _rej_reason:
            _set_route_reason(task_id, "wait_busy", agent_resolved)
        _rej_code = ("AGENT_BUSY" if "正在处理" in _rej_reason
                     else "PREFLIGHT_REJECT")
        # 2026-12-18 实机(OpenCode busy): 此前直接 return, 任务停在 dispatching
        # 永不收口。拒绝也必须把任务落到 failed + error，让任务中心/调用方可追踪。
        if task_state is not None:
            try:
                task_state.set_status(task_id, task_state.FAILED, _rej_reason)
                task_state.set_meta(task_id, "error", {
                    "code": _rej_code, "category": "bridge",
                    "label": ("执行体忙碌" if _rej_code == "AGENT_BUSY"
                              else "前置判定拒绝"),
                    "hint": _rej_reason, "rule": "preflight"})
            except Exception:
                pass
        _record_failure_ledger(agent_resolved, {"code": _rej_code,
                                                 "category": "bridge"},
                               stage="detect", source=src,
                               ui_state="blocked")
        return {"ok": False, "speak": _rej_reason, "code": _rej_code}

    # (项目记忆已在建任务前注入, 见 ② 处的说明 —— 输入长度闸要量到注入后的文本)
    # new_session 决策 → WB 先开全新会话(不接在当前活动会话上)
    if pf["action"] == "deliver_new_session" and wb_family.is_workbuddy(agent_resolved):
        try:
            _pre = _with_desk(agent_resolved, task_id,
                              wb_family.driver_for(agent_resolved).new_chat)
            if isinstance(_pre, dict) and _pre.get("code") == "DESK_LOCK_TIMEOUT":
                _dl_msg = _pre.get("speak") or "等待桌面锁超时"
                if task_state is not None:
                    try:
                        task_state.set_status(task_id, task_state.FAILED, _dl_msg)
                        task_state.set_meta(task_id, "error", {
                            "code": "DESK_LOCK_TIMEOUT", "category": "bridge",
                            "label": "等待桌面锁超时", "hint": _dl_msg,
                            "retryable": True, "rule": "desk_lock"})
                        task_state.add_event(task_id, "error",
                                             "等待桌面锁超时", _dl_msg[:160])
                    except Exception:
                        pass
                _record_failure_ledger(
                    agent_resolved, {"code": "DESK_LOCK_TIMEOUT",
                                     "category": "bridge"},
                    stage="detect", source=src, ui_state="blocked")
                return {"ok": False, "code": "DESK_LOCK_TIMEOUT",
                        "speak": _dl_msg}
            if isinstance(_pre, dict) and _pre.get("aborted"):
                return {"ok": False, "code": _pre.get("code"),
                        "speak": _pre.get("speak") or "任务已取消"}
        except Exception:
            pass
    # 运行态(2026-12-14): 从这里开始才算真正交给执行体, 之前都是受理/校验。
    # UI 依据 phase + events 显示过程, 不再把整个执行期都叫 "dispatching"。
    if task_state is not None:
        try:
            _cur_task = task_state.get_task(task_id) or {}
            _cur_pre = _cur_task.get("status")
            if _cur_task.get("lifecycle") == task_state.LIFECYCLE_CLOSED:
                return {"ok": False, "code": "TASK_CLOSED",
                        "speak": "任务 %s 已归档，取消执行" % task_id}
            if _cur_pre in ("cancelled", "paused"):
                return {"ok": False, "code": _cur_pre.upper(),
                        "speak": "任务在派发前已被用户停止/暂停"}
            task_state.set_status(task_id, task_state.RUNNING)
            task_state.set_phase(task_id, "preparing", "准备执行体",
                                 agent_resolved)
        except Exception:
            pass
    result = _with_desk(
        agent_resolved, task_id,
        lambda: _deliver_impl(task_id, text, agent_resolved, model_override,
                              effort=effort, attachments=attachments,
                              skill=skill, mode=mode,
                              context_tier=context_tier,
                              thinking_level=thinking_level,
                              max_mode=max_mode))
    if isinstance(result, dict) and result.get("aborted"):
        return {"ok": False, "code": result.get("code"),
                "speak": result.get("speak") or "任务已取消"}
    if not result.get("ok"):
        err = result.get("speak") or ""
        _retry_ok = True
        if task_state is not None:
            try:
                _t_rt = task_state.get_task(task_id) or {}
                if _t_rt.get("lifecycle") == task_state.LIFECYCLE_CLOSED or \
                        _t_rt.get("status") in ("cancelled", "paused"):
                    _retry_ok = False
            except Exception:
                pass
        if _retry_ok and _can_auto_retry(result):
            _dbg("transient retry (safe, not_sent): %s" % err[:90])
            time.sleep(8)
            result = _with_desk(
                agent_resolved, task_id,
                lambda: _deliver_impl(task_id, text, agent_resolved,
                                      model_override, effort=effort,
                                      attachments=attachments, skill=skill,
                                      mode=mode,
                                      context_tier=context_tier,
                                      thinking_level=thinking_level,
                                      max_mode=max_mode))
            if isinstance(result, dict) and result.get("aborted"):
                return {"ok": False, "code": result.get("code"),
                        "speak": result.get("speak") or "任务已取消"}
    # ①·6 结果侧的额度识别与自动降级(2026-12-21, 纯本地规则: 错误分类码 + 目录 free 标记):
    #   a) 有些执行体把额度提示当普通回复吐出来(实测 WB: 回复正文就是"积分已用完…") →
    #      整段只是提示语时改判失败, 不当任务结果;
    #   b) 失败且分类码=QUOTA_EXHAUSTED → 记 quota_blocked(agent); 若本次不是免费档且目录里
    #      有免费模型 → 自动用免费模型重投一次(任务事件 + model_fallback 记明);
    #   c) 成功且本次是**非免费档**跑通的 → 说明付费额度恢复, 清掉 quota_blocked。
    _pre_meta = _TASK_META.get(task_id) or {}
    _attempted = _pre_meta.get("model")
    result = _normalize_reply_result(result)
    try:
        import agent_errors as _ae_qr
    except Exception:
        _ae_qr = None
    if result.get("ok"):
        try:
            import agent_errors as _ae_rclr
            _ae_rclr.clear_rate_limit(agent_resolved, str(_attempted or ""))
        except Exception:
            pass
    if not result.get("ok"):
        _fb_code = ""
        if _ae_qr is not None:
            try:
                _fb_code = str(_ae_qr.classify(str(result.get("speak") or ""))
                               .get("code") or "")
            except Exception:
                _fb_code = ""
        if _fb_code == "QUOTA_EXHAUSTED":
            try:
                _ae_qr.note_quota_exhausted(agent_resolved, _attempted or "",
                                            str(result.get("speak") or ""))
            except Exception:
                pass
            if _explicit_model:
                # B4-38/M2: 用户显式指定模型时永不自动降级到免费档
                try:
                    if task_state is not None:
                        task_state.set_meta(task_id, "model_fallback_blocked", {
                            "from": str(_attempted or ""),
                            "reason": "QUOTA_EXHAUSTED", "ts": time.time(),
                            "rule": "explicit_model_pin"})
                        task_state.add_event(
                            task_id, "model", "显式模型不自动降级",
                            "原模型 %s 额度不足，保留原选择，等待用户处理"
                            % (_attempted or "?"))
                except Exception:
                    pass
                result = dict(result)
                result["code"] = "FALLBACK_FORBIDDEN"
                result["speak"] = (result.get("speak") or "") + \
                    "（显式指定模型，不自动降级）"
                _fb_model = None
            else:
                _fb_model = _quota_fallback_model(agent_resolved, _attempted, text)
            if _fb_model:
                _dbg("quota fallback: %s 模型 %s 额度耗尽 -> 自动改用免费档 %s"
                     % (task_id, _attempted or "?", _fb_model))
                try:
                    if task_state is not None:
                        task_state.set_meta(task_id, "model_fallback", {
                            "from": str(_attempted or ""), "to": _fb_model,
                            "reason": "QUOTA_EXHAUSTED", "ts": time.time()})
                        task_state.add_event(task_id, "model",
                                             "额度用完，自动改用免费档", _fb_model)
                except Exception:
                    pass
                model_override = _fb_model
                result = _with_desk(
                    agent_resolved, task_id,
                    lambda: _deliver_impl(task_id, text, agent_resolved, _fb_model,
                                          effort=effort, attachments=attachments,
                                          skill=skill, mode=mode,
                                          context_tier=context_tier,
                                          thinking_level=thinking_level,
                                          max_mode=max_mode))
                if isinstance(result, dict) and result.get("aborted"):
                    return {"ok": False, "code": result.get("code"),
                            "speak": result.get("speak") or "任务已取消"}
        elif _fb_code == "RATE_LIMITED":
            result = dict(result)
            result["code"] = "RATE_LIMITED"
            try:
                _ra = _retry_after_seconds(str(result.get("speak") or ""))
                _cd_ent = None
                try:
                    import agent_errors as _ae_rl
                    _cd_ent = _ae_rl.record_rate_limit(
                        agent_resolved, str(_attempted or ""), _ra)
                except Exception:
                    _cd_ent = None
                if task_state is not None:
                    _wait_ra = _ra if _ra is not None else (
                        (_cd_ent or {}).get("retry_after"))
                    _circuit = bool((_cd_ent or {}).get("circuit_open"))
                    task_state.set_meta(task_id, "rate_limit", {
                        "retry_after": _wait_ra, "ts": time.time(),
                        "action": "wait_retry",
                        "cooldown_until": (_cd_ent or {}).get("until"),
                        "failures": int((_cd_ent or {}).get("count") or 1),
                        "circuit_open": _circuit})
                    task_state.add_event(
                        task_id, "rate_limit",
                        "限流熔断已触发" if _circuit else "请求被限流，暂不自动重试",
                        ("冷却 %s 秒（连续 %s 次）" % (
                            int(_wait_ra), int((_cd_ent or {}).get("count") or 1)))
                        if _wait_ra is not None
                        else "请稍后重试或换模型/执行体")
                    _set_route_reason(task_id, "rate_limited", agent_resolved)
            except Exception:
                pass
    else:
        if _ae_qr is not None:
            try:
                if _ae_qr.quota_blocked(agent_resolved) and model_catalog is not None:
                    _mi = (model_catalog.model_info(agent_resolved, _attempted)
                           if _attempted else None)
                    if _mi and not _mi.get("free"):
                        _ae_qr.clear_quota_block(agent_resolved)
            except Exception:
                pass
    meta = _TASK_META.pop(task_id, {}) or {}
    # 会话柄先入档: 下面的分叉自动续答要走 follow_up(靠会话记录/标题定向)。
    _record_session(task_id, agent_resolved, text, result, t0, meta,
                    turn=1)
    final_status = "done" if result.get("ok") else "failed"
    _waiting_user = bool(result.get("waiting_user"))
    _partial_text = str(result.get("partial_text") or "")
    _uncertain = bool(result.get("uncertain") or
                      (_partial_text and not result.get("ok")
                       and not _waiting_user))
    if _waiting_user:
        # B3-01 T4: 执行体在等用户回答（ask-user）——不是失败，落 awaiting_input
        final_status = task_state.AWAITING_INPUT if task_state is not None \
            else "awaiting_input"
    elif _uncertain:
        final_status = "failed"
    fork_error = None
    # 上游排队/模型拥挤横幅不是任务结果(2026-12-14 Trae Kuka-T 实测: 返回
    # 「排队提醒 当前模型请求量较高，你目前排在 1852 位」被误判为 done)。
    if final_status == "done":
        _sp = (result.get("speak") or "").strip()
        if len(_sp) < 260 and ("排队提醒" in _sp and ("目前排在" in _sp or "请求量较高" in _sp)):
            final_status = "failed"
            result["ok"] = False
    # 2026-12-19 修正: 进入 _settle_fork 之前先检查是否已被 stop/pause，
    # 防止已取消任务在停止后再触发自动分叉点击。
    _already_user_stopped = False
    if task_state is not None:
        try:
            _cur_chk = (task_state.get_task(task_id) or {}).get("status")
            _already_user_stopped = _cur_chk in ("cancelled", "paused")
        except Exception:
            _already_user_stopped = False
    # 控制面·分叉处置(2026-11-29; 2026-12-14 重写): 只有回复末尾**真的在等
    # 用户动作**才算分叉(旧逻辑对整段回复做关键词匹配, 会把已完成任务误挂成
    # awaiting_input 一挂 24h)。规则给得出安全答案的立即同会话续答 —— 此前
    # 这里只把任务标成"等你处理", 能自动答的问题也从没真正发出去。
    if final_status == "done" and not _already_user_stopped:
        try:
            settle = _settle_fork(task_id, result.get("speak") or "", raw_text,
                                  agent_resolved, model=meta.get("model"))
            final_status = settle["status"]
            result["speak"] = settle["speak"]
            fork_error = settle.get("error")
        except Exception:
            pass
    if task_state is not None:
        # 用户控制态不被覆盖(2026-11-29 stop 竞态教训: 后台投递线程收尾
        # 会把 stop_task 刚写的 cancelled/paused 冲掉)
        try:
            cur = (task_state.get_task(task_id) or {}).get("status")
            if cur in ("cancelled", "paused"):
                # 2026-12-19 实机: 运行中暂停时首轮其实已经跑完；旧逻辑直接
                # return 把回复/轮次记录全丢了，恢复跟进后 turns_detail 只有
                # 第 2 轮。保持 paused 状态不变，但仍保存已完成的首轮结果。
                if cur == "paused" and result.get("ok"):
                    _preserve_paused_turn(task_id, raw_text, result,
                                          time.monotonic() - t0)
                if cur == "cancelled":
                    try:
                        import worktree_manager as _wm_cl
                        _wm_cl.cleanup_if_clean(task_id, reason="auto_clean_cancelled")
                    except Exception:
                        pass
                _dbg("task %s keep user-state %s (skip %s)"
                     % (task_id, cur, final_status))
                return result
        except Exception:
            pass
        _out_reply = (_partial_text if _uncertain else
                      (result.get("speak") or ""))
        task_state.set_status(task_id, final_status, _out_reply)
        if final_status == "failed":
            try:
                import worktree_manager as _wm_fl
                _wm_fl.cleanup_if_clean(task_id, reason="auto_clean_failed")
            except Exception:
                pass
        if _waiting_user:
            try:
                _wu_reason = str(result.get("speak") or "执行体在等你回答")[:200]
                task_state.set_meta(task_id, "turn_result", {
                    "status": "waiting_user", "error_code": "ASK_USER",
                    "reason": _wu_reason,
                    "actions": [{"action": "answer", "label": "去回答"}]})
                task_state.set_meta(task_id, "error", None)
                task_state.set_meta(task_id, "needs_action", {
                    "kind": "answer", "reason": _wu_reason})
                task_state.add_event(task_id, "turn_state",
                                     "执行体在等你回答", _wu_reason[:160])
            except Exception:
                pass
            try:
                _notify_needs_user(task_id, "", "执行体在等你回答")
            except Exception:
                pass
        elif _uncertain:
            try:
                task_state.set_meta(task_id, "turn_result", {
                    "status": "uncertain",
                    "keep_partial": _partial_text,
                    "error_code": result.get("error_code") or "TIMEOUT",
                    "reason": "执行超时，可能已部分完成，请确认处理方式",
                    "actions": [
                        {"action": "accept", "label": "按完成处理"},
                        {"action": "recollect", "label": "重新采集"},
                        {"action": "retry", "label": "重试"}]})
                task_state.set_meta(task_id, "needs_action", {
                    "kind": "uncertain",
                    "reason": "执行超时，已保留部分正文，请确认是否已完成"})
                task_state.set_meta(task_id, "error", {
                    "code": "UNCERTAIN", "category": "timeout",
                    "label": "待确认（可能已完成）",
                    "hint": "执行在时限内未完成，已保留部分正文；请按完成处理、重新采集或重试",
                    "retryable": True, "rule": "turn_judge"})
                task_state.add_event(task_id, "turn_state",
                                     "待确认（可能已完成）",
                                     "已保留 %d 字部分正文" % len(_partial_text))
            except Exception:
                pass
            _record_failure_ledger(agent_resolved, {
                "code": "UNCERTAIN", "category": "timeout"},
                stage="wait", source="deliver",
                seconds=time.monotonic() - t0, ui_state="uncertain")
        if final_status in ("done", "awaiting_input"):
            try:
                task_state.record_first_turn(
                    task_id, raw_text, _out_reply,
                    time.monotonic() - t0)
            except Exception:
                pass
            try:
                import agent_errors
                agent_errors.record_health(agent_resolved, True,
                                           source="deliver")
            except Exception:
                pass
        _notify_task_status(task_id, final_status, result.get("speak") or "")
        # 错误归位(2026-11-29 用户定则): 失败必须分类落账——任务挂 error 字段,
        # 执行体挂健康账本;控制台/SDK/onboard 从这两处读,不再有散落的报错文本
        if final_status == "failed" and not fork_error and not _uncertain:
            try:
                import agent_errors
                err = agent_errors.classify(result.get("speak") or "")
                if result.get("code") == "FALLBACK_FORBIDDEN":
                    err = {
                        "code": "FALLBACK_FORBIDDEN", "category": "account",
                        "label": "显式模型不自动降级",
                        "hint": "用户显式指定了模型，额度不足时不自动改用其它模型；请换模型或充值后重试",
                        "raw": str(result.get("speak") or "")[:500],
                        "retryable": False, "rule": "explicit_model_pin",
                    }
                task_state.set_meta(task_id, "error", err)
                if err.get("code") == "USER_INTERRUPTED":
                    # 用户接管桌面不是执行体故障: 不污染健康账本, 标记待用户处理
                    task_state.set_meta(task_id, "needs_action", {
                        "kind": "user_interrupted",
                        "reason": err.get("hint") or err.get("label") or "检测到用户操作"})
                    _notify_needs_user(task_id, "",
                                       err.get("label") or "检测到用户操作")
                else:
                    agent_errors.record_health(
                        agent_resolved, False, result.get("speak") or "",
                        source="deliver", stage=_failure_stage(err.get("code")),
                        seconds=time.monotonic() - t0)
                if err.get("code") in ("SEND_FAIL", "PERMISSION"):
                    # 客户端弹了允许/权限、或发送被界面拦住: 控制台显式提醒
                    task_state.set_meta(task_id, "needs_action", {
                        "kind": "permission",
                        "reason": err.get("hint") or err.get("label") or "客户端需要你处理"})
                    _notify_needs_user(task_id, "",
                                       err.get("label") or "客户端需要你处理")
            except Exception:
                pass
        if fork_error:
            try:
                task_state.set_meta(task_id, "error", fork_error)
                _record_failure_ledger(
                    agent_resolved, fork_error, stage="wait", source="deliver",
                    seconds=time.monotonic() - t0, ui_state="needs_user")
            except Exception:
                pass
        # FR-C06: 新任务自动建链(链头=本任务)
        try:
            if not task_state.chain_of_task(task_id):
                task_state.create_chain(task_id,
                                        (text or "")[:60],
                                        task_id, agent_resolved)
        except Exception:
            pass
        # FR-C09: 注意力事件(done/failed/stalled 三类在此; needs_confirm 在确认闸)
        try:
            import agent_events
            if not agent_events._consumers:
                agent_events.register_defaults()
            _ev_type = ("task.needs_confirm" if (_waiting_user or _uncertain)
                        else ("task.done" if result.get("ok") else "task.failed"))
            agent_events.emit(_ev_type,
                              task_id=task_id, agent=agent_resolved,
                              summary=(result.get("speak") or "")[:120])
        except Exception:
            pass
        try:
            if final_status == "done" and \
                    task_state.has_queued_follow_up(task_id):
                # 运行中排队的跟进：本轮一结束就唤醒 worker，不再等 30s 周期
                kick_follow_up_worker()
        except Exception:
            pass
    # (会话柄/sessions 记录已在分叉处置前由 _record_session 写入)
    return result


# 并行执行体(每任务独立会话, 可并行多任务): 2026-12-01 实验 A/B/C 实证
_PARALLEL_AGENTS = ("workbuddy", "workbuddy-ai", "doubao")


def preflight(agent: str, task_id: str) -> dict:
    """执行前置判定(必经闸门, 2026-12-01 用户定则成文)。

    Agent 做任务前必须先判当前任务状态:
      ① 有没有别的任务在跑?  ② 是不是我要做的那个任务?
      ③ 用户手动活动(UI 信号自动感知, 不需要用户报告)
    判完才决定: 继续接上 / 新会话投递 / 排队 / 拒绝。

    返回 {action, reason, checks}:
      deliver            — 直接投递(执行体空闲)
      deliver_new_session— 开新会话投递(并行执行体忙于别的任务/用户活动)
      reject             — 拒投(非并行执行体忙于别人的任务)
    判定过程写入 checks(可审计)。
    """
    checks = []

    # ⓪ 用户手动活动感知(v2.8, 仅 WB —— UI 信号自动判, 不问用户):
    #   停止按钮可见 = 有回合在跑(用户手动任务!); 活动会话非桥柄 =
    #   用户手动会话。WB 支持并行 → 开新会话投递, 绝不打断用户回合。
    if wb_family.is_workbuddy(agent):
        try:
            act = wb_family.driver_for(agent).activity_state()
            checks.append({"check": "user_activity", **{
                k: act.get(k) for k in
                ("stop_visible", "has_title", "is_bridge_session")}})
            if act.get("stop_visible"):
                checks.append({"check": "user_turn_running",
                               "decision": "new_session_no_interrupt"})
                return {"action": "deliver_new_session",
                        "reason": "检测到用户回合正在执行(停止按钮可见),"
                                  " 本任务开新会话并行投递, 不打断",
                        "checks": checks}
        except Exception:
            checks.append({"check": "user_activity", "error": "unavailable"})

    # ① 桥内状态: 该执行体是否在跑任务? 在跑谁?
    # 2026-12-21: _busy 的值是 True(非并行执行体)或 agent 名(并行执行体), 不是任务号 ——
    # 任务号在 _busy_owner 里。此前直接把 _busy.get(agent) 当任务号, 报错文案成了
    # "正在处理 True"(实测 CodeBuddy 派发被拒时原样显示给用户)。
    busy_flag = _busy.get(agent)
    busy_task = _busy_owner.get(agent) if busy_flag else None
    if busy_flag and not busy_task:
        busy_task = agent if busy_flag is True else str(busy_flag)   # 没记 owner: 仍判忙
    busy_status = None
    if busy_flag and busy_task and task_state is not None:
        busy_status = (task_state.get_task(busy_task) or {}).get("status")
    checks.append({"check": "bridge_busy", "task": busy_task,
                   "status": busy_status})

    if busy_flag and busy_task != task_id \
            and busy_status in ("running", "dispatching", None):
        if agent in _PARALLEL_AGENTS:
            return {"action": "deliver_new_session",
                    "reason": "执行体正在跑 %s, 本任务开新会话并行投递"
                              % busy_task,
                    "checks": checks}
        return {"action": "reject",
                "reason": "执行体 %s 正在处理 %s, 本任务需排队稍后再试"
                          % (agent, busy_task),
                "checks": checks}

    # ② 会话归属(WB): 新任务默认新会话隔离 —— 不接在当前活动会话上
    # (用户可能正在会话里干活; new_chat 由调用方执行)。
    if wb_family.is_workbuddy(agent):
        checks.append({"check": "session_isolation",
                       "action": "new_chat_before_deliver"})

    return {"action": "deliver", "reason": "执行体空闲", "checks": checks}


def _pending_fork(task_id: str) -> dict:
    """任务上挂着的那条"待选择/待确认"(fork_pending 元数据)。"""
    try:
        if task_state is None:
            return {}
        return (task_state.get_task(task_id) or {}).get("fork_pending") or {}
    except Exception:
        return {}


def _pick_choice_option(options: list, text: str) -> str:
    """从用户跟进文本里解析选择卡选项(支持选项文字或 1-based 序号)。

    2026-12-19 修正: 否定语境保护（如「不要删除文件」绝不能误中「删除文件」），
    并按最长选项优先匹配避免短子串抢先命中。
    """
    clean = []
    for o in options or []:
        s = re.sub(r"^\d{1,2}[.、)）]\s*", "", str(o or "").strip()).strip()
        if s and s not in clean:
            clean.append(s)
    t = (text or "").strip()
    if not t or not clean:
        return ""
    neg_re = re.compile(r"(?:不要|不许|不准|别|勿|不选|不是|非|不能|不可)\s*$")
    for s in sorted(clean, key=len, reverse=True):
        pos = t.find(s)
        while pos >= 0:
            prefix = t[max(0, pos - 8):pos]
            if not neg_re.search(prefix):
                return s
            pos = t.find(s, pos + len(s))
    m = re.search(r"(?:第\s*|选\s*|选项\s*|选择\s*)([1-6])", t)
    if m:
        idx = int(m.group(1)) - 1
        if 0 <= idx < len(clean):
            return clean[idx]
    if re.fullmatch(r"\s*([1-6])\s*", t):
        idx = int(t.strip()) - 1
        if 0 <= idx < len(clean):
            return clean[idx]
    return ""


def _note_user_decision(task_id: str, agent: str, text: str,
                        pending: dict | None = None) -> dict | None:
    """用户的这条跟进是在回答"待选择/待确认": 记账 + 学习(选择类)。

    决策账本(2026-12-14)里, 用户怎么处理一条待办是最有价值的信号 ——
    同一张选择卡下次自动照此选(见 decisions.learn)。pending 由调用方在
    发送**前**读出、发送成功后再传入: 发送失败的答复不计入, 避免重试重复学习。
    """
    try:
        pending = _pending_fork(task_id) if pending is None else (pending or {})
        if not pending:
            return None
        import decisions as _dc
        rec = _dc.note_user_answer(task_id, agent, pending, text)
        task_state.add_event(task_id, "fork", "你已处理", (text or "")[:120])
        return rec
    except Exception:
        return None


def _follow_up_degrade_text(task_id: str, text: str) -> str:
    """旧任务不能切回原窗口时, 把原任务上下文随新任务一起带过去。"""
    t = (task_state.get_task(task_id) or {}) if task_state is not None else {}
    parts = []
    orig = (t.get("text") or t.get("first_prompt") or "").strip()
    if orig:
        parts.append("原任务：" + orig[:600])
    try:
        import agent_observability as obs
        rows = obs.task_turns(task_id) or []
    except Exception:
        rows = []
    if rows:
        for row in rows[-2:]:
            p = (row.get("prompt") or "").strip()
            r = (row.get("reply") or "").strip()
            if p:
                parts.append("之前用户：" + p[:200])
            if r:
                parts.append("之前回复：" + r[:600])
    else:
        last = (t.get("last_reply") or "").strip()
        if last:
            parts.append("上一轮回复：" + last[:800])
    if not parts:
        return text
    return ("[原任务上下文]\n" + "\n".join(parts)[:1800]
            + "\n[/原任务上下文]\n\n继续这个任务：" + text)


def follow_up(task_id: str, text: str, agent: str | None = None,
              settle: bool = True, _reentry: bool = False) -> dict:
    """Run-to-Done 跟进(v1.1.0):向既有任务会话续发,不新建会话。

    text 建议"继续完成剩余部分/加上 XX",前序产出仍在新执行体上下文里。
    返回 {ok, speak, turns};会话柄与回合数记录在该任务 sessions 记录上。
    settle(2026-12-14): 续发后执行体若又追问, 规则答得了的继续自动答。
    _reentry: 调用方已持有该执行体的忙标记(路由层自动续答), 不重复加锁。"""
    from cdp_driver import _dbg
    if task_state is not None:
        try:
            _why_budget = task_state.budget_exceeded(task_id)
            if _why_budget:
                _pause_for_budget(task_id, _why_budget)
                return _reject_result(
                    agent or "", "任务已达到预算上限，已暂停：" + _why_budget,
                    code="BUDGET_EXCEEDED", source="follow_up")
        except Exception:
            pass
    sess = None
    try:
        import agent_observability as obs
        sess = obs.session_detail(task_id)
    except Exception:
        pass
    _t_seed = {}
    if not sess:
        try:
            _t_seed = task_state.get_task(task_id) or {}
        except Exception:
            _t_seed = {}
    # ⓪·0 出站隐私防火墙（必须在 seeded/普通续发分支之前统一拦截，防止 mcp_server/org_loop 绕过）
    _pf_tgt = (
        agent
        or (sess.get("agent") if isinstance(sess, dict) else "")
        or _t_seed.get("active_agent")
        or _t_seed.get("agent")
        or ""
    )
    _pf_ok, text, _pf_meta = _privacy_guard_outbound(
        text, task_id=task_id, agent=_pf_tgt, op="follow_up"
    )
    if not _pf_ok:
        return _reject_result(
            _pf_tgt,
            _pf_meta.get("message") or "隐私防火墙已阻止外发",
            code=str(_pf_meta.get("code") or "SECRET_BLOCKED"),
            source="follow_up",
        )
    if not sess:
        if _t_seed.get("seed_context"):
            return _follow_up_seeded(task_id, text, agent,
                                     str(_t_seed.get("seed_context") or ""))
        return _reject_result(
            agent or "", "找不到任务 %s 的会话记录" % task_id,
            code="SESSION_MISMATCH", source="follow_up")
    # 入口级安全闸(2026-12-05): 跟进文本沿用原任务的入口策略
    # (语音任务的跟进仍按语音策略; 无人值守入口不能借 follow_up 绕闸)
    try:
        import task_executor as _te
        _src = (((task_state.get_task(task_id) or {}).get("source")
                 if task_state is not None else "") or "console")
        _v, _n = _te.entry_gate(text, _src)
    except Exception:
        _v, _n = "pass", ""
    if _v == "deny":
        return _reject_result(agent or sess.get("agent") or "",
                              "任务被安全闸拒绝:" + _n,
                              code="SAFETY_GATE", source="follow_up")
    tgt = agent or sess.get("agent")
    # 决策账本: 续发线程(控制台请求线程/续发 worker)不一定带任务上下文,
    # 这里显式标一次, 保证驱动层自动决策记到本任务。
    try:
        import agent_fork as _af_fu
        _af_fu.set_task_context(task_id, tgt)
    except Exception:
        pass
    reg = _registry().get(tgt) or {}
    if not reg.get("enabled"):
        return _reject_result(tgt or "", f"执行体 {tgt} 未启用,无法跟进",
                              code="DISABLED", source="follow_up")
    # 超时分级(KI-20261220-04): 续发与首轮同一套档位(选择卡应答/续发轮询/各驱动统一用 _to)
    _to, _to_info = task_timeout(reg, text, tgt)
    _record_timeout_tier(task_id, _to_info, "timeout_tier_follow_up")
    if not _reentry and _busy.get(tgt):
        return _reject_result(tgt or "",
                              f"执行体 {tgt} 正在处理上一条任务,请稍后再试",
                              code="BUSY", source="follow_up")
    # 跨进程守卫(2026-12-20 实机): 进程内 _busy 看不见另一个进程(relay 守护 /
    # 控制台桥)里正在跑的同一执行体任务 —— 那种情况下续发会插进对方正在用的窗口。
    # 任务状态是两进程共享的事实: 只要该执行体还有别的进行中任务就先不发。
    if not _reentry and task_state is not None:
        try:
            if task_state.has_other_active_task(tgt, exclude_task_id=task_id):
                return _reject_result(
                    tgt or "", f"执行体 {tgt} 正在处理其他任务,请稍后再试",
                    code="BUSY", source="follow_up")
        except Exception:
            pass
    # 守卫(v1.1.0 实测教训):只允许跟进该执行体**最新一单**——
    # WB 是连续会话,跟进文本会进它当前聊天;若它在做别的任务,
    # 指令就会插错会话(2026-11-27 误发"改三行"进 UI 任务会话的教训)。
    latest = None
    try:
        import agent_observability as obs_l
        for r in obs_l._read_all():
            if r.get("agent") == tgt:
                if not latest or r.get("ts", 0) >= latest.get("ts", 0):
                    latest = r
    except Exception:
        pass
    if latest and latest.get("task_id") != task_id:
        cur = latest.get("task_id")
        # v2.6 任务隔离(2026-12-01, 用户定则): 目标不符时**判会话归属**——
        # 最新任务已完结 → 本跟进自动降级为新任务(开新会话投递, 不死掉);
        # 最新任务在跑 → 不打断, 提示排队(原语义)。
        cur_status = None
        try:
            import task_state as _ts
            cur_status = (_ts.get_task(cur) or {}).get("status")
        except Exception:
            pass
        if cur_status not in ("queued", "dispatching", "running"):
            _guard_task = (task_state.get_task(task_id) or {}) if task_state else {}
            _guard_orig = (_guard_task.get("active_agent")
                           or _guard_task.get("agent")
                           or (sess or {}).get("agent") or "")
            _sess_title = ((sess or {}).get("title") or "")
            _sess_id = ""
            if (sess or {}).get("agent") and (sess or {}).get("agent") != tgt:
                _sess_title = ""
            if not _sess_title and _guard_orig == tgt:
                _sess_title = _guard_task.get("session_title") or ""
            if _guard_orig == tgt:
                # 稳定会话 id 只随本执行体自己的任务走(同 session_title 的归属约束)
                _sess_id = _guard_task.get("session_id") or ""
            # CDP(WorkBuddy)能按标题+内容校验激活历史会话: 有标题就继续走
            # resume_title 定向原会话, 不降级; 其他单窗口客户端无法切回旧任务,
            # 降级开新任务时必须把原任务上下文一起带过去, 避免串窗/丢上下文。
            _can_resume = bool(_sess_title or _sess_id) \
                and reg.get("driver") == "cdp"
            if not _can_resume:
                _dbg("follow_up %s -> target %s finished(%s), "
                     "downgrade to new session task" % (task_id, cur, cur_status))
                _new_id = "fu-%s-%s" % (task_id[:18],
                                        time.strftime("%m%d-%H%M%S"))
                _degrade_text = _follow_up_degrade_text(task_id, text)
                # 若开启了隐私脱敏，先把旧 task_id 占位符在内存还原，再由 deliver(_new_id, ...) 按 _new_id 重映射
                try:
                    import privacy_firewall as _pf_dg
                    if _pf_dg.is_active():
                        _degrade_text, _ = _pf_dg.reidentify(_degrade_text, task_id)
                except Exception:
                    pass
                # 2026-12-21: 降级出的新任务是原任务的延续 —— 原任务记录的是目录里
                # 真实存在的模型(显式点名的 Hy4 flash / 之前自动选中的 GLM-5.4 等)
                # 就沿用它, 不按退化后变长的文本重新自动选档(实测: 点名免费档的
                # CodeBuddy 任务, 降级子任务被重新选成付费 GLM-5.4, 积分耗尽时失败)。
                _m0 = str((_guard_task or {}).get("model") or "").strip()
                if _m0:
                    try:
                        if model_catalog is None \
                                or model_catalog.model_info(tgt, _m0) is None:
                            _m0 = ""
                    except Exception:
                        _m0 = ""
                r = deliver(_new_id, _degrade_text, agent=tgt,
                            model_override=_m0 or None,
                            source=_guard_task.get("source") or "console",
                            auto_continue=False,
                            model_explicit=False)
                r["speak"] = ("原任务 %s 当前窗口已切走(%s), "
                              "已带原任务上下文转新任务继续。 "
                              % (cur, cur_status)) + (r.get("speak") or "")
                r["degraded"] = True
                r["new_task_id"] = _new_id
                # 组织层 v1: 降级出的新任务沿用原任务的单元链接(标记 degraded)
                _u0 = _guard_task.get("unit")
                if isinstance(_u0, dict) and task_state is not None:
                    try:
                        task_state.set_meta(_new_id, "unit", dict(_u0, degraded=True))
                    except Exception:
                        pass
                return r
        else:
            return {"ok": False,
                    "speak": f"执行体 {tgt} 正在执行 {cur}(非 {task_id}),"
                             f"本跟进已拒发以防插错会话; 请等 {cur} 完成后再试,"
                             f"或直接跟进 {cur}"}

    # 2026-12-18 实机: WorkBuddy 选择卡浮层等待态 —— 用户跟进文本若选了某个
    # 选项，必须真的点击卡片选项（卡片视图无法按普通输入框续发）。
    try:
        _fk_card = _pending_fork(task_id) or {}
    except Exception:
        _fk_card = {}
    if (_fk_card.get("state") == "asking_choice"
            and reg.get("driver") == "cdp"
            and _fk_card.get("options")):
        _pick = _pick_choice_option(_fk_card.get("options") or [], text)
        if _pick:
            import agent_observability as _obs_c
            _cdp_c = wb_family.driver_for(tgt)
            _orig_c = ""
            try:
                _tc0 = task_state.get_task(task_id) or {}
                _orig_c = (_tc0.get("text") or _tc0.get("first_prompt") or "")
            except Exception:
                pass
            _busy_claimed_c = False
            if not _busy.get(tgt):
                _busy_claimed_c = _try_claim_busy(tgt, task_id)
            _t_c = time.monotonic()
            try:
                _res_c = _with_desk(
                    tgt, task_id,
                    lambda: _cdp_c.answer_fork_choice(
                        _fk_card, _pick,
                        timeout=max(120.0, _to),
                        task_text=_orig_c))
            finally:
                if _busy_claimed_c:
                    _release_busy(tgt, task_id)
            if not _res_c.get("ok"):
                return {"ok": False,
                        "speak": _res_c.get("speak") or "选择卡选项应答失败"}
            _reply_c = _res_c.get("speak") or ""
            try:
                import agent_adapter as _aa_c
                _cleaned_c = _aa_c.clean_reply(_reply_c, _orig_c)
                if _cleaned_c:
                    _reply_c = _cleaned_c
            except Exception:
                pass
            _secs_c = time.monotonic() - _t_c
            try:
                _obs_c.append_turn(task_id, text, _reply_c, _secs_c,
                                   agent=tgt)
            except Exception:
                pass
            try:
                task_state.set_meta(task_id, "needs_action", None)
                task_state.set_meta(task_id, "fork_pending", None)
                task_state.append_turn(task_id, _reply_c, _secs_c,
                                       prompt=text)
            except Exception:
                pass
            try:
                _note_user_decision(task_id, tgt, text, _fk_card)
            except Exception:
                pass
            if settle:
                try:
                    _stc = _settle_fork(task_id, _reply_c, _orig_c, tgt)
                    _final_c = _stc.get("speak") or _reply_c
                    _status_c = _stc.get("status") or "done"
                    if _status_c == "failed":
                        task_state.set_status(task_id, task_state.FAILED,
                                              _final_c)
                        if _stc.get("error"):
                            task_state.set_meta(task_id, "error",
                                                _stc["error"])
                    elif _status_c == "awaiting_input":
                        task_state.set_status(task_id,
                                              task_state.AWAITING_INPUT,
                                              _final_c)
                    else:
                        task_state.set_status(task_id, task_state.DONE,
                                              _final_c)
                        try:
                            task_state.set_meta(task_id, "error", None)
                        except Exception:
                            pass
                    _reply_c = _final_c
                except Exception:
                    try:
                        task_state.set_status(task_id, task_state.DONE,
                                              _reply_c)
                    except Exception:
                        pass
            else:
                try:
                    task_state.set_status(task_id, task_state.DONE, _reply_c)
                except Exception:
                    pass
            try:
                _fin_c = (task_state.get_task(task_id) or {}).get("status")
                if _fin_c in ("done", "awaiting_input"):
                    try:
                        import agent_errors
                        agent_errors.record_health(tgt, True,
                                                   source="follow_up")
                    except Exception:
                        pass
                if _fin_c in ("done", "failed", "awaiting_input"):
                    _notify_task_status(task_id, _fin_c, _reply_c)
            except Exception:
                pass
            return {"ok": True, "speak": _reply_c, "card_choice": _pick}

    fu_text = "继续之前的任务:%s" % text if "继续" not in (text or "")[:6] else text    # FR-C07 context_pack(FR-C08 L1 回合记忆的注入形态):
    #   跨执行体接力(agent 显式且≠原执行体)→ full 全量摘要注入
    #   同执行体续发 → 不注入(GUI 会话自带上下文)
    # 2026-12-14 修正: 原执行体以任务的 active_agent 为准 —— sessions 记录可能
    # 混入换执行体前的旧记录, 会把同执行体跟进误判成接力(实测 CodeBuddy 被灌
    # 了 qwenwork 的摘要, 还带着对方的会话标题去定向, 三次发送全失败)。
    _task_now = {}
    try:
        _task_now = task_state.get_task(task_id) or {}
    except Exception:
        _task_now = {}
    orig_agent = (_task_now.get("active_agent") or _task_now.get("agent")
                  or sess.get("agent") or "")
    if agent and orig_agent and agent != orig_agent:
        try:
            import context_pack
            pack = context_pack.build(tgt, strategy="full")
            fu_text = context_pack.inject(pack, fu_text)
            _dbg("context_pack injected (%d chars) for relay %s→%s"
                 % (len(pack), orig_agent, tgt))
        except Exception as e:
            _dbg("context_pack skipped: %s" % str(e)[:90])
    # Run-to-Done(v1.1.0):WB 完成多步开发要 5-20 分钟,跟进轮询窗口给足
    fu_timeout = max(900.0, _to)
    # FR-C11: 原始任务文本传给驱动层——分叉自动应答(路径澄清)从中取答案
    orig_text = ""
    try:
        _t_orig = task_state.get_task(task_id) or {}
        orig_text = (_t_orig.get("text") or _t_orig.get("first_prompt") or "")
    except Exception:
        pass
    # 路径显式化(2026-11-28 实测): 跟进用相对引用("core_test.txt")时 WB 会
    # 犹豫反问"建议换会话"而不执行。原任务里有绝对路径而跟进没提 → 自动附上。
    try:
        import re as _re
        if orig_text and not _re.search(r"[A-Za-z]:[\\/]", text or ""):
            paths = _re.findall(r"[A-Za-z]:[\\/][^\s,，;；\"']{4,}", orig_text)
            if paths:
                fu_text += "\n涉及路径:%s" % " ".join(dict.fromkeys(paths))
                _dbg("follow_up paths appended (%d)" % len(paths))
    except Exception:
        pass
    # FR-C05 会话柄: 跟进前按标题定向激活原会话+内容验证(实测盲发会
    # 落进 HOME 编辑器新开会话/落进遗留分叉会话,T05 两次教训)
    # 2026-12-14: 只认"这个执行体自己的"标题 —— 换过执行体后任务上留的旧
    # 标题属于上一个执行体, 拿去给新执行体定向会打开不存在的会话。
    resume_title = ""
    resume_id = ""
    try:
        _sess_agent = (sess or {}).get("agent") or ""
        _t_res = (task_state.get_task(task_id) or {}) \
            if task_state is not None else {}
        if _sess_agent and _sess_agent == tgt:
            resume_title = (sess or {}).get("title") or ""
            if resume_title and (_t_res.get("session_title") or "") == resume_title:
                resume_id = _t_res.get("session_id") or ""
        if not resume_title and orig_agent == tgt:
            resume_title = _t_res.get("session_title", "") if orig_text else ""
            resume_id = _t_res.get("session_id") or ""
    except Exception:
        pass
    # 会话内容校验标记：优先用上一轮回复里的一行（一定在最近可见尾部），
    # 不再只用最初提问前 16 字 —— _chat_tail_async 只截最近 1500 字，
    # 长会话/切回旧任务时最早提问已不在尾部，会误判「不含原任务内容」。
    resume_marker = (orig_text or "").strip()[:16]
    try:
        import agent_observability as _obs_mk
        _turns_mk = _obs_mk.task_turns(task_id) or []
        if _turns_mk:
            _last_rel = str(_turns_mk[-1].get("reply") or "")
            _plain = _last_rel.replace("**", "").replace("`", "")
            _line = next((x.strip() for x in _plain.splitlines()
                          if len(x.strip()) >= 3), "")
            if _line:
                resume_marker = _line[:16]
    except Exception:
        pass
    if not resume_marker:
        try:
            resume_marker = str((task_state.get_task(task_id) or {}).get("reply")
                                or "").strip()[:16]
        except Exception:
            pass
    # 输入长度闸(2026-12-13): 跟进文本同样受输入框上限约束(续发的文本里有前缀、
    # 有接力摘要、有路径补充, 都占输入框)。装不下就明确拒绝, 不截断后发送。
    try:
        _fit = model_catalog.fits(tgt, None, fu_text)
        if _fit["level"] == "block":
            return _reject_result(
                tgt or "", "跟进没有发出:" + _size_deny_speak(tgt, None, _fit, fu_text),
                code="INPUT_TOO_LONG", source="follow_up")
    except Exception:
        pass
    # 决策账本: 这条跟进若是在回答"待选择/待确认", 先把待办读出来; 发送
    # 成功后再记账(失败的答复不算一次用户决策)。
    _pending = _pending_fork(task_id) if settle else {}
    t0 = time.monotonic()
    _prev_status = (task_state.get_task(task_id) or {}).get("status") if task_state is not None else None
    _desk_held = False
    _busy_claimed = False
    if not _reentry:
        if not _try_claim_busy(tgt, task_id):
            return _reject_result(
                tgt or "", f"执行体 {tgt} 正在处理上一条任务,请稍后再试",
                code="BUSY", source="follow_up")
        _busy_claimed = True
    try:
        if _needs_desk_lock(tgt):
            try:
                import desk_lock as _dl
                if not _dl.acquire(tgt, on_wait=lambda: _desk_wait_note(task_id, tgt)):
                    return _reject_result(
                        tgt or "", "等待桌面锁超时：另一个执行体仍占用桌面，请稍后重试",
                        code="DESK_LOCK_TIMEOUT", source="follow_up")
                _desk_held = True
            except Exception:
                pass
        # 2026-12-19 修正: 等待桌面锁后重检任务状态（放在主 try/finally 内，确保锁必释放）
        _t_post = (task_state.get_task(task_id) or {}) if task_state is not None else {}
        if _t_post.get("lifecycle") == task_state.LIFECYCLE_CLOSED:
            return _reject_result(tgt or "", "任务 %s 已归档，无法继续" % task_id,
                                  code="TASK_CLOSED", source="follow_up")
        if _t_post.get("status") == "paused":
            return _reject_result(tgt or "",
                                  "任务 %s 已暂停，请先恢复后再继续" % task_id,
                                  code="TASK_PAUSED", source="follow_up")
        if _prev_status in (task_state.QUEUED, task_state.DISPATCHING, task_state.RUNNING) \
                and _t_post.get("status") == "cancelled":
            return _reject_result(tgt or "",
                                  "任务 %s 在等待期间已被停止" % task_id,
                                  code="CANCELLED", source="follow_up")
        try:
            # 续发期间状态应为执行中(此前只改 phase, 任务卡在等待回复时仍显示已完成)
            _prev_status = _t_post.get("status")
            task_state.set_status(task_id, task_state.RUNNING)
        except Exception:
            pass
        # 并发归档兜底: set_status 对已归档任务拒绝置活跃态，重新确认生命周期
        if (task_state.get_task(task_id) or {}).get("lifecycle") \
                == task_state.LIFECYCLE_CLOSED:
            return _reject_result(tgt or "", "任务 %s 已归档，无法继续" % task_id,
                                  code="TASK_CLOSED", source="follow_up")
        _mark_waiting(task_id, tgt, "跟进")
        if reg.get("driver") == "cdp":
            _wbd = wb_family.driver_for(tgt)
            reply = _wbd.deliver_and_collect(
                fu_text,
                timeout=fu_timeout,
                follow_up=True,
                task_text=orig_text,
                resume_title=resume_title,
                resume_marker=resume_marker,
                resume_id=resume_id)
            # 2026-12-20: 首轮没能记下会话句柄时(当时新会话卡还没进侧栏), 续发
            # 成功即说明就在这个会话里 —— 这时补记句柄, 供之后切回原任务。
            try:
                _cdp_h = _wbd
                if not _cdp_h.last_session_title() \
                        and not _cdp_h.last_session_id():
                    _cdp_h.capture_session_title(timeout=1.0)
                if _cdp_h.last_session_title():
                    task_state.set_meta(task_id, "session_title",
                                        _cdp_h.last_session_title())
                if _cdp_h.last_session_id():
                    task_state.set_meta(task_id, "session_id",
                                        _cdp_h.last_session_id())
            except Exception:
                pass
        elif reg.get("plugin"):
            import agent_plugin
            mod = agent_plugin.driver_module_name(reg)
            if mod:
                import importlib
                drv = importlib.import_module(mod)
            else:
                from cdp_generic_driver import get_driver
                drv = get_driver(reg)
            _ft_meta = (task_state.get_task(task_id) or {}) if task_state is not None else {}
            _fsid = str(_ft_meta.get("session_id") or "")
            _fmodel = str(_ft_meta.get("model") or "").strip() or None
            if _fmodel in ("auto", "自动", "对话模式", "接力"):
                _fmodel = None
            _feffort = str(_ft_meta.get("effort") or "").strip() or None
            if mod in ("dsh_driver", "opencode_driver"):
                # CLI 插件：显式传任务保存的 session_id/model/effort/cwd，避免
                # 对比轮/其他任务/桥重启改写全局最后会话后串接错会话或丢档位。
                _wt_cwd = str(_ft_meta.get("worktree_path") or "").strip() or None
                _recover_reason = ""
                if not _fsid:
                    # 没有保存会话 ID 时不能回退到进程全局最后会话（可能属于
                    # 对比轮/其他任务）；按任务上下文新建会话续接。
                    _recover_reason = "任务未保存会话 ID"
                else:
                    try:
                        if _wt_cwd:
                            reply = drv.send_and_collect_follow_up(
                                fu_text, timeout=_to, model=_fmodel,
                                effort=_feffort, session_id=_fsid,
                                allow_global_fallback=False, cwd=_wt_cwd)
                        else:
                            reply = drv.send_and_collect_follow_up(
                                fu_text, timeout=_to, model=_fmodel,
                                effort=_feffort, session_id=_fsid,
                                allow_global_fallback=False)
                    except Exception as _fu_err:
                        _emsg = str(_fu_err)
                        _low = _emsg.lower()
                        _sess_gone = bool(_fsid) and (
                            "session" in _low or "会话" in _emsg) and any(
                            k in _low or k in _emsg for k in (
                                "not found", "unknown", "no such", "expired",
                                "invalid", "不存在", "找不到", "失效", "过期"))
                        if not _sess_gone:
                            raise
                        _recover_reason = _emsg[:160]
                if _recover_reason:
                    # 客户端/桥重启后原会话可能已失效：按任务上下文新建会话续接，
                    # 不丢任务（事件与 meta 留痕，浏览器刷新/后续诊断可见）。
                    _seed_parts = []
                    if orig_text:
                        _seed_parts.append("原任务：%s" % orig_text[:1000])
                    _last_reply = str(_ft_meta.get("last_reply") or "").strip()
                    if _last_reply:
                        _seed_parts.append("上一轮回复（摘要）：%s" % _last_reply[:1200])
                    _recover_text = (
                        ("以下是本任务此前的上下文（原会话已失效，现新建会话继续）：\n"
                         + "\n\n".join(_seed_parts) + "\n\n用户的新指令：" + fu_text)
                        if _seed_parts else fu_text)
                    if _wt_cwd:
                        reply = drv.send_and_collect(
                            _recover_text, timeout=_to, model=_fmodel,
                            effort=_feffort, cwd=_wt_cwd)
                    else:
                        reply = drv.send_and_collect(
                            _recover_text, timeout=_to, model=_fmodel,
                            effort=_feffort)
                    try:
                        task_state.set_meta(task_id, "session_recovered", {
                            "ts": time.time(), "old_session_id": _fsid,
                            "reason": _recover_reason[:160]})
                        task_state.add_event(
                            task_id, "session",
                            "会话信息缺失或已失效，已按任务上下文新建会话续接",
                            _recover_reason[:160])
                    except Exception:
                        pass
                try:
                    _new_sid = drv.last_session_id()
                    if _new_sid:
                        task_state.set_meta(task_id, "session_id", str(_new_sid))
                except Exception:
                    pass
            elif hasattr(drv, "send_and_collect_follow_up"):
                reply = drv.send_and_collect_follow_up(
                    fu_text, timeout=_to)
            else:
                reply = drv.send_and_collect(fu_text,
                                             timeout=_to)
        elif reg.get("driver") == "qwenwork":
            # GUI 客户端: 续接 = 不新建任务, 在当前任务底部的输入框里续发
            # 2026-12-23: 自动沿用首轮记录的模型, 避免续发落回默认标准(flash 429)
            from agent_adapter import get_adapter
            _fu_model = str(_task_now.get("model") or "").strip() or None
            reply = get_adapter("qwenwork").send(
                fu_text, timeout=max(_to, 300.0), follow_up=True,
                model=_fu_model)
        else:
            mod_name = {"trae": "trae_driver",
                        "doubao": "doubao_driver",
                        "doubaowork": "doubaowork_driver",
                        "cb": "codebuddy_driver"}.get(reg.get("driver"))
            if not mod_name:
                return _reject_result(tgt or "",
                                      f"执行体 {tgt} 暂不支持跟进",
                                      code="FOLLOW_UP_UNSUPPORTED",
                                      source="follow_up")
            import importlib as _il
            mod = _il.import_module(mod_name)
            if hasattr(mod, "send_and_collect_follow_up"):
                _fu_mode = None
                if mod_name in ("doubao_driver", "doubaowork_driver") \
                        and task_state is not None:
                    try:
                        _fu_mode = (task_state.get_task(task_id) or {}).get("mode")
                    except Exception:
                        _fu_mode = None
                try:
                    reply = mod.send_and_collect_follow_up(
                        fu_text, timeout=_to,
                        mode=_fu_mode)
                except TypeError:
                    reply = mod.send_and_collect_follow_up(
                        fu_text, timeout=_to)
            else:  # 这些执行体天然同会话,直接续发
                reply = mod.send_and_collect(fu_text,
                                             timeout=_to)
        _dbg("follow_up %s -> ok (%d chars)" % (task_id, len(reply or "")))
        final_reply = reply
        try:
            import agent_observability as obs
            obs.append_turn(task_id, fu_text, reply,
                            time.monotonic() - t0, agent=tgt)
        except Exception:
            pass
        if _pending:
            _note_user_decision(task_id, tgt, text, _pending)
        try:
            if task_state is not None:
                task_state.append_turn(task_id, reply,
                                       time.monotonic() - t0, prompt=fu_text)
                task_state.set_meta(task_id, "needs_action", None)
                task_state.set_meta(task_id, "fork_pending", None)
                task_state.set_meta(task_id, "turn_result", None)
        except Exception:
            pass
        if settle:
            # 用户答复后执行体又追问: 规则答得了的继续自动答, 答不了再转人工
            try:
                st = _settle_fork(task_id, reply, orig_text, tgt)
                final_reply = st.get("speak") or reply
                cur_fu = (task_state.get_task(task_id) or {}).get("status") if task_state is not None else ""
                if cur_fu not in ("cancelled", "paused"):
                    if st.get("status") == "failed" and task_state is not None:
                        task_state.set_status(task_id, task_state.FAILED, final_reply)
                        if st.get("error"):
                            task_state.set_meta(task_id, "error", st["error"])
                    elif st.get("status") == "done" and task_state is not None:
                        # 用户答复后执行体把事情做完了: 收尾成 done, 清掉过期的错误
                        # 标记 —— 否则这单会带着"缺少信息"永远挂在「需处理」里
                        # (2026-12-14 实测: 答复后仍显示需处理)。
                        task_state.set_meta(task_id, "error", None)
                        task_state.set_meta(task_id, "needs_user_notified", None)
                        task_state.set_status(task_id, task_state.DONE, final_reply)
            except Exception:
                final_reply = reply
        elif task_state is not None:
            # settle=False 时若本轮没有抛异常且未在执行中被取消/暂停，落 done
            try:
                cur_fu = (task_state.get_task(task_id) or {}).get("status")
                if cur_fu not in ("cancelled", "paused"):
                    task_state.set_meta(task_id, "error", None)
                    task_state.set_meta(task_id, "needs_user_notified", None)
                    task_state.set_status(task_id, task_state.DONE, final_reply)
            except Exception:
                pass
        try:
            _fin = (task_state.get_task(task_id) or {}).get("status")
            if _fin in ("done", "awaiting_input"):
                try:
                    import agent_errors
                    agent_errors.record_health(tgt, True, source="follow_up")
                except Exception:
                    pass
            if _fin in ("done", "failed", "awaiting_input"):
                _notify_task_status(task_id, _fin, final_reply)
        except Exception:
            pass
        return {"ok": True, "speak": final_reply}
    except Exception as e:
        # 发送失败: 把"执行中"还原成发送前的状态, 否则 worker 的瞬态重试
        # 会被卡住(它只扫 done/failed/awaiting, RUNNING 不在扫描范围)。
        err_msg = f"跟进失败:{e}"
        _fu_waiting = bool(getattr(e, "waiting_user", False))
        _fu_partial = str(getattr(e, "partial_text", "") or "")
        _fu_unc = bool(getattr(e, "uncertain", False)
                       or (_fu_partial and not _fu_waiting))
        _fu_ecode = str(getattr(e, "error_code", "") or "")
        try:
            cur = (task_state.get_task(task_id) or {}).get("status")
            if cur not in ("cancelled", "paused"):
                if _fu_waiting:
                    task_state.set_status(task_id, task_state.AWAITING_INPUT,
                                          str(e)[:500])
                    task_state.set_meta(task_id, "turn_result", {
                        "status": "waiting_user", "error_code": "ASK_USER",
                        "reason": str(e)[:200],
                        "actions": [{"action": "answer", "label": "去回答"}]})
                    task_state.set_meta(task_id, "error", None)
                    task_state.set_meta(task_id, "needs_action", {
                        "kind": "answer", "reason": str(e)[:200]})
                    task_state.add_event(task_id, "turn_state",
                                         "执行体在等你回答", str(e)[:160])
                elif _fu_unc:
                    task_state.set_status(task_id, task_state.FAILED,
                                          _fu_partial or err_msg)
                    task_state.set_meta(task_id, "turn_result", {
                        "status": "uncertain", "keep_partial": _fu_partial,
                        "error_code": _fu_ecode or "TIMEOUT",
                        "reason": "执行超时，可能已部分完成，请确认处理方式",
                        "actions": [
                            {"action": "accept", "label": "按完成处理"},
                            {"action": "recollect", "label": "重新采集"},
                            {"action": "retry", "label": "重试"}]})
                    task_state.set_meta(task_id, "needs_action", {
                        "kind": "uncertain",
                        "reason": "执行超时，已保留部分正文，请确认是否已完成"})
                    task_state.set_meta(task_id, "error", {
                        "code": "UNCERTAIN", "category": "timeout",
                        "label": "待确认（可能已完成）",
                        "hint": "执行在时限内未完成，已保留部分正文；请按完成处理、重新采集或重试",
                        "retryable": True, "rule": "turn_judge"})
                    task_state.add_event(task_id, "turn_state",
                                         "待确认（可能已完成）",
                                         "已保留 %d 字部分正文" % len(_fu_partial))
                elif _prev_status and cur == task_state.RUNNING:
                    task_state.set_status(task_id, _prev_status,
                                          event_label="跟进重试等待")
        except Exception:
            pass
        if _fu_waiting:
            return {"ok": False, "speak": err_msg, "code": "ASK_USER",
                    "waiting_user": True}
        err_code = _fu_ecode
        try:
            import agent_errors
            _err_cls = agent_errors.classify(err_msg)
            err_code = err_code or str(_err_cls.get("code") or "")
            if err_code != "USER_INTERRUPTED":
                agent_errors.record_health(
                    tgt, False, err_msg, source="follow_up",
                    stage=_failure_stage(err_code),
                    seconds=time.monotonic() - t0)
            if err_code == "QUOTA_EXHAUSTED":
                # 2026-12-21: 续发也报额度耗尽 → 记进 quota_blocked, 之后的任务不再先撞付费档
                agent_errors.note_quota_exhausted(tgt, "", err_msg)
        except Exception:
            pass
        out = {"ok": False, "speak": err_msg, "code": err_code}
        if _fu_unc:
            out["uncertain"] = True
            out["partial_text"] = _fu_partial
        return out
    finally:
        if _desk_held:
            try:
                import desk_lock as _dl2
                _dl2.release()
            except Exception:
                pass
        if _busy_claimed:
            _release_busy(tgt, task_id)


def _pause_for_budget(task_id: str, reason: str) -> None:
    """预算超限: 暂停任务 + 托盘通知(尽力而为)。"""
    try:
        if task_state is not None:
            task_state.pause_for_budget(task_id, reason)
    except Exception:
        pass
    try:
        import tray_notify
        tray_notify.push("needs_action", "BotCabin · 任务已暂停",
                         "预算已达上限：" + reason, task_id=task_id,
                         status="paused")
    except Exception:
        pass


def _follow_up_seeded(task_id: str, text: str, agent: str | None,
                      seed: str) -> dict:
    """分叉任务的首轮继续: 用 seed_context 开全新会话, 不接旧窗口。"""
    from cdp_driver import _dbg
    t_now = (task_state.get_task(task_id) or {}) if task_state is not None else {}
    if t_now.get("lifecycle") == task_state.LIFECYCLE_CLOSED:
        return {"ok": False, "code": "TASK_CLOSED",
                "speak": "任务 %s 已归档，无法继续" % task_id}
    if t_now.get("status") == "paused":
        return {"ok": False, "code": "TASK_PAUSED",
                "speak": "任务 %s 已暂停，请先恢复后再继续" % task_id}
    tgt = agent or t_now.get("active_agent") or t_now.get("agent") or ""
    reg = _registry().get(tgt) or {}
    if not reg.get("enabled"):
        return {"ok": False, "speak": "执行体 %s 未启用,无法继续" % tgt}
    # 2026-12-19 修正: 安全闸与长度闸必须在抢占 _busy 之前检查，否则早退会永久泄漏忙锁！
    try:
        import task_executor as _te
        _v, _n = _te.entry_gate(text, t_now.get("source") or "console")
        if _v == "deny":
            return {"ok": False, "speak": "任务被安全闸拒绝:" + _n}
    except Exception:
        pass
    prompt = seed + "\n\n用户的新指令：" + text
    try:
        _fit = model_catalog.fits(tgt, None, prompt)
        if _fit.get("level") == "block":
            return {"ok": False, "code": "INPUT_TOO_LONG",
                    "speak": "继续没有发出:" + _size_deny_speak(tgt, None, _fit, prompt)}
    except Exception:
        pass
    if not _try_claim_busy(tgt, task_id):
        return {"ok": False, "speak": "执行体 %s 正在处理上一条任务,请稍后再试" % tgt}
    _desk_held = False
    prev_status = t_now.get("status")
    t0 = time.monotonic()
    try:
        import desk_lock as _dl
        if not _dl.acquire(tgt, on_wait=lambda: _desk_wait_note(task_id, tgt)):
            _release_busy(tgt, task_id)
            return {"ok": False, "code": "DESK_LOCK_TIMEOUT",
                    "speak": "等待桌面锁超时：另一个执行体仍占用桌面，请稍后重试"}
        _desk_held = True
    except Exception:
        pass
    try:
        t_fresh = (task_state.get_task(task_id) or {}) if task_state is not None else {}
        if t_fresh.get("lifecycle") == task_state.LIFECYCLE_CLOSED:
            return {"ok": False, "code": "TASK_CLOSED",
                    "speak": "任务 %s 已归档，无法继续" % task_id}
        if t_fresh.get("status") == "paused":
            return {"ok": False, "code": "TASK_PAUSED",
                    "speak": "任务 %s 已暂停，请先恢复后再继续" % task_id}
        prev_status = t_fresh.get("status")
        try:
            import agent_fork as _af_sd
            _af_sd.set_task_context(task_id, tgt)
        except Exception:
            pass
        try:
            task_state.set_status(task_id, task_state.RUNNING)
        except Exception:
            pass
        _mark_waiting(task_id, tgt, "继续(分叉)")
        _mark_version_untested(task_id, tgt)
        from agent_adapter import get_adapter
        ad = get_adapter(tgt)
        # 超时分级(KI-20261220-04): 分叉续发沿用同一套档位
        _to, _to_info = task_timeout(reg, prompt, tgt)
        _record_timeout_tier(task_id, _to_info, "timeout_tier_follow_up")
        _s_model = str(t_fresh.get("model") or "").strip() or None
        if _s_model in ("auto", "自动", "对话模式", "接力"):
            _s_model = None
        _s_effort = str(t_fresh.get("effort") or "").strip() or None
        reply = ad.send(prompt, timeout=max(900.0, _to),
                        model=_s_model, effort=_s_effort)
        _remember_cli_session(task_id, ad)
        seconds = time.monotonic() - t0
        _record_session(task_id, tgt, prompt, {"ok": True, "speak": reply}, t0, {},
                        turn=int(t_fresh.get("turns") or 0) + 1)
        try:
            task_state.append_turn(task_id, reply, seconds, prompt=text)
            task_state.set_meta(task_id, "seed_context", None)
            task_state.set_meta(task_id, "needs_action", None)
            task_state.set_meta(task_id, "fork_pending", None)
            cur_seed = (task_state.get_task(task_id) or {}).get("status")
            if cur_seed not in ("cancelled", "paused"):
                task_state.set_status(task_id, task_state.DONE, reply)
            task_state.update_task(task_id, last_reply=(reply or "")[:2000])
        except Exception:
            pass
        try:
            import agent_errors
            agent_errors.record_health(tgt, True, source="follow_up")
        except Exception:
            pass
        _dbg("seeded follow_up %s done in %.1fs" % (task_id, seconds))
        try:
            _notify_task_status(task_id, task_state.DONE, reply)
        except Exception:
            pass
        return {"ok": True, "speak": reply}
    except Exception as e:
        err_msg = "继续失败:%s" % str(e)[:300]
        try:
            cur = (task_state.get_task(task_id) or {}).get("status")
            if prev_status and cur == task_state.RUNNING:
                task_state.set_status(task_id, prev_status,
                                      event_label="继续重试等待")
        except Exception:
            pass
        try:
            import agent_errors
            agent_errors.record_health(tgt, False, err_msg,
                                       source="follow_up", stage="collect")
        except Exception:
            pass
        return {"ok": False, "speak": err_msg}
    finally:
        if _desk_held:
            try:
                import desk_lock as _dl2
                _dl2.release()
            except Exception:
                pass
        _release_busy(tgt, task_id)


def agent_busy(agent: str) -> bool:
    """该执行体当前是否有回合在跑(控制面接力前预检用)。"""
    return bool(_busy.get(agent))


def _notify_task_status(task_id: str, status: str, reply: str = "") -> None:
    """任务走到需要用户关注的终态时, 给桌面壳托盘写一条通知(尽力而为)。

    成功默认安静(beta.4 M5 / USER-SURFACE-CONTRACT): done 不再弹托盘气泡;
    仅 failed / awaiting_input 通知。气泡只承载「执行体 + 状态/错误标签」,
    绝不携带任务提示词、回复正文或本机路径。
    """
    if status not in ("failed", "awaiting_input"):
        return
    if task_state is None:
        return
    # 测试/校准/冒烟任务的 id 不弹托盘(避免测试跑一遍弹一堆)
    if re.match(r"^(case-|calib-|sm-|size-|tier-|probe-|verify-|test|a6|tm-|m3-)",
                str(task_id or ""), re.I):
        return
    try:
        t = task_state.get_task(task_id) or {}
        agent = t.get("active_agent") or t.get("agent") or ""
        label = {"failed": "失败",
                 "awaiting_input": "需要你处理"}.get(status, status)
        if status == "failed":
            err = (t.get("error_label")
                   or (t.get("route_decision") or {}).get("error_label")
                   or "")
            base = "执行失败" + ("：" + str(err)[:60] if err else "，请在任务中心查看原因")
        else:
            base = "任务需要你处理，请在任务中心查看"
        msg = "%s · %s" % (agent or "执行体", base)
        import tray_notify
        tray_notify.push(status, "BotCabin · 任务" + label, msg,
                         task_id=task_id, status=status)
    except Exception:
        pass


def _build_compare_prompt(t: dict, question: str, include_context: bool) -> str:
    """对比轮 prompt：include_context=False 只发显式问题；true 才带任务上下文。"""
    q = (question or "").strip()
    orig = (t.get("text") or t.get("first_prompt") or "").strip()
    if not include_context:
        # 不附带上下文时绝不偷偷回退到原任务文本（防确认框说“不附带”却外发原文）
        return "【对比轮】请独立回答下面的问题：\n%s" % q
    parts = []
    if t.get("seed_context"):
        parts.append(str(t.get("seed_context"))[:3000])
    if orig:
        parts.append("原任务：%s" % orig[:2000])
    last = (t.get("last_reply") or "").strip()
    if last:
        parts.append("上一轮回复（摘要）：%s" % last[:900])
    pending = t.get("fork_pending") or {}
    if isinstance(pending, dict) and pending.get("question"):
        parts.append("当前待回答的问题：%s" % str(pending.get("question"))[:300])
    parts.append("【对比轮】请针对下面的问题独立作答，不要假设另一个执行体的答案：\n%s"
                 % (q or orig or "请给出你的结论。"))
    return "\n\n".join(parts)


_REVIEW_VERDICT_RE = re.compile(r"REVIEW\s*[=:：]\s*(PASS|FAIL)", re.I)
_REVIEW_FINDINGS_RE = re.compile(r"FINDINGS\s*[=:：]\s*(.*)", re.I | re.S)


def _parse_review_reply(reply: str) -> tuple[str, str]:
    """解析独立复核回复：只认显式 REVIEW=PASS/FAIL，其余结论标 unclear。"""
    txt = str(reply or "").strip()
    m = _REVIEW_VERDICT_RE.search(txt)
    verdict = m.group(1).lower() if m else "unclear"
    fm = _REVIEW_FINDINGS_RE.search(txt)
    findings = ""
    if fm:
        findings = fm.group(1).strip()
    elif m:
        findings = txt[m.end():].strip()
    findings = re.sub(r"\n{3,}", "\n\n", findings).strip()[:1200]
    return verdict, findings


def _build_review_prompt(t: dict, primary: str, reply: str) -> str:
    orig = (t.get("text") or t.get("first_prompt") or "").strip()
    parts = [
        "【独立复核】你是只读复核者。不要修改文件，不要执行会改变本机状态的命令。",
        "原任务：\n%s" % (orig[:2500] or "（原任务文本为空）"),
        "执行者：%s" % (primary or "未知"),
        "待复核的当前回复：\n%s" % ((reply or "").strip()[:4000] or "（空）"),
        "请只判断这份回复是否满足原任务要求，指出明显错误、遗漏、自相矛盾或未完成项。",
        "只输出下面两行，不要输出解释、代码块或其它文字：\n"
        "REVIEW=PASS 或 REVIEW=FAIL\n"
        "FINDINGS=简明发现；没有则写「无」",
    ]
    return "\n\n".join(parts)


def review_task(task_id: str, reviewer_agent: str, model: str | None = None,
                tiers: dict | None = None) -> dict:
    """多 Agent 复核 v1：任务完成后，让另一个执行体只读复核当前结果。

    不修改任务 last_reply/status/turns；结果写入 task.review 元数据并追加
    review 事件。复核结论只认 REVIEW=PASS/FAIL，无法解析标 unclear，不冒充通过。
    """
    from cdp_driver import _dbg
    if task_state is None:
        return {"ok": False, "speak": "任务状态不可用"}
    t = task_state.get_task(task_id) or {}
    if not t:
        return {"ok": False, "speak": "任务不存在: %s" % task_id}
    if t.get("lifecycle") == task_state.LIFECYCLE_CLOSED:
        return _reject_result(reviewer_agent or "", "任务已归档，不能发起复核",
                              code="TASK_CLOSED", source="review",
                              task_id=task_id)
    st = t.get("status")
    if st in (task_state.RUNNING, task_state.DISPATCHING,
              task_state.QUEUED, "pending"):
        return _reject_result(reviewer_agent or "", "任务正在执行，等它结束后再复核",
                              code="TASK_RUNNING", source="review",
                              task_id=task_id)
    if st == "paused":
        return _reject_result(reviewer_agent or "", "任务已暂停，请先恢复再复核",
                              code="TASK_PAUSED", source="review",
                              task_id=task_id)
    if st != task_state.DONE:
        return _reject_result(reviewer_agent or "", "只有已完成的任务可以复核",
                              code="TASK_NOT_DONE", source="review",
                              task_id=task_id)
    primary = str(t.get("active_agent") or t.get("agent") or "").strip()
    reviewer = str(reviewer_agent or "").strip()
    if not primary:
        return {"ok": False, "speak": "任务缺少当前执行体"}
    if not reviewer or reviewer == primary:
        return _reject_result(reviewer or primary,
                              "复核需要另一个执行体，不能由原执行体自评",
                              code="SAME_AGENT", source="review",
                              task_id=task_id)
    reply = str(t.get("last_reply") or "").strip()
    if not reply:
        for row in reversed(t.get("turns_detail") or []):
            if isinstance(row, dict) and str(row.get("reply") or "").strip():
                reply = str(row.get("reply") or "").strip()
                break
    if not reply:
        return _reject_result(reviewer, "任务还没有可复核的回复",
                              code="NO_REPLY", source="review",
                              task_id=task_id)
    regs = _registry()
    reg = regs.get(reviewer) or {}
    if not reg.get("enabled"):
        return _reject_result(reviewer, "执行体 %s 未启用，无法复核" % reviewer,
                              code="DISABLED", source="review",
                              task_id=task_id)
    if _busy.get(reviewer):
        return _reject_result(reviewer,
                              "执行体 %s 正在处理上一条任务，请稍后再复核" % reviewer,
                              code="BUSY", source="review", task_id=task_id)
    try:
        if task_state.has_other_active_task(reviewer, exclude_task_id=task_id):
            return _reject_result(
                reviewer, "执行体 %s 正在处理其他任务，请稍后再复核" % reviewer,
                code="BUSY", source="review", task_id=task_id)
    except Exception:
        pass
    try:
        why_budget = task_state.budget_exceeded(task_id)
        if why_budget:
            _pause_for_budget(task_id, why_budget)
            return _reject_result(
                reviewer, "任务已达到预算上限，已暂停：" + why_budget,
                code="BUDGET_EXCEEDED", source="review", task_id=task_id)
    except Exception:
        pass
    orig = (t.get("text") or t.get("first_prompt") or "").strip()
    try:
        import task_executor as _te_rv
        _v_rv, _n_rv = _te_rv.entry_gate(orig, t.get("source") or "console")
    except Exception:
        _v_rv, _n_rv = "pass", ""
    if _v_rv == "deny":
        return _reject_result(primary, "复核被安全闸拒绝:" + _n_rv,
                              code="SAFETY_GATE", source="review",
                              task_id=task_id)
    prompt = _build_review_prompt(t, primary, reply)
    try:
        from agent_adapter import get_adapter
    except Exception as e:
        return {"ok": False, "speak": "无法加载执行体适配器:%s" % str(e)[:120]}
    try:
        fit = model_catalog.fits(reviewer, None, prompt)
        if fit.get("level") == "block":
            return _reject_result(
                reviewer, "复核没有发出:" + _size_deny_speak(reviewer, None, fit, prompt),
                code="INPUT_TOO_LONG", source="review", task_id=task_id)
    except Exception:
        pass
    rid = "rv-%s-%s" % (task_id[-8:], time.strftime("%m%d-%H%M%S"))
    _rv_model = _resolve_op_model(t, reviewer, model)
    _rv_tiers = _resolve_op_tiers(t, reviewer, _rv_model, tiers)
    rv_meta = {
        "id": rid, "status": "running", "primary": primary,
        "reviewer": reviewer, "model": _rv_model or "",
        "tiers": _rv_tiers or {},
        "started_ts": time.time(),
    }
    try:
        task_state.set_meta(task_id, "review", dict(rv_meta))
        task_state.add_event(task_id, "review", "开始独立复核",
                             "%s 只读复核 %s 的结果" % (reviewer, primary))
    except Exception:
        pass
    if not _try_claim_busy(reviewer, task_id):
        rv_meta.update({"status": "failed", "error": "执行体正在处理上一条任务",
                        "finished_ts": time.time()})
        try:
            task_state.set_meta(task_id, "review", dict(rv_meta))
        except Exception:
            pass
        return {"ok": False, "speak": "执行体正在处理上一条任务",
                "code": "BUSY", "review_id": rid}
    desk_held = False
    secs = 0.0
    try:
        try:
            import desk_lock as _dl_rv
            if not _dl_rv.acquire(reviewer, on_wait=lambda: _desk_wait_note(task_id, reviewer)):
                msg = "等待桌面锁超时：另一个执行体仍占用桌面，请稍后重试"
                rv_meta.update({"status": "failed", "error": msg,
                                "finished_ts": time.time()})
                try:
                    task_state.set_meta(task_id, "review", dict(rv_meta))
                    task_state.add_event(task_id, "review", "独立复核等待桌面锁超时", msg)
                except Exception:
                    pass
                return {"ok": False, "speak": msg,
                        "code": "DESK_LOCK_TIMEOUT", "review_id": rid}
            desk_held = True
        except Exception:
            pass
        _to, _to_info = task_timeout(reg, prompt, reviewer)
        try:
            _record_timeout_tier(task_id, _to_info, "timeout_tier_review")
        except Exception:
            pass
        ad = get_adapter(reviewer)
        t0 = time.monotonic()
        _rv_kw = {"timeout": _to}
        if _rv_model:
            _rv_kw["model"] = _rv_model
        if _rv_tiers:
            _rv_kw["tiers"] = _rv_tiers
        rv_reply = str(ad.send(prompt, **_rv_kw) or "").strip()
        secs = time.monotonic() - t0
        verdict, findings = _parse_review_reply(rv_reply)
        try:
            import agent_errors as _ae_rv
            _ae_rv.record_health(reviewer, True, source="review")
        except Exception:
            pass
        rv_meta.update({
            "status": "done", "verdict": verdict, "findings": findings,
            "reply": rv_reply[:2000], "seconds": round(secs, 1),
            "finished_ts": time.time(),
        })
        try:
            task_state.set_meta(task_id, "review", dict(rv_meta))
            label = {"pass": "通过", "fail": "未通过",
                     "unclear": "结论未识别"}.get(verdict, verdict)
            task_state.add_event(task_id, "review", "独立复核完成",
                                 "%s · %s" % (reviewer, label))
        except Exception:
            pass
        _dbg("review %s by %s verdict=%s in %.1fs" % (task_id, reviewer, verdict, secs))
        return {"ok": True, "review_id": rid, "status": "done",
                "verdict": verdict, "findings": findings[:300],
                "reviewer": reviewer, "primary": primary,
                "seconds": round(secs, 1),
                "speak": "独立复核完成：%s" % {"pass": "通过", "fail": "未通过",
                                            "unclear": "结论未识别"}.get(verdict, verdict)}
    except Exception as e:
        secs = round(time.monotonic() - t0, 1) if "t0" in locals() else 0
        msg = str(e)[:300]
        rv_meta.update({"status": "failed", "error": msg,
                        "seconds": secs, "finished_ts": time.time()})
        try:
            task_state.set_meta(task_id, "review", dict(rv_meta))
            task_state.add_event(task_id, "review", "独立复核失败", msg[:160])
        except Exception:
            pass
        try:
            import agent_errors as _ae_rv2
            _ae_rv2.record_health(reviewer, False, msg, source="review")
        except Exception:
            pass
        _dbg("review %s by %s failed: %s" % (task_id, reviewer, msg[:120]))
        return {"ok": False, "speak": "独立复核失败：%s" % msg[:160],
                "code": "REVIEW_FAILED", "review_id": rid}
    finally:
        if desk_held:
            try:
                import desk_lock as _dl_rv2
                _dl_rv2.release()
            except Exception:
                pass
        _release_busy(reviewer, task_id)


def compare_task(task_id: str, target_agent: str, question: str = "",
                 include_context: bool = True, model: str | None = None,
                 tiers: dict | None = None) -> dict:
    """B3-05 对比轮 v1（同步执行，由 m2_api 后台线程调用）。

    同一任务内，把同一问题串行发给当前执行体与 target_agent；两边都收到
    相同 prompt（可选带任务上下文摘要），各自记录为 kind=compare 的回合，
    不自动互评/循环；失败项记入 compare.results/事件，不阻塞另一个执行体。
    """
    from cdp_driver import _dbg
    if task_state is None:
        return {"ok": False, "speak": "任务状态不可用"}
    t = task_state.get_task(task_id) or {}
    if not t:
        return {"ok": False, "speak": "任务不存在: %s" % task_id}
    if t.get("lifecycle") == task_state.LIFECYCLE_CLOSED:
        return _reject_result(target_agent or "", "任务已归档，不能发起对比",
                              code="TASK_CLOSED", source="compare")
    if t.get("status") in (task_state.RUNNING, task_state.DISPATCHING,
                           task_state.QUEUED, "pending"):
        return _reject_result(target_agent or "", "任务正在执行，等它结束再对比",
                              code="TASK_RUNNING", source="compare")
    if t.get("status") == "paused":
        return _reject_result(target_agent or "", "任务已暂停，请先恢复再对比",
                              code="TASK_PAUSED", source="compare")
    primary = str(t.get("active_agent") or t.get("agent") or "").strip()
    target = str(target_agent or "").strip()
    if not primary:
        return {"ok": False, "speak": "任务缺少当前执行体"}
    if not target or target == primary:
        return {"ok": False, "code": "SAME_AGENT",
                "speak": "请选择另一个执行体进行对比"}
    regs = _registry()
    for a in (primary, target):
        reg = regs.get(a) or {}
        if not reg.get("enabled"):
            return _reject_result(a, "执行体 %s 未启用，无法对比" % a,
                                  code="DISABLED", source="compare")
    for a in (primary, target):
        if _busy.get(a):
            return _reject_result(a, "执行体 %s 正在处理上一条任务，请稍后再对比" % a,
                                  code="BUSY", source="compare")
        try:
            if task_state.has_other_active_task(a, exclude_task_id=task_id):
                return _reject_result(
                    a, "执行体 %s 正在处理其他任务，请稍后再对比" % a,
                    code="BUSY", source="compare")
        except Exception:
            pass
    q = (question or "").strip()
    if not include_context and not q:
        return {"ok": False, "code": "NEED_QUESTION",
                "speak": "不附带上下文时请先输入要对比的问题"}
    if include_context and not q:
        q = "请基于当前任务上下文给出你的结论。"
    prompt = _build_compare_prompt(t, q, include_context)
    # 入口安全闸：与 deliver/follow_up/handoff 一致，所有发送路径必经
    try:
        import task_executor as _te_cmp
        _src_cmp = t.get("source") or "console"
        _v_cmp, _n_cmp = _te_cmp.entry_gate(q, _src_cmp)
    except Exception:
        _v_cmp, _n_cmp = "pass", ""
    if _v_cmp == "deny":
        return _reject_result(primary, "对比被安全闸拒绝:" + _n_cmp,
                              code="SAFETY_GATE", source="compare")
    try:
        why_budget = task_state.budget_exceeded(task_id)
        if why_budget:
            _pause_for_budget(task_id, why_budget)
            return _reject_result(
                primary, "任务已达到预算上限，已暂停：" + why_budget,
                code="BUDGET_EXCEEDED", source="compare")
    except Exception:
        pass
    try:
        from agent_adapter import get_adapter
    except Exception as e:
        return {"ok": False, "speak": "无法加载执行体适配器:%s" % str(e)[:120]}
    try:
        for a in (primary, target):
            fit = model_catalog.fits(a, None, prompt)
            if fit.get("level") == "block":
                return _reject_result(
                    a, "对比没有发出:" + _size_deny_speak(a, None, fit, prompt),
                    code="INPUT_TOO_LONG", source="compare")
    except Exception:
        pass
    gid = "cmp-%s-%s" % (time.strftime("%m%d-%H%M%S"),
                         (task_id or "task")[-8:])
    cmp_meta = {
        "id": gid, "status": "running", "agents": [primary, target],
        "primary": primary, "target": target, "question": q[:500],
        "include_context": bool(include_context),
        "started_ts": time.time(), "results": []}
    try:
        task_state.set_meta(task_id, "compare", cmp_meta)
        task_state.set_meta(task_id, "error", None)
        task_state.set_meta(task_id, "needs_action", None)
        task_state.set_meta(task_id, "turn_result", None)
        task_state.set_status(task_id, task_state.RUNNING)
        task_state.set_phase(task_id, "comparing", "对比轮进行中",
                             "串行：%s → %s" % (primary, target))
        task_state.add_event(task_id, "compare", "开始对比轮",
                             "%s vs %s" % (primary, target))
    except Exception:
        pass
    results = []
    replies = 0
    desk_timeout = False
    for a in (primary, target):
        cur = task_state.get_task(task_id) or {}
        if cur.get("status") in ("cancelled", "paused"):
            results.append({"agent": a, "ok": False, "skipped": True,
                            "error": "任务已停止/暂停，取消对比"})
            break
        if not _try_claim_busy(a, task_id):
            results.append({"agent": a, "ok": False,
                            "error": "执行体正在处理上一条任务"})
            try:
                cmp_meta["results"] = list(results)
                task_state.set_meta(task_id, "compare", dict(cmp_meta))
            except Exception:
                pass
            continue
        desk_held = False
        t0_one = time.monotonic()
        try:
            try:
                import desk_lock as _dl_c
                if not _dl_c.acquire(a, on_wait=lambda a=a: _desk_wait_note(task_id, a)):
                    desk_timeout = True
                    results.append({"agent": a, "ok": False,
                                    "code": "DESK_LOCK_TIMEOUT",
                                    "error": "等待桌面锁超时：另一个执行体仍占用桌面，请稍后重试"})
                    break
                desk_held = True
            except Exception:
                raise
            try:
                task_state.set_phase(task_id, "comparing", "对比中：%s" % a,
                                     "等待 %s 回答" % a)
            except Exception:
                pass
            _to, _to_info = task_timeout(regs.get(a) or {}, prompt, a)
            _record_timeout_tier(task_id, _to_info, "timeout_tier_compare")
            _mark_version_untested(task_id, a)
            _cmp_model = _resolve_op_model(t, a, model)
            _cmp_tiers = _resolve_op_tiers(t, a, _cmp_model, tiers)
            ad = get_adapter(a)
            _cmp_kw = {"timeout": _to}
            if _cmp_model:
                _cmp_kw["model"] = _cmp_model
            if _cmp_tiers:
                _cmp_kw["tiers"] = _cmp_tiers
            reply = ad.send(prompt, **_cmp_kw)
            reply = str(reply or "")
            secs = time.monotonic() - t0_one
            next_turn = int((task_state.get_task(task_id) or {}).get("turns") or 1) + 1
            try:
                import agent_observability as _obs_cmp
                rec = _obs_cmp.append_turn(
                    task_id, prompt, reply, secs, agent=a,
                    kind="compare", compare_group=gid, model=_cmp_model)
                if rec is None:
                    _obs_cmp.record_session(
                        task_id, a, prompt,
                        {"ok": True, "speak": reply}, secs, title="",
                        model=_cmp_model,
                        turn=next_turn, kind="compare", compare_group=gid)
            except Exception:
                pass
            try:
                task_state.append_turn(
                    task_id, reply, secs, new_status=task_state.RUNNING,
                    prompt=prompt, agent=a, kind="compare",
                    compare_group=gid, model=_cmp_model)
            except Exception:
                pass
            results.append({"agent": a, "ok": True,
                            "model": _cmp_model or "",
                            "tiers": _cmp_tiers or {},
                            "seconds": round(secs, 1),
                            "chars": len(reply), "reply": reply[:200]})
            replies += 1
            _dbg("compare %s %s ok in %.1fs" % (task_id, a, secs))
            try:
                import agent_errors as _ae_cmp
                _ae_cmp.record_health(a, True, source="compare")
            except Exception:
                pass
        except Exception as e:
            secs = time.monotonic() - t0_one
            msg = str(e)[:300]
            results.append({"agent": a, "ok": False,
                            "seconds": round(secs, 1), "error": msg})
            _dbg("compare %s %s failed: %s" % (task_id, a, msg[:120]))
            try:
                import agent_errors as _ae_cmp
                _ae_cmp.record_health(a, False, msg, source="compare")
            except Exception:
                pass
            try:
                task_state.add_event(task_id, "compare", "对比失败：%s" % a,
                                     msg[:160])
            except Exception:
                pass
        finally:
            if desk_held:
                try:
                    import desk_lock as _dl_c2
                    _dl_c2.release()
                except Exception:
                    pass
            _release_busy(a, task_id)
        try:
            cmp_meta["results"] = list(results)
            task_state.set_meta(task_id, "compare", dict(cmp_meta))
        except Exception:
            pass
    if desk_timeout:
        _msg = "等待桌面锁超时：另一个执行体仍占用桌面，请稍后重试"
        try:
            cmp_meta["results"] = list(results)
            cmp_meta["status"] = "failed"
            cmp_meta["finished_ts"] = time.time()
            task_state.set_meta(task_id, "compare", dict(cmp_meta))
            task_state.set_status(task_id, task_state.FAILED, _msg)
            task_state.set_meta(task_id, "error", {
                "code": "DESK_LOCK_TIMEOUT", "category": "bridge",
                "label": "等待桌面锁超时", "hint": _msg,
                "retryable": True, "rule": "desk_lock"})
            task_state.add_event(task_id, "compare", "对比等待桌面锁超时", _msg)
        except Exception:
            pass
        return {"ok": False, "code": "DESK_LOCK_TIMEOUT",
                "compare_group": gid, "results": results,
                "status": "failed", "speak": _msg}
    cur = task_state.get_task(task_id) or {}
    if cur.get("status") in ("cancelled", "paused"):
        try:
            cmp_meta["results"] = results
            cmp_meta["status"] = "cancelled"
            cmp_meta["finished_ts"] = time.time()
            task_state.set_meta(task_id, "compare", dict(cmp_meta))
        except Exception:
            pass
        return {"ok": False, "code": "CANCELLED", "compare_group": gid,
                "speak": "对比轮已停止", "results": results}
    ok_any = replies > 0
    try:
        cmp_meta["results"] = list(results)
        cmp_meta["status"] = "done" if ok_any else "failed"
        cmp_meta["finished_ts"] = time.time()
        task_state.set_meta(task_id, "compare", dict(cmp_meta))
        if ok_any:
            cur_reply = (task_state.get_task(task_id) or {}).get("last_reply") or ""
            task_state.set_status(task_id, task_state.DONE, cur_reply)
            if replies < len(results):
                task_state.set_meta(task_id, "error", {
                    "code": "COMPARE_PARTIAL", "category": "flow",
                    "label": "部分对比完成",
                    "hint": "有一个执行体未返回结果，可查看事件或重试",
                    "rule": "compare"})
            else:
                task_state.set_meta(task_id, "error", None)
            task_state.add_event(task_id, "compare", "对比轮完成",
                                 "%d/%d 个执行体返回结果" % (replies, len(results)))
            if task_state.has_queued_follow_up(task_id):
                try:
                    kick_follow_up_worker()
                except Exception:
                    pass
        else:
            msg = "对比轮失败: 两个执行体都没有返回结果"
            err = {"code": "COMPARE_FAILED", "category": "flow",
                   "label": "对比轮失败", "hint": msg, "rule": "compare"}
            task_state.set_status(task_id, task_state.FAILED, msg)
            task_state.set_meta(task_id, "error", err)
            task_state.add_event(task_id, "compare", "对比轮失败", msg)
    except Exception:
        pass
    return {"ok": ok_any, "compare_group": gid, "results": results,
            "status": "done" if ok_any else "failed",
            "speak": ("对比轮完成" if ok_any else "对比轮失败")}


def handoff_task(task_id: str, agent: str, text: str,
                 model: str | None = None,
                 tiers: dict | None = None) -> dict:
    """跨执行体接力(2026-12-14): 同一任务换一个执行体继续。

    与 follow_up 的区别: 目标执行体没有原会话, 必须把任务上下文显式带过去;
    调用方(m2_api.handoff)已经确认过「上下文外发」并且任务不在执行中。
    任务归属切到新执行体, agent_runs 保留历史归属。
    """
    from cdp_driver import _dbg
    if task_state is None:
        return {"ok": False, "speak": "任务状态不可用"}
    t = task_state.get_task(task_id) or {}
    if not t:
        return _reject_result(agent or "", "任务不存在: %s" % task_id,
                              code="TASK_MISSING", source="handoff")
    try:
        why_budget = task_state.budget_exceeded(task_id)
        if why_budget:
            _pause_for_budget(task_id, why_budget)
            return _reject_result(
                agent or "", "任务已达到预算上限，已暂停：" + why_budget,
                code="BUDGET_EXCEEDED", source="handoff")
    except Exception:
        pass
    # 异步线程启动前状态可能已变(又来了一单/被用户继续), 这里再判一次
    if t.get("status") in (task_state.RUNNING, task_state.DISPATCHING,
                           task_state.QUEUED, "pending"):
        return _reject_result(agent or "", "这一轮还在执行，等它结束后再接力",
                              code="TASK_RUNNING", source="handoff")
    if t.get("status") == "paused":
        return _reject_result(agent or "", "任务已暂停，请先恢复后再接力",
                              code="TASK_PAUSED", source="handoff")
    reg = _registry().get(agent) or {}
    if not reg.get("enabled"):
        return _reject_result(agent or "",
                              "执行体 %s 未启用, 无法接力" % agent,
                              code="DISABLED", source="handoff")
    old_agent = t.get("active_agent") or t.get("agent") or ""
    model = _resolve_op_model(t, agent, model)
    ho_tiers = _resolve_op_tiers(t, agent, model, tiers)
    if old_agent and agent == old_agent:
        return _reject_result(
            agent or "",
            "当前任务已经由 %s 负责，请直接继续/跟进，不需要接力。" % old_agent,
            code="SAME_AGENT", source="handoff")
    # 入口级安全闸沿用原任务 source(远程/语音/无人值守入口不能借接力绕闸)
    try:
        import task_executor as _te
        _v, _n = _te.entry_gate(text or "继续完成任务", t.get("source") or "console")
    except Exception:
        _v, _n = "pass", ""
    if _v == "deny":
        return _reject_result(agent or "", "任务被安全闸拒绝:" + _n,
                              code="SAFETY_GATE", source="handoff")
    # 上下文: 原任务 + 上一轮回复 + 当时在等的问题/选项 + 本次指令
    parts = []
    if t.get("seed_context"):
        parts.append(str(t.get("seed_context"))[:4000])
    orig = (t.get("text") or t.get("first_prompt") or "").strip()
    if orig:
        parts.append("原任务（由 %s 执行）：%s" % (old_agent or "上一个执行体", orig))
    last = (t.get("last_reply") or "").strip()
    if last:
        parts.append("上一轮回复：%s" % last[:1200])
    pending = t.get("fork_pending") or {}
    if isinstance(pending, dict) and pending.get("question"):
        parts.append("上一轮执行体在等用户回答：%s" % pending.get("question"))
        opts = [str(o) for o in (pending.get("options") or [])][:6]
        if opts:
            parts.append("当时的可选项：%s" % " / ".join(opts))
    parts.append("现在由 %s 接力继续，请接着做，不要从头重来。\n%s"
                 % (agent, text or "继续完成剩余部分。"))
    prompt = "\n\n".join(parts)
    # 目标执行体输入长度闸
    try:
        fits = model_catalog.fits(agent, None, prompt)
        if fits.get("level") == "block":
            return _reject_result(
                agent or "",
                "接力没有发出:" + _size_deny_speak(agent, None, fits, prompt),
                code="INPUT_TOO_LONG", source="handoff")
    except Exception:
        pass
    if not _try_claim_busy(agent, task_id):
        return _reject_result(
            agent or "",
            "执行体 %s 正在处理上一条任务, 请稍后再接力" % agent,
            code="BUSY", source="handoff")
    _desk_held = False
    try:
        import desk_lock as _dl
        if not _dl.acquire(agent, on_wait=lambda: _desk_wait_note(task_id, agent)):
            _release_busy(agent, task_id)
            return _reject_result(
                agent or "", "等待桌面锁超时：另一个执行体仍占用桌面，请稍后重试",
                code="DESK_LOCK_TIMEOUT", source="handoff")
        _desk_held = True
    except Exception:
        pass
    t0 = time.monotonic()
    display_prompt = text or "继续完成剩余部分。"
    try:
        t_fresh = (task_state.get_task(task_id) or {}) if task_state is not None else {}
        if t_fresh.get("lifecycle") == task_state.LIFECYCLE_CLOSED:
            return _reject_result(agent or "", "任务 %s 已归档，无法接力" % task_id,
                                  code="TASK_CLOSED", source="handoff")
        if t_fresh.get("status") == "paused":
            return _reject_result(agent or "",
                                  "任务 %s 已暂停，请先恢复后再接力" % task_id,
                                  code="TASK_PAUSED", source="handoff")
        try:
            import agent_fork as _af_ho
            _af_ho.set_task_context(task_id, agent)
        except Exception:
            pass
        task_state.append_agent_run(task_id, agent, model=model,
                                    handoff_from=old_agent,
                                    tiers=ho_tiers or None)
        _set_route_reason(task_id, "handoff", agent)
        task_state.add_event(task_id, "handoff", "换执行体接力",
                             "%s → %s" % (old_agent or "?", agent))
        _mark_version_untested(task_id, agent)
        for _k in ("error", "needs_action", "needs_user_notified",
                   "fork_pending", "turn_result"):
            try:
                task_state.set_meta(task_id, _k, None)
            except Exception:
                pass
        # 旧会话标题属于上一个执行体, 不能留给新执行体定向
        try:
            task_state.set_meta(task_id, "session_title", None)
        except Exception:
            pass
        try:
            task_state.set_status(task_id, task_state.RUNNING)
        except Exception:
            pass
        _mark_waiting(task_id, agent, "接力")
        from agent_adapter import get_adapter
        ad = get_adapter(agent)
        # 超时分级(KI-20261220-04): 接力后的首轮沿用同一套档位
        _to, _to_info = task_timeout(reg, text, agent)
        _record_timeout_tier(task_id, _to_info)
        _kw = {"timeout": _to}
        if model:
            _kw["model"] = model
            try:
                task_state.set_meta(task_id, "model", model)
            except Exception:
                pass
        if ho_tiers:
            _kw["tiers"] = ho_tiers
        reply = ad.send(prompt, **_kw)
        _remember_cli_session(task_id, ad)
        seconds = time.monotonic() - t0
        _record_session(task_id, agent, prompt,
                        {"ok": True, "speak": reply}, t0,
                        {"model": model},
                        turn=int(t_fresh.get("turns") or 0) + 1)
        task_state.set_meta(task_id, "seed_context", None)
        task_state.append_turn(task_id, reply, seconds, prompt=display_prompt,
                               agent=agent, model=model)
        _dbg("handoff %s -> %s done in %.1fs" % (task_id, agent, seconds))
        # 新执行体若又追问, 规则答得了的继续自动答一轮
        try:
            st = _settle_fork(task_id, reply, prompt, agent, rounds=1)
            final_reply = st.get("speak") or reply
            cur_h = (task_state.get_task(task_id) or {}).get("status")
            if cur_h in ("cancelled", "paused"):
                _dbg("handoff %s -> %s keep user-state %s"
                     % (task_id, agent, cur_h))
                return {"ok": True, "speak": final_reply, "agent": agent,
                        "status": cur_h}
            if st.get("status") == "done":
                task_state.set_meta(task_id, "error", None)
                task_state.set_status(task_id, task_state.DONE, final_reply)
            elif st.get("status") == "failed":
                if st.get("error"):
                    task_state.set_meta(task_id, "error", st["error"])
                task_state.set_status(task_id, task_state.FAILED, final_reply)
        except Exception:
            final_reply = reply
            cur_h = (task_state.get_task(task_id) or {}).get("status")
            if cur_h not in ("cancelled", "paused"):
                task_state.set_meta(task_id, "error", None)
                task_state.set_status(task_id, task_state.DONE, final_reply)
        try:
            import agent_errors
            _fin_h = (task_state.get_task(task_id) or {}).get("status")
            if _fin_h in ("done", "awaiting_input"):
                agent_errors.record_health(agent, True, source="handoff")
        except Exception:
            pass
        try:
            _fin = (task_state.get_task(task_id) or {}).get("status")
            if _fin in ("done", "failed", "awaiting_input"):
                _notify_task_status(task_id, _fin, final_reply)
        except Exception:
            pass
        return {"ok": True, "speak": final_reply, "agent": agent,
                "status": (task_state.get_task(task_id) or {}).get("status")}
    except Exception as e:
        msg = "接力失败:%s" % str(e)[:300]
        err = None
        _ho_waiting = bool(getattr(e, "waiting_user", False))
        _ho_partial = str(getattr(e, "partial_text", "") or "")
        _ho_unc = bool(getattr(e, "uncertain", False)
                       or (_ho_partial and not _ho_waiting))
        _ho_ecode = str(getattr(e, "error_code", "") or "")
        try:
            cur_ho = (task_state.get_task(task_id) or {}).get("status")
            if cur_ho not in ("cancelled", "paused"):
                if _ho_waiting:
                    task_state.set_status(task_id,
                                          task_state.AWAITING_INPUT,
                                          str(e)[:500])
                    task_state.set_meta(task_id, "turn_result", {
                        "status": "waiting_user", "error_code": "ASK_USER",
                        "reason": str(e)[:200],
                        "actions": [{"action": "answer", "label": "去回答"}]})
                    task_state.set_meta(task_id, "error", None)
                    task_state.set_meta(task_id, "needs_action", {
                        "kind": "answer", "reason": str(e)[:200]})
                elif _ho_unc:
                    task_state.set_status(task_id, task_state.FAILED,
                                          _ho_partial or msg)
                    task_state.set_meta(task_id, "turn_result", {
                        "status": "uncertain", "keep_partial": _ho_partial,
                        "error_code": _ho_ecode or "TIMEOUT",
                        "reason": "执行超时，可能已部分完成，请确认处理方式",
                        "actions": [
                            {"action": "accept", "label": "按完成处理"},
                            {"action": "recollect", "label": "重新采集"},
                            {"action": "retry", "label": "重试"}]})
                    task_state.set_meta(task_id, "needs_action", {
                        "kind": "uncertain",
                        "reason": "执行超时，已保留部分正文，请确认是否已完成"})
                    err = {"code": "UNCERTAIN", "category": "timeout",
                           "label": "待确认（可能已完成）",
                           "hint": "执行在时限内未完成，已保留部分正文；请按完成处理、重新采集或重试",
                           "retryable": True, "rule": "turn_judge"}
                    task_state.set_meta(task_id, "error", err)
                else:
                    import agent_errors
                    err = agent_errors.classify(msg)
                    task_state.set_status(task_id, task_state.FAILED, msg)
                    task_state.set_meta(task_id, "error", err)
                if not _ho_waiting and err and err.get("code") != "USER_INTERRUPTED":
                    import agent_errors
                    agent_errors.record_health(
                        agent, False, msg, source="handoff",
                        stage=_failure_stage((err or {}).get("code")),
                        seconds=time.monotonic() - t0)
        except Exception:
            pass
        if _ho_waiting:
            return {"ok": False, "speak": msg, "code": "ASK_USER",
                    "waiting_user": True}
        out_ho = {"ok": False, "speak": msg,
                  "code": (_ho_ecode or (err or {}).get("code", "HANDOFF_FAILED")),
                  "error": err}
        if _ho_unc:
            out_ho["uncertain"] = True
            out_ho["partial_text"] = _ho_partial
        return out_ho
    finally:
        if _desk_held:
            try:
                import desk_lock as _dl2
                _dl2.release()
            except Exception:
                pass
        _release_busy(agent, task_id)


class FollowUpWorker(threading.Thread):
    """FR-C03 队列续发 worker(v1.1.0,SRS DETAIL-A 规格)。

    30s 周期扫描 awaiting_input 且有排队跟进的任务,自动同会话续发。
    在 relay 守护进程内启动(daemon 线程);失败分流:
      瞬态 → 回队首(内存计数≤3, 超限标 failed+通知)
      执行体忙 → 保持队列下轮再试
      永久(额度/订阅) → 清队列 + failed + 通知
    完成/失败均走 FEEDBACK(F02 toast;F01 TTS v1.3)。"""

    def __init__(self, interval: float = 30.0):
        super().__init__(daemon=True, name="follow-up-worker")
        self.interval = interval
        self._stop = threading.Event()
        self._retries: dict[str, int] = {}  # task_id → 连续瞬态失败次数

    def stop(self) -> None:
        self._stop.set()

    def run(self) -> None:
        # 首轮先等一个 interval(2026-11-29 竞态教训: 立即执行的 cycle 会在
        # 调用方 pause_task 落盘前抢跑,把刚入队的跟进按失败清掉)
        # 2026-12-18 实机修正: 旧 wait(interval) 无法被 _fu_wake 中断, 任务运行中
        # 入队的跟进要白等最多 30s; 改为 0.5s 粒度监听 wake, 收到就绪后立即 cycle。
        next_cycle = time.time() + self.interval
        while not self._stop.is_set():
            if _fu_wake.is_set():
                if self._stop.wait(0.5):
                    break
                _fu_wake.clear()
            elif time.time() < next_cycle:
                if self._stop.wait(0.5):
                    break
                continue
            else:
                if self._stop.wait(0.05):
                    break
            try:
                self._cycle()
            except Exception as e:
                _dbg("follow-up worker cycle error: %s" % str(e)[:120])
            next_cycle = time.time() + self.interval

    def _cycle(self) -> None:
        if task_state is None:
            return
        # 跨进程互斥(2026-12-20): 桥进程与 relay 常驻守护各自启动了一个续发 worker,
        # 同一轮只能有一个进程在跑 —— 否则两边都可能 pop 同一条跟进/并发投递。
        lock_h = True
        try:
            import desk_lock as _dl
            lock_h = _dl.try_file_lock(FOLLOWUP_LOCK_FILE)
        except Exception:
            lock_h = True
        if lock_h is None:
            return                      # 另一个进程的 worker 正在跑这一轮
        try:
            for t in task_state.tasks_with_pending_follow_ups():
                tid = t.get("task_id")
                agent = t.get("active_agent") or t.get("agent")
                if not tid or not agent or _busy.get(agent):
                    continue
                # 暂停态(控制面 pause_task): 冻结续发,直到 resume_task
                if t.get("status") == "paused":
                    continue
                # 执行中的任务等它本轮结束(队列保留, 下一轮扫描再发)
                if t.get("status") in ("queued", "dispatching", "running"):
                    continue
                # 该执行体还有别的任务在进行中(哪怕在另一个进程里跑): 先等它结束。
                # 2026-12-20 实机: 旧实现用 latest_task_for_agent(按 updated_ts)判断
                # "最新任务在跑", 但入队本身会把本任务 updated_ts 刷成最新 —— 守卫被
                # 绕过; 守护进程的 worker 就这样把跟进插进了桥进程正在跑的 CodeBuddy
                # 会话(taskB/turn4 串台)。任务态才是两个进程共享的事实。
                if task_state.has_other_active_task(agent, exclude_task_id=tid):
                    continue
                self._continue_one(tid, agent)
        finally:
            try:
                import desk_lock as _dl2
                _dl2.release_file_lock(lock_h)
            except Exception:
                pass

    def _continue_one(self, task_id: str, agent: str) -> None:
        from cdp_driver import _dbg
        claim = task_state.claim_follow_up(task_id, lease_seconds=120)
        if not claim:
            return
        text = str(claim.get("text") or "")
        token = str(claim.get("token") or "")
        if not text or not token:
            return
        # 已归档/取消任务的残留跟进清掉；暂停态只释放租约、保留队列(冻结直到 resume)
        _cur0 = task_state.get_task(task_id) or {}
        _st0 = _cur0.get("status")
        if _cur0.get("lifecycle") == task_state.LIFECYCLE_CLOSED or _st0 == "cancelled":
            task_state.clear_follow_ups(task_id, token=token)
            for k in (task_id, "busy:" + task_id, "user:" + task_id):
                self._retries.pop(k, None)
            return
        if _st0 == "paused":
            task_state.release_follow_up(task_id, token)
            return
        t0 = time.monotonic()

        def _user_state() -> str:
            try:
                cur = task_state.get_task(task_id) or {}
                if cur.get("lifecycle") == task_state.LIFECYCLE_CLOSED:
                    return "closed"
                if cur.get("status") in ("cancelled", "paused"):
                    return str(cur.get("status"))
            except Exception:
                pass
            return ""

        def _drop_stale() -> None:
            try:
                task_state.clear_follow_ups(task_id, token=token)
            except Exception:
                pass
            for k in (task_id, "busy:" + task_id, "user:" + task_id):
                self._retries.pop(k, None)

        result = follow_up(task_id, text, agent=agent)
        if result.get("ok"):
            try:
                task_state.ack_follow_up(task_id, token)
            except Exception:
                pass
            self._retries.pop(task_id, None)
            self._retries.pop("user:" + task_id, None)
            if result.get("degraded"):
                try:
                    task_state.add_event(task_id, "continue", "已转新任务继续",
                                         result.get("new_task_id") or "")
                except Exception:
                    pass
            _dbg("worker: follow-up delivered for %s" % task_id)
            # 成功默认安静(beta.4 M5): 跟进成功不再弹 Windows 气泡; 失败/需处理才通知。
            return

        speak = result.get("speak") or ""
        # 用户接管键鼠：不标失败、不污染健康账本，回队等下一周期重试
        if result.get("code") == "USER_INTERRUPTED":
            st = _user_state()
            if st:
                _drop_stale()
                _dbg("worker: %s user-state %s, drop follow-up" % (task_id, st))
                return
            nb = self._retries.get("user:" + task_id, 0) + 1
            self._retries["user:" + task_id] = nb
            if nb <= 12:
                task_state.release_follow_up(task_id, token)
                _dbg("worker: user interacting, requeued (%d/12)" % nb)
                return
            self._retries.pop("user:" + task_id, None)
            speak = f"检测到用户持续操作桌面(已让出 {nb} 次):{speak}"
        if "正在处理上一条任务" in speak or "正在处理" in speak or "正在执行" in speak:
            st = _user_state()
            if st:
                _drop_stale()
                _dbg("worker: %s user-state %s, drop follow-up" % (task_id, st))
                return
            nb = self._retries.get("busy:" + task_id, 0) + 1
            self._retries["busy:" + task_id] = nb
            if nb <= 20:
                task_state.release_follow_up(task_id, token)  # 忙,保留队首下轮再试
                _dbg("worker: %s busy, requeued (%d/20)" % (agent, nb))
                return
            self._retries.pop("busy:" + task_id, None)
            speak = f"执行体持续忙碌(已重试 {nb} 次):{speak}"
        is_input_err = (result.get("code") == "INPUT_TOO_LONG"
                        or "安全闸拒绝" in speak
                        or "TASK_PAUSED" in str(result.get("code") or "")
                        or "TASK_CLOSED" in str(result.get("code") or ""))
        if not is_input_err and _can_auto_retry(result):
            st = _user_state()
            if st:
                _drop_stale()
                _dbg("worker: %s user-state %s, drop follow-up" % (task_id, st))
                return
            n = self._retries.get(task_id, 0) + 1
            self._retries[task_id] = n
            if n <= 1:
                task_state.release_follow_up(task_id, token)
                _dbg("worker: safe transient, requeued (%d/1)" % n)
                return
            speak = f"跟进连续失败 {n} 次:{speak}"
        # 永久失败/重试超限:清队列 + 标 failed + 通知
        # 用户控制态不被覆盖(stop/pause 刚写的 cancelled/paused 优先)
        # 2026-12-20: 用户态也要清掉残留队列, 否则失败任务会被 worker 无限重试
        st = _user_state()
        if st:
            _drop_stale()
            _dbg("worker: %s user-state %s, skip fail-mark" % (task_id, st))
            return
        task_state.set_status(task_id, task_state.FAILED, speak)
        err = None
        try:
            import agent_errors
            err = agent_errors.classify(speak)
            task_state.set_meta(task_id, "error", err)
            if not is_input_err:
                # follow_up() 已在异常处记过一次健康/失败账本；worker 只负责最终
                # 状态收口，不再重复写账本（避免同一次失败计两笔）。
                agent_errors.record_health(agent, False, speak,
                                           source="follow_up", ledger=False)
        except Exception:
            pass
        # 永久失败(额度/限流/登录/输入过长/暂停)后冻结任务级定时续跑，避免
        # 每个间隔反复死撞同一执行体；用户处理后重新启用即可。
        try:
            t_cur = task_state.get_task(task_id) or {}
            sched = t_cur.get("schedule") or {}
            if isinstance(sched, dict) and sched.get("enabled"):
                sched = dict(sched)
                sched["enabled"] = False
                sched["state"] = "error_paused"
                sched["updated_ts"] = time.time()
                if err:
                    sched["last_error"] = str(err.get("code") or "")[:40]
                task_state.set_schedule(task_id, sched)
        except Exception:
            pass
        try:
            task_state.clear_follow_ups(task_id, token=token)
        except Exception:
            pass
        self._retries.pop(task_id, None)
        self._retries.pop("busy:" + task_id, None)
        _dbg("worker: follow-up FAILED for %s: %s" % (task_id, speak[:90]))
        try:
            import telemetry
            _lab = (err or {}).get("label") or "处理失败"
            telemetry.notify("BotCabin · 跟进失败",
                             "%s · %s（详情见任务中心）" % (agent or "执行体", _lab))
        except Exception:
            pass


def start_follow_up_worker(interval: float = 30.0) -> FollowUpWorker:
    """启动队列续发 worker(relay 守护进程调用;幂等)。"""
    global _fu_worker
    if _fu_worker and _fu_worker.is_alive():
        return _fu_worker
    _fu_worker = FollowUpWorker(interval)
    _fu_worker.start()
    _dbg("follow-up worker started (interval=%ss)" % interval)
    return _fu_worker


# ---------- 控制面(2026-11-29): stop / pause / resume ----------
# 用户验收点: 对执行体的控制=发任务/停/暂停/继续/自动应答/状态反馈 全部可用。

def pause_task(task_id: str) -> dict:
    """暂停: 状态置 paused,FollowUpWorker 跳过,队列里的跟进不再自动续发。"""
    cur = task_state.get_task(task_id)
    if not cur:
        return {"ok": False, "speak": "找不到任务 %s" % task_id}
    if cur.get("lifecycle") == task_state.LIFECYCLE_CLOSED:
        return {"ok": False, "code": "TASK_CLOSED",
                "speak": "任务 %s 已归档，不能暂停" % task_id}
    st = cur.get("status")
    if st == "paused":
        return {"ok": True, "speak": "任务 %s 已暂停" % task_id}
    # 2026-12-19 实机修正: 开放生命周期内的多轮任务(含本轮已 done / failed)也应允许
    # 冻结暂停，以便冻结排队跟进、定时续跑与后续继续，直到显式恢复。
    if st not in (task_state.QUEUED, task_state.DISPATCHING, task_state.RUNNING,
                  task_state.AWAITING_INPUT, task_state.DONE, task_state.FAILED):
        return {"ok": False,
                "speak": "任务 %s 当前是「%s」，不能暂停" % (task_id, st)}
    t = task_state.set_status(task_id, "paused")
    if not t:
        return {"ok": False, "speak": "找不到任务 %s" % task_id}
    _dbg("task %s paused" % task_id)
    return {"ok": True, "speak": "任务 %s 已暂停(跟进队列与续跑已冻结)" % task_id}


def resume_task(task_id: str) -> dict:
    """继续: paused → awaiting_input,队列跟进恢复自动续发。"""
    t = task_state.get_task(task_id)
    if not t:
        return {"ok": False, "speak": "找不到任务 %s" % task_id}
    if t.get("lifecycle") == task_state.LIFECYCLE_CLOSED:
        return {"ok": False, "code": "TASK_CLOSED",
                "speak": "任务 %s 已归档，不能恢复" % task_id}
    if t.get("status") != "paused":
        return {"ok": False, "speak": "任务 %s 不在暂停态(%s)"
                                        % (task_id, t.get("status"))}
    _clear_task_stopped(task_id)
    task_state.set_status(task_id, task_state.AWAITING_INPUT)
    try:
        task_state.set_meta(task_id, "budget_blocked", None)
        task_state.set_meta(task_id, "paused_from", None)
        task_state.set_meta(task_id, "recovery_state", None)
    except Exception:
        pass
    if task_state.has_queued_follow_up(task_id):
        kick_follow_up_worker()
    _dbg("task %s resumed" % task_id)
    return {"ok": True, "speak": "任务 %s 已继续" % task_id}


def stop_task(task_id: str) -> dict:
    """停止: 点执行体 UI 的「停止」按钮终止当前回合,任务置 cancelled。

    WB 多任务并行模型下这只停"当前活动回合"——若执行体同时跑多个任务,
    以执行体当前会话为准(如实反馈,不假装精确)。
    """
    t = task_state.get_task(task_id)
    if not t:
        return {"ok": False, "speak": "找不到任务 %s" % task_id}
    if t.get("lifecycle") == task_state.LIFECYCLE_CLOSED:
        return {"ok": False, "code": "TASK_CLOSED",
                "speak": "任务 %s 已归档，不能停止" % task_id}
    _mark_task_stopped(task_id)
    agents = [t.get("active_agent") or t.get("agent") or "workbuddy"]
    _cm_stop = t.get("compare") if isinstance(t.get("compare"), dict) else {}
    if _cm_stop.get("status") == "running":
        for _a in (_cm_stop.get("agents") or []):
            if _a and _a not in agents:
                agents.append(_a)
    clicked = False
    for agent in agents:
        reg = _registry().get(agent) or {}
        try:
            if wb_family.is_workbuddy(agent) or reg.get("driver") == "cdp":
                _wbs = wb_family.driver_for(agent)
                clicked = bool(_wbs.stop_wb()) or clicked
            elif reg.get("driver") in ("trae", "doubao", "doubaowork", "cb"):
                import importlib
                mod = {"trae": "trae_driver",
                       "doubao": "doubao_driver",
                       "doubaowork": "doubaowork_driver",
                       "cb": "codebuddy_driver"}[reg["driver"]]
                drv = importlib.import_module(mod)
                if hasattr(drv, "stop"):
                    clicked = bool(drv.stop()) or clicked
            else:
                # qwenwork 等 adapter 有 stop 的端也尝试停止当前回合
                try:
                    from agent_adapter import get_adapter
                    ad = get_adapter(agent)
                    if hasattr(ad, "stop"):
                        clicked = bool(ad.stop()) or clicked
                except Exception:
                    pass
        except Exception as e:
            _dbg("stop_task driver error(%s): %s" % (agent, str(e)[:120]))
    task_state.set_status(task_id, "cancelled",
                          "用户执行了停止(执行体按钮%s)"
                          % ("已点击" if clicked else "未找到,仅标记取消"))
    # 停止后不能留旧跟进再被 worker 续发/定时再拉起：清空排队跟进并停用定时计划
    try:
        task_state.clear_follow_ups(task_id)
    except Exception:
        pass
    try:
        sched = (task_state.get_task(task_id) or {}).get("schedule") or {}
        if isinstance(sched, dict) and sched.get("enabled"):
            sched = dict(sched)
            sched["enabled"] = False
            sched["state"] = "stopped"
            sched["updated_ts"] = time.time()
            task_state.set_schedule(task_id, sched)
    except Exception:
        pass
    _dbg("task %s stopped (driver stop=%s)" % (task_id, clicked))
    return {"ok": True,
            "speak": "任务 %s 已停止(%s)" % (task_id,
                                            "已点执行体停止按钮" if clicked
                                            else "执行体无运行回合,仅标记取消")}


def stop_all_tasks() -> dict:
    """全局急停(借鉴 computer-use 的急停语义): 停止所有活动任务并清空排队跟进。

    - 同一执行体只点一次 UI 停止按钮, 其余活动任务直接标 cancelled;
    - 排队中的 follow-up/schedule 产生的待续发队列全部清空, 防止刚停完又被拉起来;
    - 已暂停/已完成的历史任务不改状态。
    """
    if task_state is None:
        return {"ok": False, "speak": "任务状态不可用", "count": 0,
                "stopped": [], "queued_cleared": 0}
    tasks = task_state.tasks_snapshot()
    active = [t for t in tasks if t.get("status") in (
        task_state.QUEUED, task_state.DISPATCHING, task_state.RUNNING, "pending")]
    # 急停报告需包含 stop_task 自身清掉的队列条目，先统计总数再逐一清空。
    queued_cleared = sum(len(t.get("follow_ups_queued") or []) for t in tasks)
    stopped = []
    seen_agents = set()
    for t in active:
        tid = t.get("task_id")
        if not tid:
            continue
        agent = t.get("active_agent") or t.get("agent") or "workbuddy"
        try:
            if agent in seen_agents:
                task_state.set_status(tid, task_state.CANCELLED,
                                      "用户执行了全部停止")
            else:
                seen_agents.add(agent)
                stop_task(tid)
            stopped.append(tid)
        except Exception as e:
            _dbg("stop_all %s error: %s" % (tid, str(e)[:120]))
            try:
                task_state.set_status(tid, task_state.CANCELLED,
                                      "用户执行了全部停止")
                stopped.append(tid)
            except Exception:
                pass
    for t in tasks:
        tid = t.get("task_id")
        if not tid:
            continue
        try:
            task_state.clear_follow_ups(tid)
        except Exception:
            pass
    # 急停同时停用所有仍启用的定时续跑计划，避免定时器把已停止/已完成任务再次拉起
    for t in tasks:
        tid = t.get("task_id")
        if not tid:
            continue
        try:
            sched = (task_state.get_task(tid) or {}).get("schedule") or {}
            if isinstance(sched, dict) and sched.get("enabled"):
                sched = dict(sched)
                sched["enabled"] = False
                sched["state"] = "stopped"
                sched["updated_ts"] = time.time()
                task_state.set_schedule(tid, sched)
        except Exception:
            pass
    speak = "已停止全部任务（%d 个）" % len(stopped)
    if queued_cleared:
        speak += "，清空排队跟进 %d 条" % queued_cleared
    _dbg("stop_all: stopped=%d queued_cleared=%d" % (len(stopped), queued_cleared))
    return {"ok": True, "stopped": stopped, "count": len(stopped),
            "queued_cleared": queued_cleared, "speak": speak}


_FORK_ROUNDS = 3  # 单次投递内分叉自动应答轮数上限(与 WB 版一致)
_DONE_HINTS_FORK = ("已完成", "已经完成", "已创建", "已修改", "已删除", "已写入",
                    "已追加", "已保存", "任务完成", "已生成", "已提取", "已更新")


def _fork_loop_generic(send_fn, reply: str, task_text: str, timeout: float,
                       label: str = "") -> str:
    """FR-C11 通用分叉桥(router 层,所有执行体共用)。

    send_fn(text, timeout) 是执行体的原路续发入口(同会话语义)。
    循环: detect → auto_respond → 续发 → 再收集;≤ _FORK_ROUNDS 轮。
    完成语防护(礼貌收尾≠提问)/无答案转人工,与 WB 版 _handle_forks 同语义;
    结果回写案例库(FR-C11-L 学习闭环)。
    """
    import agent_fork as _af
    last_key = None    # 上一轮答过的(类型, 问句, 答案): 原样再问就不再重复灌
    for rnd in range(1, _FORK_ROUNDS + 1):
        fork = _af.detect(reply)
        if fork["state"] in ("normal", "awaiting_input"):
            return reply
        if any(h in reply for h in _DONE_HINTS_FORK):
            return reply
        auto = _af.auto_respond(fork, task_text=task_text)
        if not auto:
            _dbg("fork[%s] detected but no auto-answer, needs human"
                 % fork["state"])
            return reply
        key = (fork.get("state"), fork.get("question"), auto)
        if key == last_key:
            # 同一个问题、同一条答案, 执行体没接受(2026-12-14 实测: 连灌 3 轮
            # 同一句话, 只是浪费额度并把执行体问烦) —— 停下交给用户。
            _dbg("fork[%s] same question after same answer, needs human"
                 % fork["state"])
            return reply
        last_key = key
        _dbg("fork[%s] round %d -> auto-respond: %s"
             % (fork["state"], rnd, auto[:60]))
        try:
            reply2 = send_fn(auto, timeout=min(timeout, 180.0))
        except Exception as e:
            _dbg("fork auto-respond send failed: %s" % str(e)[:120])
            _af.record_case(reply, fork.get("state"), auto, "unhandled",
                            source=label or "router")
            return reply
        if not reply2:
            _af.record_case(reply, fork.get("state"), auto, "answered",
                            source=label or "router")
            return reply
        outcome = "re_asked" if reply2 == reply else (
            "resolved" if _af.detect(reply2)["state"]
            in ("normal", "awaiting_input") else "answered")
        _af.record_case(reply, fork.get("state"), auto, outcome,
                        source=label or "router")
        reply = reply2
    return reply


def _driver_fail(e: Exception | str) -> dict:
    """驱动异常 -> 统一失败结果（保留部分正文/等待用户/手动停止语义）。"""
    msg = str(e)
    out = {"ok": False, "speak": f"执行失败:{msg}"}
    partial = str(getattr(e, "partial_text", "") or "")
    if getattr(e, "stopped", False):
        out["stopped"] = True
        out["error_code"] = "STOPPED"
        if partial:
            out["partial_text"] = partial
    elif getattr(e, "waiting_user", False):
        out["speak"] = msg
        out["waiting_user"] = True
        out["error_code"] = str(getattr(e, "error_code", "") or "ASK_USER")
    elif partial and bool(getattr(e, "uncertain", False)):
        out["partial_text"] = partial
        out["uncertain"] = True
        out["error_code"] = str(getattr(e, "error_code", "") or "TIMEOUT")
    return out


def _deliver_impl(task_id: str, text: str, agent: str | None = None,
                  model_override: str | None = None,
                  effort: str | None = None,
                  attachments: list[str] | None = None,
                  skill: str | None = None,
                  mode: str | None = None,
                  context_tier: str | None = None,
                  thinking_level: str | None = None,
                  max_mode: bool | None = None) -> dict:
    """把任务投递给指定(或点名)执行体,阻塞至完成,返回 {"speak": 结论}。

    线程模型:每个执行体单并发(锁保证);由调用方(relay 的任务线程)决定
    在自己线程里同步等待,不阻塞隧道主循环。
    effort(M-7): 推理强度,尽力而为 —— 豆包真档位切换,Qoder 映射档位,
    其他执行体静默跳过。
    """
    t_start = time.monotonic()
    _tel_agent = None
    _tel_complexity = _estimate_complexity(text)
    _tel_model = None
    _tel_ok = False
    agent = (agent or "").strip() or _infer_agent(text)
    # 决策账本(2026-12-14): 标记本线程在跑哪一单, 驱动层的分叉自动决策
    # (CDP 循环/通用分叉桥)据此记到正确的任务上。
    try:
        import agent_fork as _af_ctx
        _af_ctx.set_task_context(task_id, agent, model_override)
    except Exception:
        pass
    _tel_agent = agent
    # effort(M-7) → 复杂度覆盖: low/simple·medium/high+/complex,
    # 全 agent 通用(registry tiers / WB 内置档 / doubao 链都按此三档组织)
    eff_complex = _effort_complexity(effort)
    reg = _registry().get(agent)
    if not reg or not reg.get("enabled"):
        _record_telemetry(task_id, agent, _tel_complexity, _tel_model, False,
                          time.monotonic() - t_start)
        return {"ok": False, "speak": f"执行体 {agent} 未注册或未启用"}
    # M-10 复核(2026-12-05): effort 仅对明确支持的执行体生效(WB 三档/
    # Qoder 档位/豆包五档)。默认如实记"未应用", 各分支真正切换成功才改写
    # 为 True —— 不让台账出现"要求了高档位就已应用"的假象。
    if effort:
        try:
            task_state.set_meta(task_id, "effort_applied", False)
        except Exception:
            pass
    # 超时分级(KI-20261220-04): 本函数内所有驱动调用统一用 _to, 档位证据记到任务上
    _to, _to_info = task_timeout(reg, text, agent)
    _record_timeout_tier(task_id, _to_info)

    if not _try_claim_busy(agent, task_id, allow_parallel=True):
        _record_telemetry(task_id, agent, _tel_complexity, _tel_model,
                          False, time.monotonic() - t_start)
        return {"ok": False,
                "speak": f"执行体 {agent} 正在处理上一条任务,请稍后再试"}
    try:
        # 标准化能力路径(2026-12-10): 附件/技能/模式由 agent_adapter 统一编排。
        # 仅在新参数出现时走这里; 纯文本+模型+档位仍走原有驱动分支, 避免回归。
        if attachments or skill or mode:
            from agent_adapter import get_adapter
            try:
                ad = get_adapter(agent)
                _mark_waiting(task_id, agent, model_override)
                reply = ad.send(
                    text, model=model_override, effort=effort,
                    attachments=attachments, skill=skill, mode=mode,
                    timeout=_to,
                    tiers={"context_tier": context_tier,
                           "thinking_level": thinking_level,
                           "max_mode": max_mode})
                _tel_ok = True
                _tel_model = model_override or "(capability)"
                _set_task_model(task_id, _tel_model)
                return {"ok": True, "speak": reply}
            except Exception as e:
                return _driver_fail(e)
        if reg.get("driver") == "cdp":
            _wbd = wb_family.driver_for(agent)
            deliver_and_collect = _wbd.deliver_and_collect
            # B4-38/M2: 内层也只允许“确认未发出/未执行”的瞬态错误重试一次；
            # 发送未生效/已发送后校验失败等可能已产生副作用的错误不再重投。
            last_err = ""
            last_exc = None
            has_tiers = bool(context_tier or thinking_level
                             or max_mode is not None)
            # B4-38/M2: 内层不再重投；安全重试统一由 deliver 的 _can_auto_retry 控制一次
            for attempt in range(1, 2):
                try:
                    # 消耗策略(v2.4): model_override(协助开发钉档)优先,
                    # 否则按任务复杂度自动选档,模型切换在新会话内、输入前执行。
                    # M-7: effort 显式覆盖复杂度(low→轻档/high+→强档)。
                    # M-10(2026-12-05 实测): WB 模型下拉前三项是**原生推理档位**
                    # 快速0.15x/均衡0.50x/极致1.00x —— effort 直接映射档位;
                    # 指定了具体模型(model_override)则模型优先(档位与模型互斥)。
                    if has_tiers:
                        # 任务级档位: 必须在**新会话 + 选模型之后**应用。
                        # 之前的顺序是先切档再投递, 而投递内部会新建会话,
                        # 产品会把模型/档位重置, 用户以为用了 960K 实际回默认。
                        # 2027-01-01 实测: 手动/自启动的 WB 没有调试口, 本分支原先
                        # 直接 new_chat() 跳过了 ensure → CDP 连接失败被吞成 False,
                        # 整单误报「无法进入全新会话」。必须先确保调试口/窗口就绪。
                        _wb_new_chat = _wbd.new_chat
                        try:
                            _wbd.ensure_wb()
                        except Exception as _we:
                            return {"ok": False,
                                    "speak": "执行失败:WorkBuddy 未就绪 —— "
                                             + str(_we)[:120]}
                        model_pref = model_override or pick_model(
                            text, agent, complexity=eff_complex)
                        _wb_new_ok = _wb_new_chat()
                        if not _wb_new_ok:
                            time.sleep(1.0)
                            _wb_new_ok = _wb_new_chat()
                        if not _wb_new_ok:
                            return {"ok": False,
                                    "speak": "执行失败:无法进入全新会话,拒绝投递"}
                        if model_pref:
                            _wbd.select_model(model_pref)
                        _tier = _apply_tiers(agent, model_pref, context_tier,
                                             thinking_level, max_mode)
                        if not _tier.get("ok"):
                            return {"ok": False,
                                    "speak": "执行失败:产品档位没切过去 —— "
                                             + str(_tier.get("err") or "")}
                        _tel_model = model_pref
                        _set_task_model(task_id, model_pref)
                        _mark_waiting(task_id, agent, model_pref)
                        reply = deliver_and_collect(
                            text, timeout=_to,
                            model_pref=None, skip_new_task=True)
                        try:
                            from agent_adapter import clean_reply as _cr
                            reply = _cr(reply, text)
                        except Exception:
                            pass
                    else:
                        if model_override:
                            model_pref = model_override
                        elif effort and agent == "workbuddy":
                            _WB_EFFORT = {"low": "快速0.15x", "medium": "均衡0.50x",
                                          "high": "极致1.00x", "ultra": "极致1.00x",
                                          "max": "极致1.00x"}
                            model_pref = _WB_EFFORT.get(effort)
                            if model_pref:
                                task_state.set_meta(task_id, "effort_applied", True)
                            if not model_pref:
                                model_pref = pick_model(text, agent,
                                                        complexity=eff_complex)
                        else:
                            model_pref = pick_model(text, agent,
                                                    complexity=eff_complex)
                        _tel_model = model_pref
                        _set_task_model(task_id, model_pref)
                        _mark_waiting(task_id, agent, model_pref)
                        reply = deliver_and_collect(
                            text, timeout=_to,
                            model_pref=model_pref,
                            strict_model=bool(model_override))
                        # 2026-12-18 实机: cdp 直连路径绕过了 adapter.send 的
                        # clean_reply，复杂首轮会把任务编号回显/已消耗/推荐
                        # chip 写进 last_reply 和会话记录。
                        try:
                            from agent_adapter import clean_reply as _cr
                            reply = _cr(reply, text)
                        except Exception:
                            pass
                    _tel_ok = True
                    # FR-C05 会话柄: 记下刚工作的会话标题,跟进期定向用
                    try:
                        import task_state as _ts
                        _lsi = _wbd.last_session_id
                        last_session_title = _wbd.last_session_title
                        if last_session_title():
                            _ts.set_meta(task_id, "session_title",
                                         last_session_title())
                            if _lsi():
                                _ts.set_meta(task_id, "session_id", _lsi())
                    except Exception:
                        pass
                    return {"ok": True, "speak": reply}
                except Exception as e:
                    # B4-38/M2: 内层不重试、不 sleep；安全重试仅在 deliver 外层一次
                    return _driver_fail(e)
            return _driver_fail(last_exc if last_exc is not None else last_err)
        if reg.get("driver") == "trae":
            # Trae 本体驱动(v1.1):CDP 9225,聊天主文档直接驱动
            from trae_driver import send_and_collect, select_model, current_model
            try:
                model_pref = model_override or pick_model(
                    text, agent, complexity=eff_complex)
                _tel_model = model_pref
                _set_task_model(task_id, model_pref)
                if model_pref:
                    try:
                        select_model(model_pref)
                    except Exception as e:
                        # M-10 复核(2026-12-05): 切换失败不能再让台账停留在
                        # "意图模型" —— 回读芯片, 如实记录实际生效档。
                        _dbg("trae model keep-current: %s" % str(e)[:90])
                        try:
                            actual = current_model()
                        except Exception:
                            actual = ""
                        _tel_model = actual or "keep-current"
                        _set_task_model(task_id, _tel_model)
                # 切模型可能重置档位: 选完模型后再切一次并回读验证
                if context_tier or thinking_level or max_mode is not None:
                    _tier = _apply_tiers(agent, model_pref, context_tier,
                                         thinking_level, max_mode)
                    if not _tier.get("ok"):
                        return {"ok": False,
                                "speak": "执行失败:产品档位没切过去 —— "
                                         + str(_tier.get("err") or "")}
                _mark_waiting(task_id, agent, model_pref)
                reply = send_and_collect(text, timeout=_to)
                _tel_ok = True
                reply = _fork_loop_generic(send_and_collect, reply, text,
                                           _to,
                                           label=agent)
                return {"ok": True, "speak": reply}
            except Exception as e:
                return _driver_fail(e)
        if reg.get("driver") == "cli":
            import cli_driver
            try:
                reply = cli_driver.send_and_collect(
                    text, timeout=_to,
                    effort=effort, model=model_override)
                _tel_ok = True
                _tel_model = model_override or ("auto(effort=%s)" % effort
                                                if effort else "auto")
                _set_task_model(task_id, _tel_model)
                reply = _fork_loop_generic(
                    lambda t, to: cli_driver.send_and_collect(
                        t, timeout=to, effort=effort, model=model_override),
                    reply, text, _to, label=agent)
                return {"ok": True, "speak": reply}
            except Exception as e:
                return _driver_fail(e)
        if reg.get("driver") == "doubao":
            # 豆包桌面版驱动(v1.2,2026-11-25):CDP 9227 + 真鼠标模型切换
            # (React 校验 isTrusted,合成事件无效;档位链 simple=Lite 免费,
            #  medium=DS Flash 0.01x,complex=Qwen 4 Max→Kimi→DS Flash 兜底;
            #  需订阅的档位自动落到链内下一个可用档)
            # M-7(2026-12-05): effort 真档位 —— 面板「推理强度」二级菜单
            # 低/中/高/极高/最高;失败不阻断投递(尽力而为)。
            from doubao_driver import (select_model_chain, select_model,
                                       send_and_collect, select_effort,
                                       ensure_doubao as _doubao_ensure,
                                       new_chat as _doubao_new_chat)
            try:
                # 2026-12-19: 豆包双模式——简单任务用「对话」页，复杂/带资产任务用「工作」页。
                _dmode = None
                try:
                    from agent_adapter import get_adapter as _get_dad
                    _dad = _get_dad("doubao")
                    _dmode = (_dad.recommend_mode(
                        text, attachments=bool(attachments), skill=bool(skill),
                        effort=effort, model=model_override,
                        tiers=bool(context_tier or thinking_level or max_mode is not None))
                        if hasattr(_dad, "recommend_mode") else None)
                except Exception:
                    _dmode = None
                if _dmode == "对话":
                    from agent_adapter import get_adapter as _get_dad2
                    _ad_d = _get_dad2("doubao")
                    _mark_waiting(task_id, agent, "对话")
                    task_state.set_meta(task_id, "mode", "对话")
                    reply = _ad_d.send(text, mode="对话",
                                       timeout=_to)
                    _tel_ok = True
                    _tel_model = "对话模式"
                    _set_task_model(task_id, _tel_model)
                    return {"ok": True, "speak": reply}
                task_state.set_meta(task_id, "mode", "工作")
                # 新任务先开新对话(2026-12-12): 此前所有任务都接在同一个对话里,
                # 上下文越滚越大; 新对话也不会沿用上一轮的模型芯片, 所以先新建、
                # 再选模型。续接同一对话走 follow_up。
                try:
                    # 2026-12-19 实机: 豆包窗口被关但进程仍在(zombie/托盘)时,
                    # 旧顺序先 new_chat 成功、select_model 才 ensure_doubao 重启;
                    # 新窗口默认停「对话」页无模型芯片 → 整单报 MODEL_SWITCH_FAIL。
                    # 先确保窗口/CDP 就绪(必要时一次重启)再开新工作页。
                    try:
                        _doubao_ensure()
                    except Exception as _ee:
                        _dbg("doubao ensure before new_chat failed: %s" % str(_ee)[:80])
                    _new_ok = _doubao_new_chat()
                    if not _new_ok:
                        time.sleep(1.0)
                        _new_ok = _doubao_new_chat()
                    if not _new_ok:
                        raise RuntimeError("豆包未能进入工作页(新任务未就绪)")
                except Exception as _e:
                    if "豆包未能进入工作页" in str(_e):
                        raise
                    _dbg("doubao new_chat skipped: %s" % str(_e)[:60])
                if model_override:
                    select_model(model_override)
                    _tel_model = model_override
                    _set_task_model(task_id, model_override)
                else:
                    # M-7: effort 覆盖复杂度 → 档位链(low→Lite 链, high→强模型链)
                    _tel_model = select_model_chain(
                        text, eff_complex or _tel_complexity)
                    _set_task_model(task_id, _tel_model)
                if effort:
                    try:
                        import model_catalog as _mc
                        eff = _mc.resolve_effort("doubao", _tel_model, effort) or effort
                        r_eff = select_effort(eff)
                        _dbg("doubao effort -> %s (%s)" % (eff, r_eff))
                        task_state.set_meta(task_id, "effort_applied", True)
                    except Exception as e:
                        _dbg("doubao effort skip %s: %s" % (effort, str(e)[:80]))
                # 新对话会重置模型侧的档位: 选完模型后再切一次并回读验证
                if context_tier or thinking_level or max_mode is not None:
                    _tier = _apply_tiers(agent, model_override or _tel_model,
                                         context_tier, thinking_level, max_mode)
                    if not _tier.get("ok"):
                        return {"ok": False,
                                "speak": "执行失败:产品档位没切过去 —— "
                                         + str(_tier.get("err") or "")}
                _mark_waiting(task_id, agent, model_override or _tel_model)
                reply = send_and_collect(text, timeout=_to)
                _tel_ok = True
                reply = _fork_loop_generic(send_and_collect, reply, text,
                                           _to,
                                           label=agent)
                return {"ok": True, "speak": reply}
            except Exception as e:
                return _driver_fail(e)
        if reg.get("driver") == "doubaowork":
            # 豆包工作桌面版(CDP 9229): 复用豆包驱动的 profile 门面, 模型/推理档
            # 走 doubaowork_driver 的 contextvar 隔离, 与豆包桌面版互不串台。
            import doubaowork_driver as _dbw
            try:
                from agent_adapter import get_adapter as _get_dwad
                _dwad = _get_dwad("doubaowork")
                _dmode = _dwad.recommend_mode(
                    text, attachments=bool(attachments), skill=bool(skill),
                    effort=effort, model=model_override,
                    tiers=bool(context_tier or thinking_level or max_mode is not None))
                if _dmode == "对话":
                    _mark_waiting(task_id, agent, "对话")
                    task_state.set_meta(task_id, "mode", "对话")
                    reply = _dwad.send(text, mode="对话", timeout=_to)
                    _tel_ok = True
                    _tel_model = "对话模式"
                    _set_task_model(task_id, _tel_model)
                    return {"ok": True, "speak": reply}
                task_state.set_meta(task_id, "mode", "工作")
                # 先确保窗口/CDP 就绪, 再开新工作页(避免僵尸窗口新页停在对话页)
                try:
                    _dbw.ensure_doubao()
                except Exception as _ee:
                    _dbg("doubaowork ensure before new_chat failed: %s"
                         % str(_ee)[:80])
                _new_ok = _dbw.new_chat()
                if not _new_ok:
                    time.sleep(1.0)
                    _new_ok = _dbw.new_chat()
                if not _new_ok:
                    raise RuntimeError("豆包工作未能进入工作页(新任务未就绪)")
                if model_override:
                    _dbw.select_model(model_override)
                    _tel_model = model_override
                    _set_task_model(task_id, model_override)
                else:
                    _tel_model = _dbw.select_model_chain(
                        text, eff_complex or _tel_complexity)
                    _tel_model = _tel_model or model_override or "自动"
                    _set_task_model(task_id, _tel_model)
                if effort:
                    try:
                        eff = model_catalog.resolve_effort(
                            "doubaowork", _tel_model, effort) or effort
                        r_eff = _dbw.select_effort(eff)
                        _dbg("doubaowork effort -> %s (%s)" % (eff, r_eff))
                        task_state.set_meta(task_id, "effort_applied", True)
                    except Exception as e:
                        _dbg("doubaowork effort skip %s: %s"
                             % (effort, str(e)[:80]))
                if context_tier or thinking_level or max_mode is not None:
                    _tier = _apply_tiers(agent, model_override or _tel_model,
                                         context_tier, thinking_level, max_mode)
                    if not _tier.get("ok"):
                        return {"ok": False,
                                "speak": "执行失败:产品档位没切过去 —— "
                                         + str(_tier.get("err") or "")}
                _mark_waiting(task_id, agent, model_override or _tel_model)
                reply = _dbw.send_and_collect(text, timeout=_to)
                _tel_ok = True
                reply = _fork_loop_generic(_dbw.send_and_collect, reply, text,
                                           _to, label=agent)
                return {"ok": True, "speak": reply}
            except Exception as e:
                return _driver_fail(e)
        if reg.get("driver") == "qwenwork":
            # QwenWork 自带 qoderclicn CLI：无头 -p，不依赖 GUI/CDP
            try:
                from agent_adapter import get_adapter
                ad = get_adapter("qwenwork")
                _mark_waiting(task_id, agent, model_override)
                reply = ad.send(
                    text, model=model_override, effort=effort, timeout=_to,
                    tiers=({"thinking_level": thinking_level}
                           if thinking_level else None))
                reply = _fork_loop_generic(
                    lambda t, timeout: ad.send(
                        t, timeout=timeout, follow_up=True),
                    reply, text, _to,
                    label="qwenwork")
                _tel_ok = True
                _tel_model = model_override or "auto"
                _set_task_model(task_id, _tel_model)
                return {"ok": True, "speak": reply}
            except Exception as e:
                return _driver_fail(e)
        if reg.get("driver") == "cb":
            from codebuddy_driver import (send_and_collect, select_model,
                                          new_chat as _cb_new_chat)
            try:
                # 新任务从空对话开始(2026-12-12): 此前所有任务都接在同一个对话
                # 后面, 单轮上下文涨到 10 万 tokens; 续接同一对话走 follow_up。
                # 模型在进了新对话之后再切。
                _cb_new_chat()
                model_pref = model_override or pick_model(
                    text, agent, complexity=eff_complex) \
                    or reg.get("model_prefix") or "Hy4Free"
                _tel_model = model_pref
                _set_task_model(task_id, model_pref)
                try:
                    sel = select_model(model_pref)
                    # 用户显式点名模型: 未回读验证(且不是“已经是该模型”)就不发
                    if model_override and not (
                            str(sel).startswith("verified:")
                            or str(sel).startswith("already:")):
                        raise RuntimeError(
                            "CodeBuddy 模型切换未验证(%s), 已拒绝投递" % str(sel)[:120])
                except Exception as e:
                    if model_override:
                        raise
                    _dbg("cb model keep-current: %s" % str(e)[:90])
                # 新会话会重置产品档位: 选完模型后再切一次并回读验证
                if context_tier or thinking_level or max_mode is not None:
                    _tier = _apply_tiers(agent, model_pref, context_tier,
                                         thinking_level, max_mode)
                    if not _tier.get("ok"):
                        return {"ok": False,
                                "speak": "执行失败:产品档位没切过去 —— "
                                         + str(_tier.get("err") or "")}
                _mark_waiting(task_id, agent, model_pref)
                reply = send_and_collect(text, timeout=_to)
                _tel_ok = True
                reply = _fork_loop_generic(send_and_collect, reply, text,
                                           _to,
                                           label=agent)
                return {"ok": True, "speak": reply}
            except Exception as e:
                return _driver_fail(e)
        if reg.get("driver") in ("module:dsh_driver", "module:opencode_driver"):
            # DSH / OpenCode / Claude Code / Codex / Gemini: 走标准 CLI 适配器,
            # 把模型、推理档与可选 worktree cwd 真实传给驱动, 免桌面锁可并行。
            try:
                from agent_adapter import get_adapter as _get_cli_ad
                ad = _get_cli_ad(agent)
                _mark_waiting(task_id, agent, model_override)
                _wt_cwd = None
                try:
                    _wt_meta = (task_state.get_task(task_id) or {}) if task_state is not None else {}
                    _wt_cwd = str(_wt_meta.get("worktree_path") or "").strip() or None
                except Exception:
                    _wt_cwd = None
                if _wt_cwd:
                    reply = ad.send(
                        text, model=model_override, effort=effort, timeout=_to,
                        tiers={"context_tier": context_tier,
                               "thinking_level": thinking_level,
                               "max_mode": max_mode},
                        cwd=_wt_cwd)
                else:
                    reply = ad.send(
                        text, model=model_override, effort=effort, timeout=_to,
                        tiers={"context_tier": context_tier,
                               "thinking_level": thinking_level,
                               "max_mode": max_mode})
                _remember_cli_session(task_id, ad)
                _tel_ok = True
                _tel_model = model_override or "auto"
                _set_task_model(task_id, _tel_model)
                try:
                    import task_state as _ts_cli
                    if model_override:
                        _ts_cli.set_meta(task_id, "model", _tel_model)
                    if effort:
                        _ts_cli.set_meta(task_id, "effort", effort)
                        _ts_cli.set_meta(task_id, "effort_applied", True)
                except Exception:
                    pass
                return {"ok": True, "speak": reply}
            except Exception as e:
                return _driver_fail(e)
        if reg.get("driver") in ("openai_compat", "opencode"):
            # 标准模块驱动(2026-12-05 补线): openai_compat_driver /
            # opencode_driver 早已存在但路由没有分支 —— 启用后会落到
            # "CLI 驱动尚未接入"的兜底。契约与插件驱动一致
            # (visibility/ensure/send_and_collect), 实验性, 默认关闭。
            import importlib
            try:
                drv = importlib.import_module(
                    {"openai_compat": "openai_compat_driver",
                     "opencode": "opencode_driver"}[reg["driver"]])
                _tel_model = model_override or "auto"
                _set_task_model(task_id, _tel_model)
                reply = drv.send_and_collect(
                    text, timeout=_to)
                _tel_ok = True
                reply = _fork_loop_generic(
                    lambda t, to: drv.send_and_collect(t, timeout=to),
                    reply, text, _to, label=agent)
                return {"ok": True, "speak": reply}
            except Exception as e:
                return _driver_fail(e)
        if reg.get("plugin"):
            # 插件执行体(v2 插排机制,2026-11-26):manifest 驱动,零核心代码接入。
            # driver=generic_cdp → 通用 CDP 驱动(manifest 填选择器/端口/真鼠标开关);
            # driver=module:x    → 自定义驱动模块(契约: ensure/send_and_collect/
            #                      select_model/visibility)。
            # 选档链来自 manifest.models(点名别名优先→复杂度档),切换失败自动落
            # 链内下一个;无 models 配置则保持当前档不切。
            import importlib
            try:
                import agent_plugin
                mod = agent_plugin.driver_module_name(reg)
                if mod:
                    drv = importlib.import_module(mod)
                else:
                    from cdp_generic_driver import get_driver
                    drv = get_driver(reg)
                chain = agent_plugin.model_chain(reg, text, _tel_complexity) \
                    if hasattr(drv, "select_model") else []
                # 注意: 此处绝不写函数内 `from cdp_driver import _dbg`——
                # 那会把 _dbg 变成整个 _deliver_impl 的局部变量,导致前面
                # 各分支 select_model 失败兜底调 _dbg 时 UnboundLocalError
                # (2026-11-29 AST 扫描定位,trae/qoder/cb 真错误全被它遮住)。
                for m in chain:
                    try:
                        drv.select_model(m)
                        _tel_model = m
                        _dbg("plugin %s model -> %s" % (agent, m))
                        break
                    except Exception as e:
                        _dbg("plugin %s model skip %s: %s" % (agent, m, str(e)[:90]))
                reply = drv.send_and_collect(text, timeout=_to)
                _tel_ok = True
                reply = _fork_loop_generic(
                    lambda t, to: drv.send_and_collect(t, timeout=to),
                    reply, text, _to, label=agent)
                return {"ok": True, "speak": reply}
            except Exception as e:
                return _driver_fail(e)
        # 未识别驱动(占位): 如实报出驱动类型, 便于接入新执行体时定位
        return {"ok": False,
                "speak": f"执行体 {agent} 的驱动 {reg.get('driver')} 尚未接入"}
    finally:
        _release_busy(agent, task_id)
        _TASK_META[task_id] = {"agent": _tel_agent or agent,
                               "complexity": _tel_complexity,
                               "model": _tel_model}
        _record_telemetry(task_id, _tel_agent or agent, _tel_complexity,
                          _tel_model, _tel_ok, time.monotonic() - t_start)
