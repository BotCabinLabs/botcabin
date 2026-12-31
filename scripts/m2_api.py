# -*- coding: utf-8 -*-
"""m2_api.py —— M2 控制台 API 端点实现(D3/D4/D5/D6/D7/D8/D9 + A13 重派)。

EXECUTION-PLAN v1.2 的 D 层缺口集中补齐(2026-12-01)。路由薄挂于
configure_token.Handler(几行分发), 实现全部在本模块, 可独立测试。

端点:
  GET  /api/models            D7  各执行体模型清单(registry models 字段
                                  + doubao 内置表合并)
  GET  /api/netdiag           D6  四步探活(进程/CDP/WS/云端)
  GET  /api/logs/tail?n=100   D5  bridge.log 尾部 N 行
  GET  /api/sessions/export   D8  sessions.jsonl → CSV
  POST /api/follow_up         D3  {task_id, text} 入跟进队列
  POST /api/tasks/redeliver   D4/A13 {task_id, agent?} 失败单重派
  POST /api/agents/<n>/start  D9  ensure 启动(带 CDP)
  POST /api/agents/<n>/stop   D9  停止当前回合(执行体进程不杀)
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import threading
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"

# 接力是长动作(执行体最长要跑 minutes 级): HTTP 立即返回"已开始", 实际投递
# 在后台线程; 控制台靠 /api/tasks 轮询进度, 不把浏览器请求挂住。
_handoff_lock = threading.Lock()
_handoff_inflight: set[str] = set()
# B3-05 对比轮: 同任务串行跑两个执行体，HTTP 立即返回 accepted，后台线程执行
_compare_lock = threading.Lock()
_compare_inflight: set[str] = set()
# 多 Agent 复核 v1: 任务完成后由另一个执行体只读复核，后台线程执行
_review_lock = threading.Lock()
_review_inflight: set[str] = set()
# B4-40 / M2: 同一任务的接力/复核/对比跨进程互斥（进程内 set 只防同进程）。
# 用原子独占创建的 marker 文件（O_CREAT|O_EXCL）而不是保持打开句柄：
# API 层即可返回 OP_IN_FLIGHT，进程崩溃后按 pid/TTL 判 stale 自动回收，
# 也不会因测试临时目录清理时文件句柄未关而锁住文件。
_task_op_lock = threading.Lock()
_task_op_handles: dict[str, Path] = {}
_OP_LOCK_TTL_S = 6 * 3600


def _task_op_path(tid: str) -> Path:
    try:
        import task_state as ts
        base = Path(ts.STATE_FILE).parent / "op_locks"
    except Exception:
        base = DATA / "op_locks"
    base.mkdir(parents=True, exist_ok=True)
    raw = str(tid or "task")
    safe = "".join(c if (c.isalnum() or c in "._-") else "_" for c in raw)[:60]
    digest = hashlib.sha256(raw.encode("utf-8", "replace")).hexdigest()[:10]
    return base / (safe + "-" + digest + ".op")


def _task_op_stale(p: Path) -> bool:
    try:
        info = json.loads(p.read_text(encoding="utf-8"))
        pid = int(info.get("pid") or 0)
        ts = float(info.get("ts") or 0)
    except Exception:
        # 崩溃在 O_EXCL 与写内容之间会留下 0 字节/坏 JSON 锁；给短暂写入宽限后视为过期
        try:
            return (time.time() - p.stat().st_mtime) > 5.0
        except Exception:
            return True
    if not pid or not ts:
        try:
            return (time.time() - p.stat().st_mtime) > 5.0
        except Exception:
            return True
    if ts and (time.time() - ts) > _OP_LOCK_TTL_S:
        return True
    if pid and pid != os.getpid():
        try:
            import task_state as _ts
            if not _ts.pid_alive(pid):
                return True
        except Exception:
            pass
    return False


def _acquire_task_op(tid: str):
    p = _task_op_path(tid)
    for _ in range(2):
        try:
            fd = os.open(str(p), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            if _task_op_stale(p):
                try:
                    p.unlink()
                except Exception:
                    pass
                continue
            return None
        except Exception:
            return None
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"pid": os.getpid(), "ts": time.time()}, f)
        except Exception:
            try:
                p.unlink()
            except Exception:
                pass
            return None
        with _task_op_lock:
            _task_op_handles[tid] = p
        return p
    return None


def _release_task_op(tid: str) -> None:
    with _task_op_lock:
        p = _task_op_handles.pop(tid, None)
    if p is not None:
        try:
            p.unlink()
        except Exception:
            pass


def _ensure_worker_lock(tid: str) -> bool:
    """API 已抢到锁则复用；直接调用 worker 时补抢一次。"""
    with _task_op_lock:
        if tid in _task_op_handles:
            return True
    return _acquire_task_op(tid) is not None


def _op_inflight_result(tid: str) -> str:
    """跨进程锁冲突时按 pending 元数据返回最贴近的 code/文案。"""
    try:
        import task_state as ts
        cur = ts.get_task(tid) or {}
        if cur.get("handoff_pending"):
            return _j(False, code="HANDOFF_INFLIGHT",
                      message="这个任务正在接力中，等它完成后再操作。")
        if cur.get("compare_pending"):
            return _j(False, code="COMPARE_INFLIGHT",
                      message="这个任务正在对比中，等它完成后再操作。")
        if cur.get("review_pending"):
            return _j(False, code="REVIEW_INFLIGHT",
                      message="这个任务正在复核中，等它完成后再操作。")
    except Exception:
        pass
    return _j(False, code="OP_IN_FLIGHT",
              message="这个任务已有接力/复核/对比在执行，请稍后再操作。")



def _j(ok: bool, **kw) -> str:
    return json.dumps(dict(ok=ok, **kw), ensure_ascii=False)


def _parse_op_tiers(payload: dict) -> dict | None:
    """M2-B: 复核/接力/对比的显式档位参数（payload.tiers 或顶层键）。"""
    if not isinstance(payload, dict):
        return None
    out: dict = {}
    raw = payload.get("tiers")
    if isinstance(raw, dict):
        for k in ("context_tier", "thinking_level", "max_mode"):
            if raw.get(k) not in (None, ""):
                out[k] = raw.get(k)
    for k in ("context_tier", "thinking_level", "max_mode"):
        if payload.get(k) not in (None, "") and k not in out:
            out[k] = payload.get(k)
    if "max_mode" in out and not isinstance(out["max_mode"], bool):
        out["max_mode"] = str(out["max_mode"]).lower() in ("1", "true", "on", "yes")
    return out or None


def _agent_label_for_view(agent: str) -> str:
    try:
        import model_catalog
        lbl = (getattr(model_catalog, "AGENT_LABELS", None) or {}).get(agent)
        if lbl:
            return str(lbl)
    except Exception:
        pass
    return str(agent or "执行体")


def _new_task_id() -> str:
    """控制台任务号: 时间 + 随机后缀。

    2026-12-13 实测 bug: 原来是「秒级时间 + 秒数后四位」, 同一秒并发派发
    4 个执行体会拿到**同一个 task_id**, 后写的覆盖先写的, 四个任务串成一条。
    """
    return "ui-%s-%s" % (time.strftime("%m%d-%H%M%S"), uuid.uuid4().hex[:8])


# ---------------- D7 models ----------------
_DOUBAO_MODELS = ["豆包 2.1 Lite", "豆包 2.1 Pro", "DeepSeek V4.1 Flash",
                  "GLM 5.4", "Qwen 4 Max", "Kimi K3.1 Pro", "Kimi K3",
                  "GLM 5.3", "GLM 5.3 Flash"]


def capabilities_overview() -> str:
    """全部已支持执行体能力快照（标准适配层；含豆包工作/DSH/OpenCode）。"""
    try:
        import agent_adapter
        return _j(True, agents=agent_adapter.all_capabilities())
    except Exception as e:
        return _j(False, message=str(e)[:200], agents={})


def upload_file(name: str, data: bytes) -> str:
    """控制台附件上传：写到 data/uploads/<批次>/<安全文件名>，返回本机路径。

    仅供本机控制台使用；调用方已在 HTTP 层限制大小。文件名只取 basename，
    并过滤路径分隔符/控制字符，避免目录穿越。
    """
    import re
    import uuid
    raw = str(name or "attachment.bin").replace("\\", "/").split("/")[-1]
    safe = re.sub(r"[^\w.\- ()\[\]]+", "_", raw, flags=re.UNICODE).strip() or "attachment.bin"
    safe = safe[:120]
    folder = DATA / "uploads" / (time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8])
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / safe
    dest.write_bytes(data)
    return _j(True, path=str(dest.resolve()), name=safe, size=len(data))


def models_overview() -> str:
    try:
        import agent_router
        agents = agent_router._registry()
    except Exception:
        try:
            reg = json.loads((ROOT / "scripts" / "agent_registry.json")
                             .read_text(encoding="utf-8"))
            agents = reg.get("agents", reg)
        except Exception:
            agents = {}
    out = {}
    for name, r in agents.items():
        if not isinstance(r, dict):
            continue
        m = r.get("models")
        if isinstance(m, dict) and m.get("named"):
            out[name] = {"named": m["named"], "source": "registry"}
        elif name in ("doubao", "doubaowork"):
            out[name] = {"named": {k.lower(): k for k in _DOUBAO_MODELS},
                         "source": "builtin"}
        else:
            out[name] = {"named": {}, "source": "none"}
    # M-8(2026-12-05): 模型能力目录 —— 每模型 上下文窗口/支持推理档/
    # 计费倍率/免费标记；DSH/OpenCode 等动态/插件执行体也走同一目录。
    try:
        import model_catalog
        import agent_adapter
        caps = agent_adapter.all_capabilities()
        names = list(out.keys()) + [a for a in list(model_catalog.CATALOGS)
                                    + list(caps) if a not in out]
        for name in names:
            if not name:
                continue
            out[name] = out.get(name, {"named": {}, "source": "none"})
            cat = model_catalog.catalog_for(name)
            out[name]["catalog"] = cat
            try:
                out[name]["meta"] = model_catalog.catalog_meta(name)
            except Exception:
                pass
            if cat:
                named = dict(out[name].get("named") or {})
                for x in cat:
                    mid = x.get("id")
                    if mid:
                        named.setdefault(str(mid).lower(), mid)
                out[name]["named"] = named
    except Exception:
        pass
    return _j(True, agents=out)


# ---------------- D6 netdiag ----------------
def netdiag() -> str:
    import socket
    steps = []

    def add(name, ok, detail=""):
        steps.append({"step": name, "ok": bool(ok), "detail": str(detail)[:120]})

    # ① 执行体进程/CDP
    try:
        import agent_router
        ov = agent_router.agents_overview()
        alive = [a["name"] for a in ov.get("agents", []) if a.get("running")]
        add("agents_running", bool(alive), ",".join(alive) or "none running")
    except Exception as e:
        add("agents_running", False, str(e))
    # ② 云端接入点(配置的 endpoint 可达性: DNS/TCP)
    try:
        cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
        ep = (cfg.get("mcp_endpoint") or cfg.get("tunnel_url") or "").strip()
        if ep:
            from urllib.parse import urlparse
            host = urlparse(ep).hostname or ""
            port = urlparse(ep).port or (443 if "wss" in ep or "https" in ep else 80)
            s = socket.socket()
            s.settimeout(3)
            s.connect((host, port))
            s.close()
            add("cloud_endpoint", True, "%s:%s" % (host, port))
        else:
            add("cloud_endpoint", True, "未配置(本机模式)")
    except Exception as e:
        add("cloud_endpoint", False, str(e))
    # ③ 本机回环(桥 API 自身)
    try:
        s = socket.socket()
        s.settimeout(1)
        s.connect(("127.0.0.1", 8877))
        s.close()
        add("bridge_api", True, "127.0.0.1:8877")
    except Exception:
        add("bridge_api", False, "8877 未监听(relay 未启动?)")
    # ④ 状态文件新鲜度
    try:
        st = json.loads((DATA / "status.json").read_text(encoding="utf-8"))
        age = time.time() - st.get("updated_ts", 0)
        add("status_fresh", age < 300, "updated %.0fs ago" % age)
    except Exception as e:
        add("status_fresh", False, str(e))
    return _j(True, steps=steps,
              all_ok=all(s["ok"] for s in steps))


def _org_unit_meta(obj) -> dict | None:
    """组织层 v1: 清洗请求里的 program 链接; 不合法返回 None(不影响任务本身)。"""
    try:
        import org_layer
        return org_layer.clean_unit_meta(obj)
    except Exception:
        return None


# ---------------- D5 logs/tail ----------------
def _explicit_free_model(agent: str, model: str | None) -> bool:
    """本次派发是否显式点名了该执行体目录里的免费模型(纯查表)。"""
    if not agent or not model:
        return False
    try:
        import model_catalog
        mi = model_catalog.model_info(agent, model)
        return bool(mi and mi.get("free"))
    except Exception:
        return False


def _auto_free_model(agent: str, text: str = "") -> str | None:
    """该执行体目录里的免费模型(多个时取装得下这段文本的); 没有返回 None。纯查表。"""
    if not agent:
        return None
    try:
        import model_catalog
        return model_catalog.free_model(agent, text or "")
    except Exception:
        return None


def _privacy_preflight(text: str = "", task_id: str = "", agent: str | None = None,
                       op: str = "dispatch",
                       attachments: list[str] | None = None) -> tuple[bool, str, dict]:
    """beta.5 B5-P2/P3/P4 API 受理前隐私闸门（默认关闭；开启后严格 fail-closed，异常绝不放行原文）。"""
    try:
        import privacy_firewall as _pf
    except Exception as e:
        return False, "", {"code": "SECRET_BLOCKED",
                           "message": f"隐私防火墙模块不可用，已阻断外发（fail-closed）：{str(e)[:80]}",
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
        return False, "", {"code": "SECRET_BLOCKED",
                           "message": f"隐私防火墙检查异常，已阻断外发（fail-closed）：{str(e)[:80]}",
                           "sensitivity": "secret", "rule_hits": {"firewall_error": 1}}
    if res.get("blocked"):
        return False, "", res
    out = str(res.get("redacted_text") if res.get("redacted_text") is not None else text)
    return True, out, res


def build_dispatch_context(text: str, workspace_id: str = "",
                           project_key: str = "",
                           budget_chars: int = 1200) -> tuple[str, dict, str]:
    """按需生成带项目记忆上下文的派发文本（NF-04/NF-08，严格 opt-in）。

    返回 (new_text, meta, err)；err 为空串表示成功。
    仅当显式传入 workspace_id 或 project_key 时才尝试注入；workspace_id 存在但
    未传 project_key 时用工作区 root 推导（规范化后为 hash，不外泄原路径）。
    meta 只含开关、长度、预算与来源标识，绝不写入 prompt/记忆正文或原始路径。
    """
    try:
        budget = int(budget_chars)
    except (TypeError, ValueError):
        budget = 1200
    if budget <= 0:
        budget = 1200
    wid = str(workspace_id or "").strip()
    pkey = str(project_key or "").strip()
    meta = {
        "injected": False,
        "chars": 0,
        "budget": budget,
        "sources": ["project_memory"],
    }
    if not wid and not pkey:
        return text, meta, ""
    try:
        if wid:
            import workspaces
            ws = workspaces.get_workspace(wid)
            if not ws:
                return text, meta, "工作区不存在"
            if not pkey:
                pkey = str(ws.get("root") or "").strip()
        import project_memory_store as pms
        # _normalize_key 校验非空与 PROJECT_KEY_MAX(260)，并将路径转为 12 位 hash
        norm_key = pms._normalize_key(pkey)
    except ValueError as e:
        return text, meta, str(e) or "project_key 不合法"
    except Exception as e:
        return text, meta, "解析项目上下文失败:" + str(e)[:120]

    try:
        import context_pack
        pack = str(context_pack.build_project_pack(
            norm_key, text, budget_chars=budget) or "")[:budget]
    except Exception:
        pack = ""
    lines = pack.splitlines()
    # build_context_block 在无记忆时也会返回纯标题「【项目记忆】」，视为空块不注入。
    body_lines = (lines[1:] if lines and lines[0].strip() == "【项目记忆】"
                  else lines)
    if not pack or not any(ln.strip() for ln in body_lines):
        return text, meta, ""
    pack = pack[:budget]
    new_text = context_pack.inject(pack, text)
    meta["injected"] = True
    meta["chars"] = len(pack)
    return new_text, meta, ""


def dispatch(payload: dict) -> str:
    """新建任务投递(console「新建任务」入口, 2026-12-02)。

    payload: {text, agent?, model?, effort?, attachments?, skill?, mode?}
    —— text 必填; attachments 为本机绝对路径列表(只接受已存在文件);
    skill 为技能/命令名; mode 为该端工作模式。
    走 ar.deliver 统一闸门(preflight/意图分类/隔离全生效)。

    v2(2026-12-04 对话式 UX): **异步受理** —— 立即登记任务(pending)并返回
    task_id, deliver 转后台线程;前端立刻得到回执, 执行进度在任务中心跟踪
    (此前同步等执行完才返回, WB 长任务发送按钮转圈十几分钟, 反主流)。"""
    try:
        import task_state as ts
        text = str(payload.get("text") or "").strip()
        agent = str(payload.get("agent") or "").strip() or None
        effort = str(payload.get("effort") or "").strip().lower() or None
        model = str(payload.get("model") or "").strip() or None
        skill = str(payload.get("skill") or "").strip() or None
        mode = str(payload.get("mode") or "").strip() or None
        # 任务级产品档位(2026-12-13): 上下文档位 / 思考强度 / Max
        context_tier = str(payload.get("context_tier") or "").strip() or None
        thinking_level = str(payload.get("thinking_level") or "").strip() or None
        max_mode = payload.get("max_mode")
        if max_mode is not None and not isinstance(max_mode, bool):
            max_mode = str(max_mode).lower() in ("1", "true", "on", "yes")
        route_mode_raw = str(payload.get("route_mode") or "").strip().lower()
        route_meta = None
        # 逐模型收敛推理档：如豆包 Lite 只有低/中/高，请求 max 收敛到 high
        if effort and agent and model:
            try:
                import model_catalog
                effort = model_catalog.resolve_effort(agent, model, effort) or effort
            except Exception:
                pass
        # 附件只接受本机已存在文件; 拒绝 URL/目录遍历占位。
        raw_att = payload.get("attachments") or []
        if isinstance(raw_att, str):
            raw_att = [x for x in raw_att.replace(";", "\n").splitlines() if x.strip()]
        attachments = []
        for p in raw_att if isinstance(raw_att, list) else []:
            s = str(p or "").strip()
            if not s:
                continue
            if "://" in s:
                return _j(False, message="附件只接受本机文件路径,不接受 URL")
            pp = Path(s)
            if not pp.is_file():
                return _j(False, message="附件不存在:%s" % s)
            attachments.append(str(pp.resolve()))
        if len(attachments) > 20:
            return _j(False, message="附件最多 20 个")
        if not text:
            return _j(False, message="任务文本不能为空")
        # NF-04/NF-08: 显式 workspace_id / project_key 时注入项目记忆上下文(opt-in)，
        # 必须先于 _privacy_preflight，使出站隐私防火墙覆盖含注入块的最终文本。
        workspace_id = str(payload.get("workspace_id") or "").strip()
        project_key = str(payload.get("project_key") or "").strip()
        context_meta = None
        if workspace_id or project_key:
            if workspace_id:
                try:
                    import workspaces as _ws_mod
                    _ws_item = _ws_mod.get_workspace(workspace_id)
                except Exception:
                    _ws_item = None
                if not _ws_item:
                    return _j(False, code="WORKSPACE_NOT_FOUND",
                              message="工作区不存在")
            text, context_meta, _ctx_err = build_dispatch_context(
                text, workspace_id=workspace_id, project_key=project_key)
            if _ctx_err:
                return _j(False, message=_ctx_err)
        # 提前生成 tid，确保隐私防火墙占位符映射直接归属本任务（B5-P6 可准确回填）
        tid = _new_task_id()
        # beta.5 B5-P2/P3/P4: 出站隐私防火墙（默认关闭；开启时在落盘前拦截 secret/local_only/敏感附件 或脱敏）
        _pf_ok, text, _pf_meta = _privacy_preflight(
            text, task_id=tid, agent=agent, op="dispatch", attachments=attachments
        )
        if not _pf_ok:
            return _j(False,
                      code=_pf_meta.get("code") or "SECRET_BLOCKED",
                      message=_pf_meta.get("message") or "隐私防火墙已阻止外发",
                      sensitivity=_pf_meta.get("sensitivity") or "secret",
                      rule_hits=_pf_meta.get("rule_hits") or {})
        # 入口级安全闸(2026-12-05): 控制台入口在受理前即拒(此前此处无闸,
        # 同一句话语音被拒而控制台直执行); 策略 core=系统级/资金级不可逆操作。
        try:
            import task_executor as _te
            _v, _n = _te.entry_gate(text, "console")
        except Exception:
            _v, _n = "pass", ""
        if _v == "deny":
            return _j(False, message="任务被安全闸拒绝:" + _n)
        _force = payload.get("force")
        if isinstance(_force, str):
            _force = _force.strip().lower() in ("1", "true", "yes", "on")
        _force = bool(_force)
        # 动态多信号智能调度（P0-2，2026-12-26）：
        # 仅在未显式指定执行体/模型且未走模型优先时触发；显式点名（含正文 @执行体）永不覆盖。
        _sched_meta = None
        _strategy_req = str(payload.get("strategy") or "").strip().lower()
        _smart_route_req = bool(payload.get("smart_route"))
        if not agent and route_mode_raw != "model" and (_strategy_req or _smart_route_req):
            try:
                import smart_scheduler as _ss
                _sp = _ss.get_prefs()
            except Exception:
                _ss = None
                _sp = {"auto_route": False, "default_strategy": "balanced"}
            _want_smart = bool(_strategy_req or _smart_route_req or (_sp and _sp.get("auto_route")))
            if _want_smart and _ss is not None:
                _text_named = None
                try:
                    import agent_router as _ar_s
                    _inf_s = _ar_s._infer_agent(text)
                    if _inf_s and _inf_s != _ar_s.default_agent():
                        _text_named = _inf_s
                except Exception:
                    _text_named = None
                if _text_named:
                    agent = _text_named
                else:
                    _pf_local = bool(payload.get("local_only"))
                    if not _pf_local:
                        try:
                            import privacy_firewall as _pf_s
                            _pf_local = bool((_pf_s.get_prefs() or {}).get("local_only"))
                        except Exception:
                            _pf_local = False
                    _sres = _ss.pick_agent(
                        text,
                        strategy=_strategy_req or (_sp.get("default_strategy") if _sp else "balanced"),
                        local_only=_pf_local,
                        force=_force,
                    )
                    if not _sres.get("ok") or not _sres.get("selected"):
                        return _j(False,
                                  code="NO_HEALTHY_AGENT",
                                  message="当前没有满足健康/额度/长度条件的可用执行体",
                                  strategy=_sres.get("strategy") or "",
                                  rejected=_sres.get("rejected") or [])
                    agent = _sres["selected"]
                    _sched_meta = {
                        "strategy": _sres.get("strategy") or "balanced",
                        "task_type": _sres.get("task_type") or "general",
                        "selected": agent,
                        "score": _sres.get("score"),
                        "reasons": _sres.get("reasons") or [],
                        "decision_ms": _sres.get("decision_ms"),
                        "candidate_count": len(_sres.get("ranked") or []),
                    }
        # beta.4 E6/B4-29: 模型优先实验（默认关闭；仅 route_mode=model 生效；
        # 显式执行体优先；只选同一 canonical 模型的可用绑定，不跨模型 fallback）
        if route_mode_raw == "model":
            _mr_payload = payload
            if not agent:
                try:
                    # 普通派发由 deliver 解析正文点名的执行体；模型优先在路由前先解析，
                    # 显式点名（非默认执行体）作为显式 agent 传入，避免被自动模型路由忽略。
                    import agent_router as _ar_m
                    _inf = _ar_m._infer_agent(text)
                    if _inf and _inf != _ar_m.default_agent():
                        _mr_payload = dict(payload)
                        _mr_payload["agent"] = _inf
                except Exception:
                    pass
            try:
                import model_router as _mrt
                _mrl = _mrt.resolve(_mr_payload)
            except Exception as e:
                return _j(False, code="MODEL_ROUTE_FAILED",
                          message="模型优先路由失败:" + str(e)[:120])
            if not _mrl.get("ok"):
                return _j(False, code=_mrl.get("code") or "MODEL_ROUTE_FAILED",
                          message=_mrl.get("message") or "模型优先路由失败",
                          requested_model=_mrl.get("requested_model") or "",
                          rejected=_mrl.get("rejected") or [])
            agent = _mrl.get("resolved_agent") or agent
            model = _mrl.get("resolved_model") or model
            route_meta = {
                "requested_model": str(_mrl.get("requested_model") or ""),
                "canonical_id": str(_mrl.get("canonical_id") or ""),
                "model_family": str(_mrl.get("model_family") or "unknown"),
                "resolved_agent": agent or "",
                "resolved_model": model or "",
                "decision_reason": str(_mrl.get("decision_reason") or ""),
                "candidate_count": int(_mrl.get("candidate_count") or 0),
                "fallback": False,
            }
        # 2026-12-19 修正: 控制台受理前即做输入长度闸预检，避免 100,008 字超长文本
        # 先返回 ok=True 创建垃圾任务再在后台线程里失败。
        if agent:
            try:
                import model_catalog as _mc
                _fit = _mc.fits(agent, model, text)
                if _fit.get("level") == "block":
                    _why = "；".join(_fit.get("reasons") or ["输入超过执行体上限"])
                    return _j(False, code="INPUT_TOO_LONG",
                              message="输入过长未发出:" + _why)
            except Exception:
                pass
        # P0-4: 解析 worktree 隔离意图（真正创建延后至所有前置门禁通过之后，避免早退泄露）
        _wt_meta = None
        _isolation = str(payload.get("isolation") or "").strip().lower()
        _repo_path = str(payload.get("repo_path") or "").strip()
        if _isolation == "worktree":
            if not _repo_path:
                return _j(False, code="INVALID_REPO_PATH",
                          message="启用 worktree 隔离必须提供本机 Git 仓库路径 (repo_path)")
            # 仅允许支持 cwd 隔离的无头 CLI 执行体（绝不放行会改用户真实目录的 GUI 执行体）
            _wt_agents = {"opencode", "deepseek-harness"}
            _wt_drvs = {"module:opencode_driver", "module:dsh_driver", "cli"}
            if agent:
                _ag_drv = ""
                try:
                    import agent_router as _ar_wt
                    _ag_drv = str((_ar_wt._registry().get(agent) or {}).get("driver") or "")
                except Exception:
                    _ag_drv = ""
                if agent not in _wt_agents and _ag_drv not in _wt_drvs:
                    return _j(False, code="WORKTREE_UNSUPPORTED",
                              agent=agent,
                              message=f"执行体 {agent} 不支持独立 Git Worktree 隔离，请改用支持本机目录的执行体（OpenCode / DeepSeek Harness）。")
        # 2026-12-19: 额度耗尽/限流/登录墙等账号级阻塞态派发前止损。
        # 10 分钟 TTL 内直接返回真实错误码，避免空等超时；用户处理后可用 force=true 立即重试。
        _auto_switched_from = None
        _model_explicit = bool(model)
        if agent and not _force:
            try:
                import agent_errors as _ae
                _blk = _ae.known_block(agent, ttl_s=600.0)
            except Exception:
                _blk = None
            if _blk:
                _code = _blk.get("code") or "AGENT_BLOCKED"
                _label = _blk.get("label") or _code
                _hint = _blk.get("hint") or ""
                if _code == "QUOTA_EXHAUSTED":
                    # 2026-12-21: 额度/积分耗尽后别再拿付费档去跑第二个任务(确定性规则, 纯查表):
                    #   显式点名免费档 → 放行;
                    #   没点名模型 → 自动改用该执行体目录里的免费档(记 model_fallback/事件);
                    #   显式点名了付费档 → 仍拒绝并提示(尊重显式选择; 可改免费档或 force);
                    #   该执行体目录里没有免费档 → 拒绝并说明, 不静默重试。
                    if _explicit_free_model(agent, model):
                        pass
                    elif not model:
                        _fm = _auto_free_model(agent, text)
                        if _fm:
                            _auto_switched_from = ""
                            model = _fm
                        else:
                            return _j(False, code=_code, agent=agent, hint=_hint,
                                      label=_label,
                                      message="执行体 %s 最近失败：%s（%s）；该执行体没有可用的"
                                              "免费模型，请充值/签到或改用其他执行体。"
                                              % (agent, _label, _hint))
                    else:
                        return _j(False, code=_code, agent=agent, hint=_hint,
                                  label=_label,
                                  message="执行体 %s 最近失败：%s（%s）；付费档额度未恢复，"
                                          "可改用该执行体免费档、改用其他执行体，或传 force=true 重试。"
                                          % (agent, _label, _hint))
                else:
                    return _j(False, code=_code, agent=agent, hint=_hint,
                              label=_label,
                              message="执行体 %s 最近失败：%s（%s）；处理后重试，"
                                      "或改用其他执行体；确需立即重试可传 force=true。"
                                      % (agent, _label, _hint))
        # 文本明确承接上一个任务（“继续上一个任务/接着刚才的…”）→ 接回原任务，
        # 不新建 pending 任务、不另开 WorkBuddy 会话（2026-12-18）。
        # 组织层 v1(2026-12-20 实机): 带 program 的是显式新工作单元(如独立复核),
        # 一律不走延续判定 —— 复核提示词里的“上一轮…结果”曾把复核要求追加到
        # 一个无关的旧任务上(规则过度应用), 复核人必须在全新会话里独立工作。
        _unit = _org_unit_meta(payload.get("program"))
        _continuation_extras = bool(
            attachments or skill or mode or context_tier or model or effort
            or thinking_level or max_mode is not None or _unit or _isolation == "worktree"
            or workspace_id or project_key)
        if not _continuation_extras:
            _cont = None
            try:
                _resolver = getattr(ts, "resolve_continuation", None)
                if _resolver:
                    _cont = _resolver(text, agent=agent)
            except Exception:
                _cont = None
            if _cont:
                _raw = follow_up({"task_id": _cont.get("task_id") or "",
                                  "text": text})
                try:
                    _jr = json.loads(_raw)
                except Exception:
                    _jr = {"ok": False, "message": "继续原任务失败"}
                if not isinstance(_jr, dict):
                    _jr = {"ok": False, "message": "继续原任务失败"}
                _jr.setdefault("task_id", _cont.get("task_id") or "")
                _jr["continued"] = True
                if _jr.get("ok"):
                    _jr.setdefault("status", _cont.get("status"))
                    _jr.setdefault("message", "已接到原任务继续")
                return json.dumps(_jr, ensure_ascii=False)
        # 全部前置门禁通过后再创建 Git Worktree，避免账号阻塞/延续短路早退造成工作树泄露
        if _isolation == "worktree":
            if not agent:
                try:
                    import agent_router as _ar_wt2
                    agent = _ar_wt2.default_agent()
                except Exception:
                    agent = ""
            _wt_agents = {"opencode", "deepseek-harness"}
            _wt_drvs = {"module:opencode_driver", "module:dsh_driver", "cli"}
            _ag_drv2 = ""
            if agent:
                try:
                    import agent_router as _ar_wt3
                    _ag_drv2 = str((_ar_wt3._registry().get(agent) or {}).get("driver") or "")
                except Exception:
                    _ag_drv2 = ""
            if agent and agent not in _wt_agents and _ag_drv2 not in _wt_drvs:
                return _j(False, code="WORKTREE_UNSUPPORTED", agent=agent,
                          message=f"执行体 {agent} 不支持独立 Git Worktree 隔离，请改用支持本机目录的执行体（OpenCode / DeepSeek Harness）。")
            try:
                import worktree_manager as _wm
                _wt_res = _wm.create_worktree(tid, _repo_path,
                                              base_ref=str(payload.get("base_ref") or "HEAD"))
            except Exception as _we:
                _wt_res = {"ok": False, "code": "WORKTREE_CREATE_FAILED",
                           "message": str(_we)[:160]}
            if not _wt_res.get("ok"):
                return _j(False,
                          code=_wt_res.get("code") or "WORKTREE_CREATE_FAILED",
                          message=_wt_res.get("message") or "创建隔离工作树失败")
            _wt_meta = {
                "repo_root": _wt_res.get("repo_root") or "",
                "worktree_path": _wt_res.get("worktree_path") or "",
                "branch": _wt_res.get("branch") or "",
                "base_ref": _wt_res.get("base_ref") or "HEAD",
            }
        # 立即登记(任务中心可见 pending), deliver 会接管状态机
        try:
            ts.create_task(tid, agent or "", text, model)
        except Exception:
            if _wt_meta:
                try:
                    import worktree_manager as _wm_rb
                    _wm_rb.remove_worktree(tid, delete_branch=True)
                except Exception:
                    pass
            raise
        ts.set_status(tid, "pending")
        ts.set_meta(tid, "source", "console")
        if workspace_id:
            ts.set_meta(tid, "workspace_id", workspace_id)
        if context_meta is not None:
            ts.set_meta(tid, "context_pack", context_meta)
        if _pf_meta and _pf_meta.get("action") == "redacted":
            try:
                ts.set_meta(tid, "privacy", {
                    "redacted": True,
                    "sensitivity": _pf_meta.get("sensitivity") or "confidential",
                    "rule_hits": _pf_meta.get("rule_hits") or {},
                    "placeholder_count": int(_pf_meta.get("placeholder_count") or 0),
                })
            except Exception:
                pass
        if route_meta is not None:
            try:
                ts.set_meta(tid, "route_mode", "model")
                ts.set_meta(tid, "model_first", route_meta)
            except Exception:
                pass
        if _sched_meta is not None:
            try:
                ts.set_meta(tid, "route_decision", _sched_meta)
            except Exception:
                pass
        if _auto_switched_from is not None:
            try:
                ts.set_meta(tid, "model_fallback", {
                    "from": _auto_switched_from, "to": model or "",
                    "reason": "QUOTA_EXHAUSTED", "ts": time.time()})
                ts.add_event(tid, "model", "付费额度已耗尽，自动改用免费档",
                             str(model or ""))
            except Exception:
                pass
        # 组织层 v1(2026-12-20): 任务 → 工作单元链接(create_task 会保留该字段)
        if _unit:
            ts.set_meta(tid, "unit", _unit)
        if effort:
            ts.set_meta(tid, "effort", effort)
        if skill:
            ts.set_meta(tid, "skill", skill)
        if mode:
            ts.set_meta(tid, "mode", mode)
        if attachments:
            ts.set_meta(tid, "attachments", attachments)
        if _wt_meta:
            ts.set_meta(tid, "worktree", _wt_meta)
            ts.set_meta(tid, "worktree_path", _wt_meta.get("worktree_path") or "")
            ts.set_meta(tid, "worktree_branch", _wt_meta.get("branch") or "")
        # 注意: 这里不写 tiers_requested —— deliver 的 create_task 会重置任务记录,
        # 实际生效的档位由 deliver 写到 meta["tiers"](2026-12-13)
        th = threading.Thread(target=_dispatch_worker,
                              args=(tid, text, agent, model, effort,
                                    attachments, skill, mode),
                              kwargs={"context_tier": context_tier,
                                      "thinking_level": thinking_level,
                                      "max_mode": max_mode,
                                      "model_explicit": _model_explicit},
                              daemon=True)
        th.start()
        return _j(True, task_id=tid, status="pending",
                  agent=agent or "", effort=effort or "auto",
                  model=model or "auto", attachments=attachments,
                  skill=skill or "", mode=mode or "",
                  context_tier=context_tier or "", thinking_level=thinking_level or "",
                  max_mode=max_mode, unit=_unit,
                  **({"workspace_id": workspace_id} if workspace_id else {}),
                  **({"context_pack": context_meta} if context_meta is not None else {}),
                  **({"model_fallback": True} if _auto_switched_from is not None else {}),
                  **({"worktree": _wt_meta} if _wt_meta else {}),
                  **({"route_decision": _sched_meta} if _sched_meta else {}),
                  **({"route_mode": "model",
                      "resolved_agent": route_meta["resolved_agent"],
                      "resolved_model": route_meta["resolved_model"],
                      "decision_reason": route_meta["decision_reason"],
                      "model_family": route_meta.get("model_family") or "",
                      "candidate_count": int(route_meta.get("candidate_count") or 0),
                      "fallback": bool(route_meta.get("fallback"))}
                     if route_meta else {}),
                  message="已受理, 执行进度可在任务中心跟踪")
    except Exception as e:
        return _j(False, message=str(e)[:160])


def _dispatch_worker(tid: str, text: str, agent: str | None,
                     model: str | None = None,
                     effort: str | None = None,
                     attachments: list[str] | None = None,
                     skill: str | None = None,
                     mode: str | None = None,
                     context_tier: str | None = None,
                     thinking_level: str | None = None,
                     max_mode: bool | None = None,
                     model_explicit: bool = True) -> None:
    """后台执行派发(与 relay 任务线程同模式; 异常落任务态, 不抛出)。"""
    try:
        import agent_router as ar
        ar.deliver(tid, text, agent=agent, model_override=model, effort=effort,
                   source="console", attachments=attachments, skill=skill,
                   mode=mode, context_tier=context_tier,
                   thinking_level=thinking_level, max_mode=max_mode,
                   auto_continue=False, model_explicit=model_explicit)
    except Exception as e:
        try:
            import agent_errors
            import agent_router as ar
            import task_state as ts
            msg = "执行失败:%s" % str(e)[:140]
            cur_t = ts.get_task(tid) or {}
            if cur_t.get("status") not in ("cancelled", "paused"):
                ts.set_status(tid, "failed", msg)
                ts.set_meta(tid, "error", agent_errors.classify(msg))
            tgt = cur_t.get("active_agent") or cur_t.get("agent") or agent or ar.default_agent()
            if tgt and cur_t.get("status") not in ("cancelled", "paused"):
                agent_errors.record_health(tgt, False, msg, source="dispatch")
        except Exception:
            pass


def ts_get(tid):
    try:
        import task_state as ts
        return ts.get_task(tid)
    except Exception:
        return None


def logs_tail(n: int = 100) -> str:
    log = DATA / "bridge.log"
    if not log.exists():
        return _j(True, lines=[], note="no log file")
    try:
        n = max(10, min(int(n), 1000))
    except Exception:
        n = 100
    # 尾部读取(不整读大文件)
    with open(log, "rb") as f:
        f.seek(0, 2)
        size = f.tell()
        block = min(size, n * 300)
        f.seek(size - block)
        data = f.read().decode("utf-8", "replace")
    lines = data.splitlines()[-n:]
    return _j(True, lines=lines, total_bytes=size)


# ---------------- D8 sessions/export (CSV) ----------------
def sessions_export() -> str:
    import csv
    import io
    src = DATA / "sessions.jsonl"
    rows = []
    if src.exists():
        for line in src.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                rows.append(json.loads(line))
            except Exception:
                continue
    buf = io.StringIO()
    w = csv.writer(buf)
    cols = ["ts", "task_id", "agent", "status", "speak", "seconds"]
    w.writerow(cols)
    def _csv_safe(v):
        s = str(v if v is not None else "")
        if s and s[0] in ("=", "+", "-", "@", "\t", "\r"):
            return "'" + s
        return s
    for r in rows:
        w.writerow([_csv_safe(r.get(c, "")) for c in cols])
    return buf.getvalue()


# ---------------- D3 follow_up ----------------
def _continue_preflight(t: dict) -> str:
    """继续历史任务前检查可恢复会话; 返回拒绝原因(空串=可继续)。"""
    if t.get("seed_context"):
        return ""  # 分叉任务: 首轮用 seed_context 开新会话, 不依赖旧会话
    task_id = t.get("task_id") or ""
    sess = {}
    try:
        import agent_observability as obs
        sess = obs.session_detail(task_id) or {}
    except Exception:
        sess = {}
    title = t.get("session_title") or sess.get("title") or ""
    # 没有任何会话记录: 续发必然找不到落点, 明确拒绝并给出替代路径
    if not sess:
        return ("这个任务没有可恢复的会话记录（可能当时没发出去或客户端已重装）。"
                "可以用「接力」换一个执行体继续，或复制为新任务。")
    agent = t.get("active_agent") or t.get("agent") or ""
    # WorkBuddy(国内版/国际版)靠会话标题定向; 标题为空时驱动会拒绝盲发
    if agent in ("workbuddy", "workbuddy-ai") and not title:
        return ("这个任务没有可恢复的会话标题（WorkBuddy 换会话后无法定位原对话）。"
                "可以用「接力」换一个执行体继续，或复制为新任务。")
    return ""


def follow_up(payload: dict) -> str:
    try:
        import task_state as ts
        tid = str(payload.get("task_id") or "").strip()
        text = str(payload.get("text") or "").strip()
        if not tid or not text:
            return _j(False, message="缺少 task_id 或 text")
        t = ts.get_task(tid)
        if not t:
            return _j(False, message="任务不存在, 无法入跟进队列: %s" % tid)
        if t.get("lifecycle") == ts.LIFECYCLE_CLOSED:
            return _j(False, code="TASK_CLOSED",
                      message="任务已归档，不能继续；可复制为新任务。")
        _pf_ok, text, _pf_meta = _privacy_preflight(
            text, task_id=tid, agent=t.get("active_agent") or t.get("agent") or "",
            op="follow_up"
        )
        if not _pf_ok:
            return _j(False,
                      code=_pf_meta.get("code") or "SECRET_BLOCKED",
                      message=_pf_meta.get("message") or "隐私防火墙已阻止外发",
                      sensitivity=_pf_meta.get("sensitivity") or "secret",
                      rule_hits=_pf_meta.get("rule_hits") or {})
        st = t.get("status")
        if st == "paused":
            return _j(False, code="TASK_PAUSED",
                      message="任务已暂停，请先恢复再继续。")
        why_budget = ts.budget_exceeded(tid)
        if why_budget:
            try:
                ts.set_meta(tid, "paused_from", st)
            except Exception:
                pass
            ts.pause_for_budget(tid, why_budget)
            return _j(False, code="BUDGET_EXCEEDED",
                      message="任务已达到预算上限，已暂停：" + why_budget)
        agent_req = str(payload.get("agent") or "").strip()
        cur_agent = t.get("active_agent") or t.get("agent") or ""
        if agent_req and cur_agent and agent_req != cur_agent:
            return _j(False, code="USE_HANDOFF",
                      message="换执行体请走「接力」：需要确认把任务上下文发送给 %s。"
                              % agent_req)
        # 历史任务(已完成/失败/已停止)继续 = 同一任务追加回合(2026-12-14)
        waiting_turn = st in ("pending", "queued", ts.DISPATCHING, ts.RUNNING)
        if st in (ts.DONE, ts.FAILED, ts.CANCELLED):
            why = _continue_preflight(t)
            if why:
                return _j(False, code="SESSION_LOST", message=why)
        # 组织层 v1: 回修/续发轮次同样带上单元链接(attempt 为当前尝试序号)
        _unit = _org_unit_meta(payload.get("program"))
        if _unit:
            ts.set_meta(tid, "unit", _unit)
        n = ts.queue_follow_up(tid, text)
        if n is None or (isinstance(n, int) and n < 0):
            return _j(False, message="任务不存在, 无法入跟进队列: %s" % tid)
        if st in (ts.DONE, ts.FAILED, ts.CANCELLED):
            # 不在这里改状态: 续发 worker 现在会扫 done/failed, 等它真正发出时
            # 才由 _mark_waiting 置为执行中。若任务不是该执行体最新一单, 路由会
            # 自动降级为新任务, 原任务保持完成态(历史不被改写)。
            try:
                ts.set_meta(tid, "needs_action", None)
                ts.set_meta(tid, "turn_result", None)
                # 续发/重新采集排队时清掉过期错误，避免任务仍显示待确认且允许
                # 与正在排队的新回合竞态；新一轮若再失败会重新落 error。
                ts.set_meta(tid, "error", None)
            except Exception:
                pass
            ts.add_event(tid, "continue", "已提交继续", text[:160])
        try:
            import agent_router as ar
            ar.kick_follow_up_worker()      # 立刻续发, 不等 30s 周期
        except Exception:
            pass
        return _j(True, queued=n, waiting_turn=waiting_turn,
                  message=("已入跟进队列（本轮结束后发送）" if waiting_turn
                           else "已入跟进队列"))
    except Exception as e:
        return _j(False, message=str(e)[:160])


def _handoff_worker(tid: str, agent: str, text: str,
                    model: str | None = None,
                    tiers: dict | None = None) -> None:
    """后台执行接力; 失败由 handoff_task 自己落到任务状态/错误里。"""
    if not _ensure_worker_lock(tid):
        with _handoff_lock:
            _handoff_inflight.discard(tid)
        return
    try:
        import agent_router as ar
        res = ar.handoff_task(tid, agent, text, model=model, tiers=tiers)
        if isinstance(res, dict) and res.get("ok") is False:
            try:
                import task_state as ts
                msg = str(res.get("speak") or res.get("message") or "接力失败")[:300]
                err = res.get("error")
                if not isinstance(err, dict):
                    try:
                        import agent_errors
                        err = agent_errors.classify(msg)
                    except Exception:
                        err = None
                if not isinstance(err, dict) or not err.get("code") or err.get("code") == "UNKNOWN":
                    err = {"code": res.get("code") or "HANDOFF_FAILED",
                           "category": "flow", "label": "接力失败",
                           "hint": msg, "rule": "handoff"}
                cur = ts.get_task(tid) or {}
                if cur.get("status") not in ("cancelled", "paused"):
                    ts.set_status(tid, ts.FAILED, msg)
                    ts.set_meta(tid, "error", err)
            except Exception:
                pass
    except Exception as e:
        try:
            import task_state as ts
            msg = "接力失败:%s" % str(e)[:240]
            cur = ts.get_task(tid) or {}
            if cur.get("status") not in ("cancelled", "paused"):
                ts.set_status(tid, ts.FAILED, msg)
                try:
                    import agent_errors
                    err = agent_errors.classify(msg)
                    if not err.get("code") or err.get("code") == "UNKNOWN":
                        err = {"code": "HANDOFF_FAILED", "category": "flow",
                               "label": "接力失败", "hint": msg, "rule": "handoff"}
                    ts.set_meta(tid, "error", err)
                except Exception:
                    pass
        except Exception:
            pass
    finally:
        # 先清 pending 再释放 inflight：外部/测试看到 inflight 消失时表示
        # 这个后台线程已不再触碰 task_state，避免 teardown 后晚到的写入。
        try:
            import task_state as ts
            ts.set_meta(tid, "handoff_pending", None)
        except Exception:
            pass
        with _handoff_lock:
            _handoff_inflight.discard(tid)
        _release_task_op(tid)


def handoff(payload: dict) -> str:
    """跨执行体接力: 同一任务换一个执行体继续。

    安全边界(2026-12-14 设计决定):
      · confirm_context 必须为真 —— 任务上下文会发给另一家模型;
      · 任务本轮还在执行时拒绝接力, 等它结束再交接(避免两边同时改);
      · 走原任务的入口安全闸, 远程/无人值守入口不能借接力绕闸。
    异步(2026-12-14 晚): 立即返回 accepted, 后台线程投递, 控制台轮询任务状态。
    """
    try:
        import task_state as ts
        tid = str(payload.get("task_id") or "").strip()
        agent = str(payload.get("agent") or "").strip()
        text = str(payload.get("text") or "").strip()
        if not tid or not agent:
            return _j(False, message="缺少 task_id 或 agent")
        t = ts.get_task(tid)
        if not t:
            return _j(False, message="任务不存在: %s" % tid)
        if t.get("lifecycle") == ts.LIFECYCLE_CLOSED:
            return _j(False, code="TASK_CLOSED", message="任务已归档，不能接力。")
        cur_agent = t.get("active_agent") or t.get("agent") or ""
        if cur_agent and agent == cur_agent:
            return _j(False, code="SAME_AGENT",
                      message="当前任务已经由 %s 负责，直接继续/跟进即可，"
                              "不需要接力。" % cur_agent)
        try:
            import agent_router as _ar_reg
            _reg = (_ar_reg._registry() or {}).get(agent) or {}
            if not _reg or not _reg.get("enabled"):
                return _j(False, code="AGENT_NOT_ENABLED",
                          message="执行体 %s 不存在或未启用，无法接力。" % agent)
        except Exception:
            pass
        st = t.get("status")
        if st in (ts.RUNNING, ts.DISPATCHING, ts.QUEUED, "pending"):
            return _j(False, code="TASK_RUNNING",
                      message="这一轮还在执行，等它结束后再接力（避免两边同时改同一份东西）。")
        if st == "paused":
            return _j(False, code="TASK_PAUSED",
                      message="任务已暂停，请先恢复后再接力。")
        if payload.get("confirm_context") is not True:
            return _j(False, code="NEED_CONFIRM",
                      message="接力会把任务上下文发送给 %s，请先确认。" % agent)
        # P0-4: 若传入结构化交接单 brief，先组装成标准工程交接单，再统一过隐私防火墙
        if isinstance(payload.get("brief"), dict):
            try:
                import orchestrator_chains as _oc
                text = _oc.build_handoff_brief(
                    payload["brief"],
                    fallback_text=text,
                    next_instruction=str(payload.get("next_instruction") or text or ""),
                )
            except Exception:
                pass
        _pf_ok, text, _pf_meta = _privacy_preflight(
            text, task_id=tid, agent=agent, op="handoff"
        )
        if not _pf_ok:
            return _j(False,
                      code=_pf_meta.get("code") or "SECRET_BLOCKED",
                      message=_pf_meta.get("message") or "隐私防火墙已阻止外发",
                      sensitivity=_pf_meta.get("sensitivity") or "secret",
                      rule_hits=_pf_meta.get("rule_hits") or {})
        why_budget = ts.budget_exceeded(tid)
        if why_budget:
            try:
                ts.set_meta(tid, "paused_from", st)
            except Exception:
                pass
            ts.pause_for_budget(tid, why_budget)
            return _j(False, code="BUDGET_EXCEEDED",
                      message="任务已达到预算上限，已暂停：" + why_budget)
        model_req = str(payload.get("model") or "").strip() or None
        tiers_req = _parse_op_tiers(payload)
        try:
            import agent_router as ar
            if ar.agent_busy(agent):
                return _j(False, code="BUSY",
                          message="执行体 %s 正在处理上一条任务，请稍后再接力。" % agent)
        except Exception:
            pass
        with _handoff_lock:
            if tid in _handoff_inflight:
                return _j(False, code="HANDOFF_INFLIGHT",
                          message="这个任务已经在接力中，等它开始执行。")
            with _compare_lock:
                if tid in _compare_inflight:
                    return _j(False, code="COMPARE_INFLIGHT",
                              message="这个任务正在对比中，等它完成后再接力。")
                with _review_lock:
                    if tid in _review_inflight:
                        return _j(False, code="REVIEW_INFLIGHT",
                                  message="这个任务正在独立复核中，等它完成后再接力。")
                _handoff_inflight.add(tid)
        if _acquire_task_op(tid) is None:
            with _handoff_lock:
                _handoff_inflight.discard(tid)
            return _op_inflight_result(tid)
        try:
            ts.set_meta(tid, "handoff_pending", {
                "agent": agent, "ts": time.time(),
                "model": model_req or "",
                "tiers": tiers_req or {}})
        except Exception:
            pass
        try:
            threading.Thread(target=_handoff_worker,
                             args=(tid, agent, text, model_req, tiers_req),
                             kwargs={}, daemon=True, name="handoff").start()
        except Exception as te:
            with _handoff_lock:
                _handoff_inflight.discard(tid)
            try:
                ts.set_meta(tid, "handoff_pending", None)
            except Exception:
                pass
            _release_task_op(tid)
            return _j(False, message="启动接力线程失败:%s" % str(te)[:120])
        return _j(True, accepted=True, agent=agent,
                  message="已开始接力给 %s" % agent)
    except Exception as e:
        return _j(False, message=str(e)[:160])


def _review_worker(tid: str, agent: str, model: str | None = None,
                   tiers: dict | None = None) -> None:
    """后台执行独立复核；失败落在 review 元数据里，不改写原作者结果状态。"""
    if not _ensure_worker_lock(tid):
        with _review_lock:
            _review_inflight.discard(tid)
        return
    try:
        import agent_router as ar
        res = ar.review_task(tid, agent, model=model, tiers=tiers)
        if isinstance(res, dict) and res.get("ok") is False:
            try:
                import task_state as ts
                cur = ts.get_task(tid) or {}
                rv = cur.get("review") if isinstance(cur.get("review"), dict) else {}
                if rv.get("status") != "failed":
                    msg = str(res.get("speak") or res.get("message")
                              or "独立复核失败")[:300]
                    ts.set_meta(tid, "review", {
                        "id": res.get("review_id") or rv.get("id") or "",
                        "status": "failed", "reviewer": agent,
                        "error": msg, "finished_ts": time.time()})
                    ts.add_event(tid, "review", "独立复核失败", msg[:160])
            except Exception:
                pass
    except Exception as e:
        try:
            import task_state as ts
            msg = "独立复核失败:%s" % str(e)[:240]
            rv = (ts.get_task(tid) or {}).get("review") or {}
            if not isinstance(rv, dict) or rv.get("status") != "failed":
                ts.set_meta(tid, "review", {
                    "status": "failed", "reviewer": agent,
                    "error": msg, "finished_ts": time.time()})
                ts.add_event(tid, "review", "独立复核失败", msg[:160])
        except Exception:
            pass
    finally:
        try:
            import task_state as ts
            ts.set_meta(tid, "review_pending", None)
        except Exception:
            pass
        with _review_lock:
            _review_inflight.discard(tid)
        _release_task_op(tid)


def review(payload: dict) -> str:
    """多 Agent 复核 v1: 任务完成后让另一个执行体只读复核当前结果。

    复核会把原任务与当前回复发给另一个执行体，必须 confirm_context 严格为 true；
    同任务正在接力/对比/复核时拒绝并发；不自动修改任务结论。
    """
    try:
        import task_state as ts
        tid = str(payload.get("task_id") or "").strip()
        agent = str(payload.get("agent") or "").strip()
        model_req = str(payload.get("model") or "").strip() or None
        tiers_req = _parse_op_tiers(payload)
        if not tid or not agent:
            return _j(False, message="缺少 task_id 或 agent")
        t = ts.get_task(tid)
        if not t:
            return _j(False, message="任务不存在: %s" % tid)
        if t.get("lifecycle") == ts.LIFECYCLE_CLOSED:
            return _j(False, code="TASK_CLOSED", message="任务已归档，不能发起复核。")
        cur_agent = t.get("active_agent") or t.get("agent") or ""
        if cur_agent and agent == cur_agent:
            return _j(False, code="SAME_AGENT",
                      message="复核需要另一个执行体，不能由原执行体自评。")
        st = t.get("status")
        if st in (ts.RUNNING, ts.DISPATCHING, ts.QUEUED, "pending"):
            return _j(False, code="TASK_RUNNING",
                      message="这一轮还在执行，等它结束后再复核。")
        if st == "paused":
            return _j(False, code="TASK_PAUSED",
                      message="任务已暂停，请先恢复后再复核。")
        if st != ts.DONE:
            return _j(False, code="TASK_NOT_DONE",
                      message="只有已完成的任务可以复核。")
        try:
            import agent_router as _ar_reg
            _reg = (_ar_reg._registry() or {}).get(agent) or {}
            if not _reg or not _reg.get("enabled"):
                return _j(False, code="AGENT_NOT_ENABLED",
                          message="执行体 %s 不存在或未启用，无法复核。" % agent)
        except Exception:
            pass
        if payload.get("confirm_context") is not True:
            return _j(False, code="NEED_CONFIRM",
                      message="复核会把原任务和当前回复发给另一个执行体，请先确认。")
        _pf_ok, _, _pf_meta = _privacy_preflight(
            str(t.get("last_reply") or ""), task_id=tid, agent=agent, op="review"
        )
        if not _pf_ok:
            return _j(False,
                      code=_pf_meta.get("code") or "SECRET_BLOCKED",
                      message=_pf_meta.get("message") or "隐私防火墙已阻止外发",
                      sensitivity=_pf_meta.get("sensitivity") or "secret",
                      rule_hits=_pf_meta.get("rule_hits") or {})
        with _handoff_lock:
            if tid in _handoff_inflight:
                return _j(False, code="HANDOFF_INFLIGHT",
                          message="这个任务正在接力中，等它完成后再复核。")
            with _compare_lock:
                if tid in _compare_inflight:
                    return _j(False, code="COMPARE_INFLIGHT",
                              message="这个任务正在对比中，等它完成后再复核。")
                with _review_lock:
                    if tid in _review_inflight:
                        return _j(False, code="REVIEW_INFLIGHT",
                                  message="这个任务已经在复核中，等它完成。")
                    _review_inflight.add(tid)
        if _acquire_task_op(tid) is None:
            with _review_lock:
                _review_inflight.discard(tid)
            return _op_inflight_result(tid)
        try:
            ts.set_meta(tid, "review_pending", {
                "reviewer": agent, "ts": time.time(),
                "model": model_req or "",
                "tiers": tiers_req or {}})
        except Exception:
            pass
        try:
            threading.Thread(target=_review_worker,
                             args=(tid, agent, model_req, tiers_req),
                             daemon=True, name="review").start()
        except Exception as te:
            with _review_lock:
                _review_inflight.discard(tid)
            try:
                ts.set_meta(tid, "review_pending", None)
            except Exception:
                pass
            _release_task_op(tid)
            return _j(False, message="启动复核线程失败:%s" % str(te)[:120])
        return _j(True, accepted=True, task_id=tid, agent=agent,
                  message="已开始独立复核：%s 只读检查 %s 的结果"
                          % (agent, cur_agent or "当前"))
    except Exception as e:
        return _j(False, message=str(e)[:160])


def _compare_worker(tid: str, agent: str, text: str,
                    include_context: bool = True,
                    model: str | None = None,
                    tiers: dict | None = None) -> None:
    """后台执行对比轮；失败落在任务 compare/error 元数据里，不抛出。"""
    if not _ensure_worker_lock(tid):
        with _compare_lock:
            _compare_inflight.discard(tid)
        return
    try:
        import agent_router as ar
        res = ar.compare_task(tid, agent, text, include_context=include_context,
                              model=model, tiers=tiers)
        if isinstance(res, dict) and res.get("ok") is False:
            try:
                import task_state as ts
                cur = ts.get_task(tid) or {}
                if cur.get("status") not in ("cancelled", "paused"):
                    msg = str(res.get("speak") or res.get("message")
                              or "对比轮失败")[:300]
                    ts.set_meta(tid, "compare", {
                        "id": res.get("compare_group") or "",
                        "status": "failed", "error": msg,
                        "finished_ts": time.time(),
                        "results": res.get("results") or []})
                    ts.add_event(tid, "compare", "对比轮失败", msg[:160])
            except Exception:
                pass
    except Exception as e:
        try:
            import task_state as ts
            cur = ts.get_task(tid) or {}
            if cur.get("status") not in ("cancelled", "paused"):
                msg = "对比轮失败:%s" % str(e)[:240]
                ts.set_status(tid, ts.FAILED, msg)
                try:
                    import agent_errors
                    err = agent_errors.classify(msg)
                    if not err.get("code") or err.get("code") == "UNKNOWN":
                        err = {"code": "COMPARE_FAILED", "category": "flow",
                               "label": "对比轮失败", "hint": msg,
                               "rule": "compare"}
                    ts.set_meta(tid, "error", err)
                except Exception:
                    pass
                ts.set_meta(tid, "compare", {
                    "status": "failed", "error": msg,
                    "finished_ts": time.time()})
                ts.add_event(tid, "compare", "对比轮失败", msg[:160])
        except Exception:
            pass
    finally:
        try:
            import task_state as ts
            ts.set_meta(tid, "compare_pending", None)
        except Exception:
            pass
        with _compare_lock:
            _compare_inflight.discard(tid)
        _release_task_op(tid)


def compare(payload: dict) -> str:
    """B3-05 对比轮 v1: 同一问题串行发给当前执行体与指定执行体。

    安全边界: 只有 payload 显式为 true 的 include_context 才带当前任务上下文，
    且必须 confirm_context 严格为 true；缺省 false（只发显式问题）；
    未归档、非运行中；目标不能是当前执行体；不自动循环。
    """
    try:
        import task_state as ts
        tid = str(payload.get("task_id") or "").strip()
        agent = str(payload.get("agent") or "").strip()
        text = str(payload.get("text") or "").strip()
        model_req = str(payload.get("model") or "").strip() or None
        tiers_req = _parse_op_tiers(payload)
        if not tid or not agent:
            return _j(False, message="缺少 task_id 或 agent")
        t = ts.get_task(tid)
        if not t:
            return _j(False, message="任务不存在: %s" % tid)
        if t.get("lifecycle") == ts.LIFECYCLE_CLOSED:
            return _j(False, code="TASK_CLOSED", message="任务已归档，不能发起对比。")
        cur_agent = t.get("active_agent") or t.get("agent") or ""
        if cur_agent and agent == cur_agent:
            return _j(False, code="SAME_AGENT",
                      message="请选择另一个执行体进行对比。")
        st = t.get("status")
        if st in (ts.RUNNING, ts.DISPATCHING, ts.QUEUED, "pending"):
            return _j(False, code="TASK_RUNNING",
                      message="这一轮还在执行，等它结束后再发起对比。")
        if st == "paused":
            return _j(False, code="TASK_PAUSED",
                      message="任务已暂停，请先恢复后再发起对比。")
        try:
            import agent_router as _ar_reg
            _reg = (_ar_reg._registry() or {}).get(agent) or {}
            if not _reg or not _reg.get("enabled"):
                return _j(False, code="AGENT_NOT_ENABLED",
                          message="执行体 %s 不存在或未启用，无法对比。" % agent)
        except Exception:
            pass
        include_context = payload.get("include_context") is True
        if include_context and payload.get("confirm_context") is not True:
            return _j(False, code="NEED_CONFIRM",
                      message="对比会把当前任务上下文发送给两个执行体，请先确认。")
        if not include_context and not text:
            return _j(False, code="NEED_QUESTION",
                      message="不附带上下文时请先输入要对比的问题。")
        # 对比轮会同时发给主执行体 cur_agent 和目标执行体 agent，两者都必须过 local_only/secret 闸门
        if cur_agent:
            _pf_ok0, _, _pf_meta0 = _privacy_preflight(
                "", task_id=tid, agent=cur_agent, op="compare"
            )
            if not _pf_ok0:
                return _j(False,
                          code=_pf_meta0.get("code") or "SECRET_BLOCKED",
                          message=_pf_meta0.get("message") or "隐私防火墙已阻止外发",
                          sensitivity=_pf_meta0.get("sensitivity") or "secret",
                          rule_hits=_pf_meta0.get("rule_hits") or {})
        _pf_ok, text, _pf_meta = _privacy_preflight(
            text, task_id=tid, agent=agent, op="compare"
        )
        if not _pf_ok:
            return _j(False,
                      code=_pf_meta.get("code") or "SECRET_BLOCKED",
                      message=_pf_meta.get("message") or "隐私防火墙已阻止外发",
                      sensitivity=_pf_meta.get("sensitivity") or "secret",
                      rule_hits=_pf_meta.get("rule_hits") or {})
        with _handoff_lock:
            if tid in _handoff_inflight:
                return _j(False, code="HANDOFF_INFLIGHT",
                          message="这个任务正在接力中，等它完成后再对比。")
            with _compare_lock:
                if tid in _compare_inflight:
                    return _j(False, code="COMPARE_INFLIGHT",
                              message="这个任务已经在对比中，等它完成。")
                with _review_lock:
                    if tid in _review_inflight:
                        return _j(False, code="REVIEW_INFLIGHT",
                                  message="这个任务正在独立复核中，等它完成后再对比。")
                _compare_inflight.add(tid)
        if _acquire_task_op(tid) is None:
            with _compare_lock:
                _compare_inflight.discard(tid)
            return _op_inflight_result(tid)
        try:
            ts.set_meta(tid, "compare_pending", {
                "agents": [cur_agent, agent], "include_context": include_context,
                "model": model_req or "",
                "tiers": tiers_req or {},
                "ts": time.time()})
        except Exception:
            pass
        try:
            threading.Thread(target=_compare_worker,
                             args=(tid, agent, text, include_context, model_req,
                                   tiers_req),
                             daemon=True, name="compare").start()
        except Exception as te:
            with _compare_lock:
                _compare_inflight.discard(tid)
            try:
                ts.set_meta(tid, "compare_pending", None)
            except Exception:
                pass
            _release_task_op(tid)
            return _j(False, message="启动对比线程失败:%s" % str(te)[:120])
        return _j(True, accepted=True, task_id=tid, agent=agent,
                  include_context=include_context,
                  message="已开始对比轮：将串行发给 %s 与 %s" % (cur_agent, agent))
    except Exception as e:
        return _j(False, message=str(e)[:160])


def choose_compare(payload: dict) -> str:
    """采用某个对比轮结果：记录 compare_choice，并把任务 last_reply 设为选中回复。"""
    try:
        import agent_observability as obs
        import task_state as ts
        tid = str(payload.get("task_id") or "").strip()
        agent = str(payload.get("agent") or "").strip()
        try:
            turn = int(payload.get("turn"))
        except Exception:
            turn = 0
        if not tid or not agent or turn < 1:
            return _j(False, message="缺少 task_id/agent/turn")
        t = ts.get_task(tid)
        if not t:
            return _j(False, message="任务不存在: %s" % tid)
        if t.get("lifecycle") == ts.LIFECYCLE_CLOSED:
            return _j(False, code="TASK_CLOSED",
                      message="任务已归档，不能采用对比结果")
        cm = t.get("compare") if isinstance(t.get("compare"), dict) else {}
        if cm.get("status") != "done":
            return _j(False, message="对比轮尚未完成或没有对比结果")
        chosen = None
        for r in reversed(obs._read_all()):
            if (r.get("task_id") == tid and r.get("kind") == "compare"
                    and r.get("agent") == agent
                    and int(r.get("turn") or 0) == turn):
                chosen = r
                break
        if not chosen:
            return _j(False, message="找不到该对比回合")
        reply = str(chosen.get("reply") or "")
        cur_agent = t.get("active_agent") or t.get("agent") or ""
        choice = {"compare_group": chosen.get("compare_group") or cm.get("id") or "",
                  "turn": turn, "agent": agent, "reply": reply[:2000],
                  "same_agent": bool(agent == cur_agent), "ts": time.time()}
        try:
            ts.set_meta(tid, "compare_choice", choice)
            if t.get("status") not in ("cancelled", "paused"):
                ts.set_status(tid, t.get("status") or ts.DONE, reply)
            ts.add_event(tid, "compare", "采用对比结果",
                         "%s · 第 %d 轮" % (agent, turn))
        except Exception:
            pass
        # P1-B 自适应学习闭环：把对比采纳结果写入零正文质量信号（胜者 +win，同轮未选执行体 +loss）
        try:
            import smart_scheduler as _ss
            _ss.record_quality_signal(agent, outcome="win", source="compare")
            _peers = set()
            for _r in (cm.get("results") or []):
                if isinstance(_r, dict) and _r.get("agent"):
                    _peers.add(str(_r["agent"]).strip().lower())
            if cur_agent:
                _peers.add(str(cur_agent).strip().lower())
            _peers.discard(str(agent).strip().lower())
            for _p_ag in _peers:
                _ss.record_quality_signal(_p_ag, outcome="loss", source="compare")
        except Exception:
            pass
        return _j(True, adopted=True, task_id=tid, agent=agent, turn=turn,
                  same_agent=choice["same_agent"],
                  reply_preview=reply[:120],
                  message=("已采用当前执行体的对比结果" if choice["same_agent"]
                           else "已采用该对比结果"))
    except Exception as e:
        return _j(False, message=str(e)[:160])


def close_task(payload: dict) -> str:
    try:
        import task_state as ts
        tid = str(payload.get("task_id") or "").strip()
        if not tid:
            return _j(False, message="缺少 task_id")
        t = ts.get_task(tid)
        if not t:
            return _j(False, message="任务不存在: %s" % tid)
        if t.get("status") in (ts.QUEUED, ts.DISPATCHING, ts.RUNNING, "pending"):
            return _j(False, code="TASK_RUNNING",
                      message="任务正在执行，请先停止再归档。")
        if not ts.close_task(tid):
            return _j(False, message="任务不存在: %s" % tid)
        return _j(True, message="已归档")
    except Exception as e:
        return _j(False, message=str(e)[:160])


def set_task_budget(payload: dict) -> str:
    """设置任务级预算(轮次/积分上限)。"""
    try:
        import task_state as ts
        tid = str(payload.get("task_id") or "").strip()
        if not tid:
            return _j(False, message="缺少 task_id")
        _cur = ts.get_task(tid)
        if not _cur:
            return _j(False, message="任务不存在: %s" % tid)
        if _cur.get("lifecycle") == ts.LIFECYCLE_CLOSED:
            return _j(False, code="TASK_CLOSED",
                      message="任务已归档，不能修改预算。")
        t = ts.set_budget(tid, payload.get("max_turns"),
                          payload.get("max_credits"))
        if not t:
            return _j(False, message="任务不存在: %s" % tid)
        return _j(True, message="预算已保存",
                  budget=t.get("budget") or {})
    except Exception as e:
        return _j(False, message=str(e)[:160])


def _schedule_max_runs(raw_max_runs) -> tuple[int | None, str | None]:
    """校验最多次数；返回 (value, error_message)。"""
    if raw_max_runs in (None, ""):
        return None, None
    if isinstance(raw_max_runs, bool):
        return None, "最多次数必须是 >= 1 的整数"
    try:
        if isinstance(raw_max_runs, float) and not raw_max_runs.is_integer():
            raise ValueError("bad")
        n = int(raw_max_runs)
    except (TypeError, ValueError):
        return None, "最多次数必须是 >= 1 的整数"
    if n < 1:
        return None, "最多次数必须 >= 1"
    if n > 1000:
        return None, "最多次数不能超过 1000"
    return n, None


def set_task_schedule(payload: dict) -> str:
    """设置定时持续任务: 按间隔/每天/工作日/每周几自动续跑, 可选最多次数/指令。

    B4-42: payload.natural_text 支持自然语言（如「每天 09:30 检查构建」），
    无法解析时明确拒绝，不猜测、不设置。默认静默：仍只排队 follow-up。
    """
    try:
        import task_state as ts
        import schedule_text as st
        tid = str(payload.get("task_id") or "").strip()
        if not tid:
            return _j(False, message="缺少 task_id")
        t = ts.get_task(tid)
        if not t:
            return _j(False, message="任务不存在: %s" % tid)
        if t.get("lifecycle") == ts.LIFECYCLE_CLOSED:
            return _j(False, code="TASK_CLOSED",
                      message="任务已归档，不能设置定时续跑。")
        old = t.get("schedule") or {}
        now = time.time()
        natural_raw = str(payload.get("natural_text") or "").strip()
        if natural_raw:
            parsed = st.parse_schedule_text(natural_raw)
            if not parsed.get("ok"):
                return _j(False, message=str(parsed.get("message") or "无法识别定时表达"))
            enabled = bool(payload.get("enabled")) if "enabled" in payload else True
            kind = str(parsed.get("kind") or "interval")
            interval = float(parsed.get("interval_min") or 0)
            time_str = str(parsed.get("time") or "")
            weekday = parsed.get("weekday")
            # 自然语言内“最多 N 次”优先；显式 payload.max_runs 可覆盖
            if payload.get("max_runs") not in (None, ""):
                max_runs, err = _schedule_max_runs(payload.get("max_runs"))
                if err:
                    return _j(False, message=err)
            else:
                max_runs = parsed.get("max_runs")
            parsed_text = str(parsed.get("text") or "").strip()
            if parsed_text and parsed_text != st.DEFAULT_TEXT:
                text = parsed_text[:500]
            else:
                text = str(payload.get("text") or old.get("text")
                           or st.DEFAULT_TEXT).strip()[:500]
            natural_label = str(parsed.get("natural_text") or natural_raw)[:200]
            summary = str(parsed.get("summary") or st.describe_fields(
                kind, time_str, weekday, interval))
        else:
            enabled = bool(payload.get("enabled"))
            explicit_interval = payload.get("interval_min") not in (None, "")
            raw_interval = payload.get("interval_min")
            if not explicit_interval:
                raw_interval = old.get("interval_min") or 0
            if isinstance(raw_interval, bool):
                return _j(False, message="间隔分钟必须是大于 0 的有限数字")
            try:
                interval = float(raw_interval)
            except (TypeError, ValueError):
                return _j(False, message="间隔分钟必须是大于 0 的有限数字")
            if not math.isfinite(interval) or interval < 0 or \
                    (enabled and interval <= 0):
                return _j(False, message="间隔分钟必须是大于 0 的有限数字")
            raw_max_runs = payload.get("max_runs")
            if raw_max_runs in (None, ""):
                raw_max_runs = old.get("max_runs")
            max_runs, err = _schedule_max_runs(raw_max_runs)
            if err:
                return _j(False, message=err)
            old_kind = str(old.get("kind") or "interval")
            if not explicit_interval and old_kind in ("daily", "weekdays", "weekly"):
                kind = old_kind
                time_str = str(old.get("time") or "09:00")
                weekday = old.get("weekday")
                interval = float(old.get("interval_min") or (10080 if kind == "weekly" else 1440))
            else:
                kind = "interval"
                time_str = ""
                weekday = None
            text = str(payload.get("text") or old.get("text")
                       or st.DEFAULT_TEXT).strip()[:500]
            natural_label = str(old.get("natural_text") or "")[:200]
            summary = st.describe_schedule({
                "kind": kind, "time": time_str, "weekday": weekday,
                "interval_min": interval,
            })
        if kind == "weekly":
            try:
                weekday_i = int(weekday)
            except (TypeError, ValueError):
                return _j(False, message="每周计划缺少星期（周一=0 到周日=6）")
            if weekday_i < 0 or weekday_i > 6:
                return _j(False, message="星期必须在 0（周一）到 6（周日）之间")
            weekday = weekday_i
        schedule = {
            "enabled": enabled,
            "kind": kind,
            "interval_min": interval,
            "max_runs": max_runs,
            "text": text,
            "runs": int(old.get("runs") or 0),
            "last_run_ts": float(old.get("last_run_ts") or 0),
            "next_run_ts": 0,
            "updated_ts": now,
        }
        if kind in ("daily", "weekdays", "weekly"):
            schedule["time"] = time_str
        if kind == "weekly":
            schedule["weekday"] = weekday
        if natural_label:
            schedule["natural_text"] = natural_label
        if enabled:
            same_plan = (
                str(old.get("kind") or "interval") == kind
                and old.get("interval_min") == interval
                and (kind == "interval" or (
                    old.get("time") == time_str
                    and (kind != "weekly" or old.get("weekday") == weekday)
                ))
            )
            if (not old.get("enabled") or not same_plan
                    or not old.get("next_run_ts")):
                if kind == "interval":
                    schedule["next_run_ts"] = now + interval * 60
                else:
                    schedule["next_run_ts"] = st.next_run_ts(schedule, now)
            else:
                _next = float(old.get("next_run_ts") or 0)
                if math.isfinite(_next) and _next > 0:
                    schedule["next_run_ts"] = _next
                elif kind == "interval":
                    schedule["next_run_ts"] = now + interval * 60
                else:
                    schedule["next_run_ts"] = st.next_run_ts(schedule, now)
        ts.set_schedule(tid, schedule)
        msg = "定时续跑已启用" if enabled else "定时续跑已暂停"
        if enabled and summary:
            msg = "%s（%s）" % (msg, summary)
        return _j(True, message=msg, schedule=schedule, summary=summary)
    except Exception as e:
        return _j(False, message=str(e)[:160])


def fork_task(payload: dict) -> str:
    """从历史某一轮分叉出新任务, 原任务不受影响。"""
    try:
        import task_state as ts
        import agent_observability as obs
        tid = str(payload.get("task_id") or "").strip()
        src = ts.get_task(tid)
        if not src:
            return _j(False, message="任务不存在: %s" % tid)
        history = obs.task_turns(tid)
        if not history:
            detail = src.get("turns_detail") or []
            if detail:
                history = []
                for i, td in enumerate(detail, 1):
                    history.append({
                        "turn": int(td.get("turn") or i),
                        "prompt": td.get("prompt") or "",
                        "reply": td.get("reply") or "",
                        "agent": src.get("active_agent") or src.get("agent") or "",
                    })
            else:
                history = [{
                    "turn": 1,
                    "prompt": src.get("first_prompt") or src.get("text") or "",
                    "reply": src.get("last_reply") or "",
                    "agent": src.get("agent") or "",
                }]
        raw_turn = payload.get("turn")
        if raw_turn in (None, ""):
            turn = len(history)
        else:
            if isinstance(raw_turn, bool):
                return _j(False, message="分叉轮次必须是正整数")
            try:
                if isinstance(raw_turn, float) and not raw_turn.is_integer():
                    raise ValueError("bad")
                turn = int(raw_turn)
            except (TypeError, ValueError):
                return _j(False, message="分叉轮次必须是正整数")
            if turn <= 0:
                return _j(False, message="分叉轮次必须是正整数")
        if turn > len(history):
            return _j(False, message="分叉轮次超出范围(共 %d 轮)" % len(history))
        upto = history[:turn]
        seed_lines = ["以下是原任务的历史上下文（从第 %d 轮分叉）：" % turn]
        for i, h in enumerate(upto, 1):
            seed_lines.append("第 %d 轮 用户：%s" % (i, (h.get("prompt") or "")[:1500]))
            seed_lines.append("第 %d 轮 助手：%s" % (i, (h.get("reply") or "")[:1500]))
        seed_lines.append(
            "（截至第 %d 轮的最新结果如下，请以最新一轮为准，不要回退使用更早轮次的数值）：\n%s"
            % (turn, (upto[-1].get("reply") or "").strip()[:600])
        )
        seed_full = "\n".join(seed_lines)
        seed = ("...\n" + seed_full[-7996:]) if len(seed_full) > 8000 else seed_full
        agent = src.get("active_agent") or src.get("agent") or ""
        orig = src.get("first_prompt") or src.get("text") or ""
        new_id = "fork-%s-%s-%s" % (
            tid[-8:], time.strftime("%m%d-%H%M%S"), uuid.uuid4().hex[:6])
        ts.create_task(new_id, agent, orig, src.get("model"))
        detail_src = (src.get("turns_detail") or [])
        detail_out = []
        for i, h in enumerate(upto, 1):
            detail_out.append({
                "turn": i,
                "prompt": (h.get("prompt") or "")[:500],
                "reply": (h.get("reply") or "")[:500],
                "seconds": 0,
                "ts": h.get("ts") or time.time(),
            })
        fields = {
            "status": ts.DONE,
            "phase": ts.DONE,
            "turns": turn,
            "turns_detail": detail_out,
            "last_reply": (upto[-1].get("reply") or "")[:2000],
            "forked_from": {"task_id": tid, "turn": turn, "ts": time.time()},
            "seed_context": seed,
            "source": src.get("source") or "console",
        }
        # 分叉是新的任务分支，预算计数从新任务重新开始；不继承原任务已消耗预算
        ts.update_task(new_id, **fields)
        ts.add_event(new_id, "fork", "从第 %d 轮分叉" % turn,
                     "来源任务 %s" % tid)
        return _j(True, new_task_id=new_id, turn=turn,
                  forked_from=tid, message="已从第 %d 轮分叉出新任务" % turn)
    except Exception as e:
        return _j(False, message=str(e)[:160])


# ---------------- D4/A13 redeliver ----------------
def redeliver(payload: dict) -> str:
    try:
        import task_state as ts
        import agent_router as ar
        old_id = str(payload.get("task_id") or "").strip()
        agent = str(payload.get("agent") or "").strip() or None
        t = ts.get_task(old_id)
        if not t:
            return _j(False, message="任务不存在: %s" % old_id)
        text = (t.get("text") or t.get("request")
                or t.get("first_prompt") or "").strip()
        if not text:
            return _j(False, message="原任务无文本, 无法重派")
        agent = agent or t.get("agent")
        new_id = "rd-%s-%s-%s" % (
            old_id.rsplit("-", 1)[-1][:8], time.strftime("%m%d-%H%M%S"),
            uuid.uuid4().hex[:6])
        # beta.4 M3: 重派保留原任务参数（模型/档位/附件/技能/模式）
        _tiers = t.get("tiers") if isinstance(t.get("tiers"), list) else []
        _ct = next((str(x.get("level") or "") for x in _tiers
                    if isinstance(x, dict) and x.get("kind") == "context"), "")
        _tl = next((str(x.get("level") or "") for x in _tiers
                    if isinstance(x, dict) and x.get("kind") == "thinking"), "")
        _mx = next((bool(x.get("on")) for x in _tiers
                    if isinstance(x, dict) and x.get("kind") == "max"), None)
        _att = [str(x) for x in (t.get("attachments") or [])
                if isinstance(x, str) and x]
        if bool(payload.get("drop_tiers")):
            _ct, _tl, _mx = "", "", None
        r = ar.deliver(new_id, text, agent=agent,
                       model_override=(t.get("model") or None),
                       model_explicit=bool(t.get("model_explicit")),
                       effort=(t.get("effort") or None),
                       source=(t.get("source") or "console"),
                       attachments=_att or None,
                       skill=(t.get("skill") or None),
                       mode=(t.get("mode") or None),
                       context_tier=_ct or None,
                       thinking_level=_tl or None,
                       max_mode=_mx,
                       auto_continue=False)
        if not r.get("ok"):
            return _j(False, new_task_id=new_id, agent=agent,
                      status=r.get("status"),
                      message=str(r.get("speak") or "重派任务未成功")[:200])
        return _j(True, new_task_id=new_id, agent=agent,
                  status=r.get("status"), message="已重派")
    except Exception as e:
        return _j(False, message=str(e)[:160])


# ---------------- B3-01 T4 待确认（uncertain）处置 ----------------
def task_uncertain(payload: dict) -> str:
    """对超时后「待确认（可能已完成）」的任务执行用户选择的动作。

    action:
      accept    — 按完成处理（保留已采集的部分正文并落 done）
      recollect — 同会话重新采集（要求执行体复述已有结论，不重做任务）
      retry     — 新任务重试（走既有 redeliver 语义，保留原任务记录）
    """
    try:
        import task_state as ts
        tid = str(payload.get("task_id") or "").strip()
        action = str(payload.get("action") or "").strip()
        t = ts.get_task(tid)
        if not t:
            return _j(False, message="任务不存在: %s" % tid)
        if t.get("lifecycle") == ts.LIFECYCLE_CLOSED:
            return _j(False, code="TASK_CLOSED",
                      message="任务已归档，不能处理待确认结果")
        tr = t.get("turn_result") if isinstance(t.get("turn_result"), dict) else {}
        err = t.get("error") if isinstance(t.get("error"), dict) else {}
        if tr.get("status") != "uncertain" and err.get("code") != "UNCERTAIN":
            return _j(False, message="任务当前没有待确认结果")
        if action == "accept":
            if t.get("status") == "cancelled" or t.get("lifecycle") == ts.LIFECYCLE_CLOSED:
                return _j(False, message="任务已停止或已归档，不能按完成处理")
            if t.get("status") in (ts.RUNNING, ts.DISPATCHING, ts.QUEUED,
                                   "pending", "awaiting_input"):
                return _j(False, message="任务正在执行或等待中，不能按完成处理")
            if tr.get("status") != "uncertain" and err.get("code") != "UNCERTAIN":
                return _j(False, message="任务当前没有待确认结果")
            keep = str(tr.get("keep_partial") or t.get("last_reply") or "")
            ts.set_status(tid, ts.DONE, keep)
            for k, v in (("error", None), ("needs_action", None),
                         ("turn_result", None)):
                try:
                    ts.set_meta(tid, k, v)
                except Exception:
                    pass
            try:
                ts.set_meta(tid, "uncertain_resolved", {
                    "action": "accept", "ts": time.time()})
            except Exception:
                pass
            ts.add_event(tid, "confirm", "已按完成处理", "保留已采集的部分正文")
            try:
                import agent_errors
                agent_errors.record_health(
                    t.get("active_agent") or t.get("agent") or "",
                    True, source="uncertain_accept")
            except Exception:
                pass
            return _j(True, status=ts.DONE, message="已按完成处理")
        if action == "recollect":
            if t.get("status") == "cancelled" or t.get("lifecycle") == ts.LIFECYCLE_CLOSED:
                return _j(False, message="任务已停止或已归档，不能重新采集")
            r = json.loads(follow_up({
                "task_id": tid,
                "text": "请把刚才已经生成的完整结论重新输出一遍。"
                        "只复述已有结论，不要重做任务，也不要调用工具。"}))
            if r.get("ok"):
                try:
                    ts.set_meta(tid, "uncertain_resolved", {
                        "action": "recollect", "ts": time.time()})
                except Exception:
                    pass
                ts.add_event(tid, "continue", "重新采集已提交",
                             "同会话复述已有结论，不重做任务")
            return json.dumps(r, ensure_ascii=False)
        if action == "retry":
            r = json.loads(redeliver({
                "task_id": tid,
                "agent": t.get("active_agent") or t.get("agent") or None}))
            if r.get("ok"):
                try:
                    ts.set_meta(tid, "uncertain_resolved", {
                        "action": "retry", "ts": time.time(),
                        "new_task_id": r.get("new_task_id") or ""})
                except Exception:
                    pass
                ts.add_event(tid, "retry", "已重试为新任务",
                             str(r.get("new_task_id") or ""))
            return json.dumps(r, ensure_ascii=False)
        return _j(False, message="未知动作: %s" % action)
    except Exception as e:
        return _j(False, message=str(e)[:160])


# ---------------- D9 agents start/stop ----------------
_DRIVER_MODS = {"cdp": "cdp_driver", "cb": "codebuddy_driver",
                "trae": "trae_driver",
                "doubao": "doubao_driver",
                "doubaowork": "doubaowork_driver",
                "qwenwork": "qwenwork_gui_driver"}


def _agent_entry(name: str) -> dict | None:
    """内置注册表优先, 再查插件 manifest(module 驱动可启停/探测)。"""
    try:
        reg = json.loads((ROOT / "scripts" / "agent_registry.json")
                         .read_text(encoding="utf-8-sig"))
        agents = reg.get("agents", reg)
        if isinstance(agents, dict) and isinstance(agents.get(name), dict):
            return agents.get(name)
    except Exception:
        pass
    try:
        import agent_plugin
        p = agent_plugin.load_plugins(force=True).get(name)
        return p if isinstance(p, dict) else None
    except Exception:
        return None


def _agent_driver_module(r: dict, name: str = "") -> str:
    if str(name or "").lower() == "workbuddy-ai":
        return "workbuddy_ai_driver"
    drv = str(r.get("driver") or "")
    if drv.startswith("module:"):
        return drv[7:]
    if drv == "generic_cdp":
        return "cdp_generic_driver"
    return _DRIVER_MODS.get(drv, "")


def agent_start(name: str) -> str:
    try:
        import importlib
        r = _agent_entry(name)
        if not r:
            return _j(False, message="未知执行体: %s" % name)
        mod_name = _agent_driver_module(r, name)
        if not mod_name:
            return _j(False, message="驱动 %s 不支持启停" % r.get("driver"))
        mod = importlib.import_module(mod_name)
        if hasattr(mod, "ensure_doubao"):
            state = mod.ensure_doubao()
        elif hasattr(mod, "ensure_qwenwork"):
            state = mod.ensure_qwenwork()
        elif hasattr(mod, "ensure_trae"):
            state = mod.ensure_trae()
        elif hasattr(mod, "ensure_cb"):
            state = mod.ensure_cb()
        elif hasattr(mod, "ensure_wb"):
            state = mod.ensure_wb()
        elif hasattr(mod, "ensure"):
            state = mod.ensure()
        else:
            return _j(False, message="驱动无 ensure 入口")
        try:
            import agent_router
            agent_router.invalidate_overview_cache()
        except Exception:
            pass
        try:
            import recurring
            recurring.clear_checkin_retry(name)
        except Exception:
            pass
        labels = {"workbuddy": "WorkBuddy", "workbuddy-ai": "WorkBuddy AI",
                  "codebuddy": "CodeBuddy",
                  "trae": "Trae CN", "qwenwork": "千问办公", "doubao": "豆包",
                  "doubaowork": "豆包工作",
                  "deepseek-harness": "DeepSeek Harness", "opencode": "OpenCode"}
        label = labels.get(name, name)
        return _j(True, opened=True, state="ready", driver_state=str(state),
                  message="%s 已打开" % label)
    except Exception as e:
        return _j(False, message=str(e)[:160])


def agent_stop(name: str) -> str:
    try:
        import importlib
        r = _agent_entry(name)
        if not r:
            return _j(False, message="未知执行体: %s" % name)
        mod_name = _agent_driver_module(r, name)
        if not mod_name:
            return _j(False, message="驱动 %s 不支持" % r.get("driver"))
        mod = importlib.import_module(mod_name)
        if hasattr(mod, "stop"):
            ok = mod.stop()
            try:
                import agent_router
                agent_router.invalidate_overview_cache()
            except Exception:
                pass
            return _j(True, stopped=bool(ok),
                      message="停止指令已发(%s)" % ("生效" if ok else "无运行回合"))
        return _j(False, message="驱动无 stop 入口")
    except Exception as e:
        return _j(False, message=str(e)[:160])


# summary 下仅在有实际值时附带的可选轻量字段（空值省略；前端均以 v-if / (t.x || []) 守卫）
_SUMMARY_OPT_KEYS = ("tiers", "effort", "mode", "chain_id", "session_title",
                     "budget_blocked", "forked_from", "model_fallback", "size_gate")


def _summary_last_event(evs) -> dict | None:
    le = evs[-1] if isinstance(evs, list) and evs and isinstance(evs[-1], dict) else None
    if not le:
        return None
    return {"kind": le.get("kind") or "",
            "label": str(le.get("label") or "")[:80],
            "ts": le.get("ts") or 0}


def _attention_state_of(status, closed, needs_action) -> str:
    """beta.5 Needs-You 三态：working（进行中）/ needs_you（等你处理）/ done（结束）。"""
    st = str(status or "")
    if closed or st in ("done", "cancelled", "archived"):
        return "done"
    if needs_action or st in ("awaiting_input", "confirm", "failed", "paused"):
        return "needs_you"
    return "working"


def _attention_ask_from_row(t: dict) -> dict:
    """把任务行转成结构化 Ask（供 Needs-You 中心/后续统一决策面板使用）。"""
    code = str(t.get("error_code") or "")
    kind = str(t.get("needs_action_kind") or "")
    if not kind:
        kind = "error" if code else "needs_you"
    actions = []
    acts_src = t.get("error_actions") if isinstance(t.get("error_actions"), list) else []
    if not acts_src and isinstance(t.get("error_action"), dict) and t.get("error_action"):
        acts_src = [t.get("error_action")]
    for a in acts_src:
        if not isinstance(a, dict):
            continue
        aid = str(a.get("action") or a.get("id") or "").strip()
        if not aid:
            continue
        actions.append({
            "id": aid,
            "label": str(a.get("label") or aid)[:60],
            "primary": bool(a.get("primary")),
            "danger": bool(a.get("danger")) or aid in ("reject", "stop", "delete"),
        })
    primary = next((a for a in actions if a.get("primary")), actions[0] if actions else {})
    question = (t.get("needs_action_reason") or t.get("error_hint")
                or t.get("error_label") or "")
    return {
        "id": str(t.get("task_id") or ""),
        "source": "task",
        "kind": kind,
        "question": str(question)[:200],
        "error_code": code or None,
        "allow_text": bool(kind in ("answer", "choice", "uncertain")
                           or t.get("waiting_user")),
        "actions": actions,
        "primary_action": primary,
    }


def _tasks_summary_rows(tasks, chains, task_queue_mod, ts_mod) -> list:
    """beta.4 E7: summary 直接构造轻量行（不再先全量构造 detail 行再 _light 裁剪）。

    保持 M4/M7/M10 契约：last_event / error_action(s) / route_reason / needs_action* /
    turn_result(status,reason,error_code) / schedule(text<=80) / chain 简版 /
    credits_used=None / 各清空占位字段 / model_source / state_rev 等全部保留。
    为满足 E7 500 任务 <=1MB 体积预算，prompt/reply 预览分别截 120/80 字
    （覆盖 summary 消费方 Home 标题 60/正文 70、App 标题 48、attention 标题 100 字）；
    详情模式 tasks_view(summary=False) 字段与截断完全不变。
    """
    import agent_errors as _ae
    now_ts = time.time()   # 本轮共用一个时钟基准，减少逐任务 time.time() 调用与抖动
    lc_closed = getattr(ts_mod, "LIFECYCLE_CLOSED", "closed")
    closed_label = getattr(ts_mod, "LIFECYCLE_OPEN", "open")
    out = []
    for tid, t in (tasks or {}).items():
        if not isinstance(t, dict):
            continue
        meta = t.get("meta") if isinstance(t.get("meta"), dict) else {}
        _err = t.get("error") if isinstance(t.get("error"), dict) else {}
        _err_code = _err.get("code")
        _cid = t.get("chain_id") or ""
        _fp = t.get("fork_pending") if isinstance(t.get("fork_pending"), dict) else None
        _fork = _fp or (meta.get("fork_pending")
                        if isinstance(meta.get("fork_pending"), dict) else None) or {}
        _na = t.get("needs_action") if isinstance(t.get("needs_action"), dict) else {}
        _tr = t.get("turn_result") if isinstance(t.get("turn_result"), dict) \
            else (meta.get("turn_result")
                  if isinstance(meta.get("turn_result"), dict) else {})
        _uncertain = bool(_tr.get("status") == "uncertain" or _err_code == "UNCERTAIN")
        _waiting_user = bool(_tr.get("status") == "waiting_user")
        _need_kind = _na.get("kind") or (
            "uncertain" if _uncertain else
            ("answer" if _waiting_user else
             ("choice" if _fork else
              ("confirm" if _err_code == "CONFIRM_REQUIRED" else
               ("permission" if _err_code == "SEND_FAIL" else
                ("info" if _err_code == "MISSING_INFO" else ""))))))
        _need_reason = (_na.get("reason") or _tr.get("reason")
                        or _fork.get("question") or _err.get("hint") or "")
        _closed = t.get("lifecycle") == lc_closed
        _st = t.get("status") or ""
        _phase = t.get("phase") or ""
        _rr = t.get("route_reason") if isinstance(t.get("route_reason"), dict) else {}
        _route_text = str(_rr.get("text") or "")
        _route_kind = str(_rr.get("kind") or "")
        _is_rl = str(_err_code or "").upper() == "RATE_LIMITED"
        _wait_s = None
        if not _closed:
            if _phase == "waiting_desk" and _st in ("running", "dispatching"):
                _route_text = "排队中：等待另一个执行体释放桌面输入"
                _route_kind = "wait_desktop"
            elif not _route_text and _st in ("pending", "queued", "dispatching"):
                _route_text = "排队中：等待派发"
                _route_kind = "waiting"
            if _is_rl:
                _rl = t.get("rate_limit") if isinstance(t.get("rate_limit"), dict) else {}
                if _rl:
                    try:
                        _ra = _rl.get("retry_after")
                        if _ra is not None:
                            _left = float(_rl.get("ts") or 0) + float(_ra) - now_ts
                            _wait_s = int(round(_left)) if _left > 0 else None
                    except Exception:
                        _wait_s = None
                if _route_text and _wait_s:
                    _route_text = "限流冷却中：约 %d 秒后可重试 %s" % (
                        _wait_s, _agent_label_for_view(t.get("agent") or ""))
                    _route_kind = "rate_limited"
            _err_action = _ae.action_for(_err) if _err_code else {}
            _err_actions = _ae.actions_for(
                _err, retry_after=_wait_s if _is_rl else None) if _err_code else []
            _needs_action = bool(_na) or _st == "awaiting_input" or bool(_need_kind)
        else:
            # 归档任务只读：不暴露待处理动作/继续入口（与详情一致）
            _uncertain = False
            _waiting_user = False
            _need_kind = ""
            _need_reason = ""
            _err_action = {}
            _err_actions = []
            _needs_action = False
        _sch_src = t.get("schedule") if isinstance(t.get("schedule"), dict) else {}
        if _sch_src:
            _sch = dict(_sch_src)
            if "text" in _sch:
                _sch["text"] = str(_sch.get("text") or "")[:80]
        else:
            _sch = {}
        _ch = chains.get(_cid) if (_cid and isinstance(chains, dict)) else None
        _fprompt = str(t.get("first_prompt") or "").strip()
        _lreply = str(t.get("last_reply") or "")
        try:
            _rchars = int(t.get("reply_chars") or len(_lreply))
        except (TypeError, ValueError):
            _rchars = len(_lreply)
        try:
            _turns = int(t.get("turns") or 0)
        except (TypeError, ValueError):
            _turns = 0
        r = {
            "task_id": tid,
            "prompt": _fprompt[:120],
            "reply": _lreply.strip()[:80],
            "reply_chars": _rchars,
            "status": _st,
            "phase": _phase,
            "events": [],
            "last_event": _summary_last_event(t.get("events")),
            "agent": t.get("agent") or "",
            "model": t.get("model") or "",
            "model_source": t.get("model_source") or "",
            "created_ts": t.get("created_ts") or t.get("updated_ts") or 0,
            "ts": t.get("updated_ts") or t.get("created_ts") or 0,
            "fork_pending": bool(_fork),
            "needs_action": _needs_action,
            "needs_action_kind": _need_kind,
            "needs_action_reason": str(_need_reason or "")[:200],
            "attention_state": _attention_state_of(_st, _closed, _needs_action),
            "error_code": _err_code,
            "error_label": _err.get("label") or "",
            "error_hint": _err.get("hint") or "",
            "error_action": _err_action,
            "error_actions": _err_actions,
            "error_wait_s": _wait_s,
            "route_reason": _route_text,
            "route_reason_kind": _route_kind,
            "turn_result": ({
                "status": _tr.get("status"),
                "reason": str(_tr.get("reason") or "")[:120],
                "error_code": _tr.get("error_code"),
            } if _tr else {}),
            "uncertain": _uncertain,
            "waiting_user": _waiting_user,
            "keep_partial": "",
            "compare": None,
            "compare_pending": None,
            "compare_choice": None,
            "review": None,
            "turns": _turns,
            "turns_detail": [],
            "conversation": [],
            "chain": ({
                "chain_id": _ch.get("chain_id") or _cid,
                "title": _ch.get("title") or "",
                "turns": len(_ch.get("members") or []),
                "status": _ch.get("status") or "",
                "program_id": _ch.get("program_id") or "",
            } if isinstance(_ch, dict) else None),
            "unit": None,
            "memory": {},
            "followups_queued": len(t.get("follow_ups_queued") or []),
            "follow_ups": [],
            "lifecycle": t.get("lifecycle") or closed_label,
            "active_agent": t.get("active_agent") or t.get("agent") or "",
            "agent_runs": [],
            "decisions": [],
            "schedule": _sch,
            "credits_used": None,
        }
        for _ok in _SUMMARY_OPT_KEYS:
            _v = t.get(_ok)
            if _v:
                r[_ok] = _v
        _bud = t.get("budget")
        if isinstance(_bud, dict) and _bud:
            r["budget"] = dict(_bud)
        _vu = t.get("version_untested")
        if isinstance(_vu, dict) and _vu:
            r["version_untested"] = _vu
        if _fp:
            _opts = [str(o)[:80] for o in (_fp.get("options") or [])][:6]
            if _opts:
                r["fork_options"] = _opts
        _ra = t.get("reply_artifact") if isinstance(t.get("reply_artifact"), dict) else None
        if _ra and _ra.get("path"):
            r["reply_artifact"] = _ra.get("path")
            r["reply_artifact_turn"] = _ra.get("turn")
        out.append(r)
    if task_queue_mod is not None:
        try:
            for q in task_queue_mod.list_tasks():
                if not isinstance(q, dict):
                    continue
                st = q.get("status") or ""
                if st in ("pending", "confirm"):
                    _is_confirm = (st == "confirm")
                    out.append({
                        "task_id": q.get("id") or "",
                        "prompt": str(q.get("text") or "").strip()[:120],
                        "reply": "", "status": st,
                        "agent": q.get("agent") or "",
                        "model": "", "ts": q.get("ts") or q.get("created_ts") or 0,
                        "fork_pending": False, "error_code": None,
                        "needs_action": _is_confirm,
                        "needs_action_kind": "confirm" if _is_confirm else "",
                        "needs_action_reason": (
                            (q.get("gate_note") or "任务需要你确认后执行")
                            if _is_confirm else ""),
                        "turn_result": {}, "keep_partial": "", "follow_ups": [],
                        "credits_used": None, "events": [], "turns_detail": [],
                        "conversation": [], "decisions": [], "agent_runs": [],
                        "memory": {}, "unit": None, "compare": None,
                        "compare_pending": None, "compare_choice": None,
                        "review": None,
                    })
        except Exception:
            pass
    return out


def tasks_view(summary: bool = False, task_id: str | None = None) -> str:
    """D1: GET /api/tasks 合并视图(console Tasks.vue 契约字段)。
    task_state 为主 + task_queue 确认区合并; fork_pending 从 meta 读。
    summary=True 为列表/首页轻量模式：跳过 sessions 全量扫描与大字段，
    直接构造轻量行（E7）。
    task_id 非空时仅返回该任务（B4-43 单任务轮询，避免 3s 轮询全量扫描/
    返回所有任务；找不到返回 ok=True tasks=[]）。"""
    try:
        import task_state as ts
        try:
            import task_queue
        except Exception:
            task_queue = None
        target_tid = str(task_id or "").strip()[:128]
        # 优先走 task_state 内存快照(自动校验 mtime)，避免浏览器轮询直接打开
        # task_state.json 与原子 os.replace 在 Windows 下产生 WinError 5 竞争。
        if getattr(ts, "STATE_FILE", None) and Path(ts.STATE_FILE).parent == Path(DATA):
            data = ts.load_snapshot()
        else:
            data = json.loads((DATA / "task_state.json").read_text(
                encoding="utf-8-sig", errors="replace")) if (DATA / "task_state.json") \
                .exists() else {}
        tasks = data.get("tasks", {}) if isinstance(data, dict) else {}
        chains = data.get("chains", {}) if isinstance(data, dict) else {}
        _state_rev = 0
        if isinstance(data, dict):
            try:
                _state_rev = max(0, int(data.get("state_rev") or 0))
            except (TypeError, ValueError):
                _state_rev = 0
        if summary:
            out = _tasks_summary_rows(tasks, chains, task_queue, ts)
            if target_tid:
                out = [r for r in out if r.get("task_id") == target_tid]
            return _j(True, tasks=out, state_rev=_state_rev, summary=True)
        # 对话记录(beta.2 Round1): 从 sessions 一次分组读出每单全部轮次,
        # 供任务详情展示「对话流」; 字段均来自本机已有记录, 不新增采集。
        _conv: dict = {}
        _credits_by_tid: dict[str, float] = {}
        try:
            import agent_observability as _obs_conv
            for _r in _obs_conv._read_all():
                _tid0 = str(_r.get("task_id") or "")
                if not _tid0:
                    continue
                if target_tid and _tid0 != target_tid:
                    continue
                _u = _r.get("usage") or {}
                if _u.get("kind") == "credit" and isinstance(_u.get("amount"), (int, float)):
                    _credits_by_tid[_tid0] = _credits_by_tid.get(_tid0, 0.0) + float(_u["amount"])
                _pr = str(_r.get("prompt") or "").strip()
                _rp = str(_r.get("reply") or "").strip()
                if not (_pr or _rp):
                    continue
                _lst = _conv.setdefault(_tid0, [])
                try:
                    _tno = int(_r.get("turn") or (len(_lst) + 1))
                except Exception:
                    _tno = len(_lst) + 1
                _lst.append({
                    "turn": _tno,
                    "prompt": _pr[:1000],
                    "reply": _rp[:4000],
                    "agent": _r.get("agent") or "",
                    "model": _r.get("model") or "",
                    "seconds": _r.get("seconds") or 0,
                    "ts": _r.get("ts") or 0,
                    "kind": _r.get("kind") or "normal",
                    "compare_group": _r.get("compare_group") or "",
                })
            for _lst in _conv.values():
                _lst.sort(key=lambda x: (float(x.get("ts") or 0),
                                         int(x.get("turn") or 0)))
        except Exception:
            _conv = {}
        out = []
        if target_tid:
            _one = tasks.get(target_tid) if isinstance(tasks, dict) else None
            items = [(target_tid, _one)] if isinstance(_one, dict) else []
        else:
            items = tasks.items() if isinstance(tasks, dict) else []
        for tid, t in items:
            if not isinstance(t, dict):
                continue
            meta = t.get("meta") or {}
            _err = t.get("error") if isinstance(t.get("error"), dict) else {}
            _cid = t.get("chain_id") or ""
            _ch = chains.get(_cid) if _cid else None
            _fork = t.get("fork_pending") or meta.get("fork_pending") or {}
            _na = t.get("needs_action") or {}
            _tr = t.get("turn_result") if isinstance(t.get("turn_result"), dict) \
                else (meta.get("turn_result") if isinstance(meta.get("turn_result"), dict)
                      else {})
            _uncertain = bool(_tr.get("status") == "uncertain"
                              or _err.get("code") == "UNCERTAIN")
            _waiting_user = bool(_tr.get("status") == "waiting_user")
            _need_kind = _na.get("kind") or (
                "uncertain" if _uncertain else
                ("answer" if _waiting_user else
                 ("choice" if _fork else
                  ("confirm" if _err.get("code") == "CONFIRM_REQUIRED" else
                   ("permission" if _err.get("code") == "SEND_FAIL" else
                    ("info" if _err.get("code") == "MISSING_INFO" else ""))))))
            _need_reason = (_na.get("reason") or _tr.get("reason")
                            or _fork.get("question")
                            or _err.get("hint") or "")
            _err_action = {}
            if _err.get("code"):
                try:
                    import agent_errors as _ae_tv
                    _err_action = _ae_tv.action_for(_err)
                except Exception:
                    _err_action = {}
            _closed = t.get("lifecycle") == ts.LIFECYCLE_CLOSED
            _rl = t.get("rate_limit") if isinstance(t.get("rate_limit"), dict) else {}
            _is_rl = str(_err.get("code") or "").upper() == "RATE_LIMITED"
            _wait_s = None
            if _rl and _is_rl and not _closed:
                try:
                    _ra = _rl.get("retry_after")
                    if _ra is not None:
                        _left = float(_rl.get("ts") or 0) + float(_ra) - time.time()
                        _wait_s = int(round(_left)) if _left > 0 else None
                except Exception:
                    _wait_s = None
            _err_actions = []
            if not _closed and _err.get("code"):
                try:
                    import agent_errors as _ae_acts
                    _err_actions = _ae_acts.actions_for(
                        _err, retry_after=_wait_s if _is_rl else None)
                except Exception:
                    _err_actions = []
            _rr = t.get("route_reason") if isinstance(t.get("route_reason"), dict) else {}
            _route_text = str(_rr.get("text") or "")
            _route_kind = str(_rr.get("kind") or "")
            if t.get("phase") == "waiting_desk" and not _closed \
                    and t.get("status") in ("running", "dispatching"):
                _route_text = "排队中：等待另一个执行体释放桌面输入"
                _route_kind = "wait_desktop"
            elif not _route_text and not _closed \
                    and t.get("status") in ("pending", "queued", "dispatching"):
                _route_text = "排队中：等待派发"
                _route_kind = "waiting"
            if _route_text and _is_rl and _wait_s and not _closed:
                _route_text = "限流冷却中：约 %d 秒后可重试 %s" % (
                    _wait_s, _agent_label_for_view(t.get("agent") or ""))
                _route_kind = "rate_limited"
            if _closed:
                # 归档任务只读：不再向控制台暴露待处理动作/继续入口（历史与回复保留）
                _uncertain = False
                _waiting_user = False
                _need_kind = ""
                _need_reason = ""
                _err_action = {}
                _err_actions = []
            _needs_action_full = (not _closed) and (
                bool(_na) or t.get("status") == "awaiting_input" or bool(_need_kind))
            _credits_used = round(_credits_by_tid.get(tid, 0.0), 2)
            _evs = t.get("events") if isinstance(t.get("events"), list) else []
            _le = _evs[-1] if _evs and isinstance(_evs[-1], dict) else None
            _pv_meta = (meta.get("privacy") if isinstance(meta.get("privacy"), dict)
                        else (t.get("privacy") if isinstance(t.get("privacy"), dict) else None))
            _reply_text = (t.get("last_reply") or "").strip()
            if _pv_meta and _pv_meta.get("redacted") and _reply_text and "{{" in _reply_text:
                try:
                    import privacy_firewall as _pf_re
                    _reply_text, _ = _pf_re.reidentify(_reply_text, tid)
                except Exception:
                    pass
            out.append({
                "task_id": tid,
                "prompt": (t.get("first_prompt") or "").strip(),
                "reply": _reply_text,
                "privacy": _pv_meta,
                # KI-01(2026-12-20): 超长回复全文工件(摘要仍为 2000 字符)
                "reply_chars": int(t.get("reply_chars") or len(t.get("last_reply") or "")),
                "reply_artifact": ((t.get("reply_artifact") or {}).get("path")
                                   if isinstance(t.get("reply_artifact"), dict) else ""),
                "reply_artifact_turn": ((t.get("reply_artifact") or {}).get("turn")
                                        if isinstance(t.get("reply_artifact"), dict) else None),
                # 2026-12-28 结果工作区：列出所有轮次的全文工件（只暴露元数据）
                "reply_artifacts": [
                    {"turn": int(x.get("turn") or 0),
                     "path": str(x.get("path") or ""),
                     "chars": int(x.get("chars") or 0)}
                    for x in (t.get("reply_artifacts") or [])
                    if isinstance(x, dict) and x.get("path")
                ][-20:],
                "status": t.get("status") or "",
                # 运行态(2026-12-14): 当前阶段 + 过程事件时间线
                "phase": t.get("phase") or "",
                "events": (t.get("events") or [])[-20:],
                # summary 模式清空 events 后仍保留最后一条轻量事件（Home 运行态用）
                "last_event": ({"kind": _le.get("kind") or "",
                                "label": str(_le.get("label") or "")[:80],
                                "ts": _le.get("ts") or 0}
                               if _le else None),
                "agent": t.get("agent") or "",
                "model": t.get("model") or "",
                # 额度耗尽自动降级记录(2026-12-21): {from,to,reason,ts} 或 None
                "model_fallback": t.get("model_fallback") or None,
                # beta.4 M10: 模型来源类型（explicit/auto/auto_fallback），本地可观测
                "model_source": t.get("model_source") or "",
                "mode": t.get("mode") or "",
                "effort": t.get("effort") or "",
                "created_ts": t.get("created_ts") or t.get("updated_ts") or 0,
                "ts": t.get("updated_ts") or t.get("created_ts") or 0,
                "fork_pending": bool(_fork),
                # 需要用户处理(控制台横幅/任务中心「需处理」)
                "needs_action": _needs_action_full,
                "needs_action_kind": _need_kind,
                "needs_action_reason": _need_reason[:200],
                "attention_state": _attention_state_of(
                    t.get("status"), _closed, _needs_action_full),
                "error_code": _err.get("code"),
                # 错误的人话标签/处理指引(登录墙/模型失效/额度不足等)
                "error_label": _err.get("label") or "",
                "error_hint": _err.get("hint") or "",
                # B3-03: 统一错误动作映射 {code, action, label}
                "error_action": _err_action,
                # beta.4 M3: 多动作 + Retry-After 倒计时 + 调度/排队理由 + 诊断
                "error_actions": _err_actions,
                "error_wait_s": _wait_s,
                "route_reason": _route_text,
                "route_reason_kind": _route_kind,
                # beta.3 B3-01 T4: TurnJudge 终态（waiting_user / uncertain）
                "turn_result": _tr,
                "uncertain": _uncertain,
                "waiting_user": _waiting_user,
                "keep_partial": str(_tr.get("keep_partial") or ""),
                # beta.3 B3-05: 对比轮状态/结果（无则 None）
                "compare": (t.get("compare") if isinstance(t.get("compare"), dict)
                            else None),
                "compare_pending": t.get("compare_pending") or None,
                "compare_choice": (t.get("compare_choice")
                                   if isinstance(t.get("compare_choice"), dict)
                                   else None),
                # 多 Agent 复核 v1: 独立复核结果/状态（无则 None）
                "review": (t.get("review") if isinstance(t.get("review"), dict)
                           else None),
                "version_untested": (t.get("version_untested")
                                     if isinstance(t.get("version_untested"), dict)
                                     else None),
                # v2.8 补同步: 多轮历史/链/会话柄/跟进队列(此前未同步)
                "turns": int(t.get("turns") or 0),
                "turns_detail": (t.get("turns_detail") or [])[:20],
                "conversation": (_conv.get(tid) or [])[-20:],
                "chain_id": _cid,
                # 任务链 = 累积任务记忆的骨架(同链多轮/多任务)
                "chain": ({
                    "chain_id": _ch.get("chain_id") or _cid,
                    "title": _ch.get("title") or "",
                    "turns": len(_ch.get("members") or []),
                    "status": _ch.get("status") or "",
                    "program_id": _ch.get("program_id") or "",
                } if isinstance(_ch, dict) else None),
                # 组织层 v1: 任务所属的 Program / WorkUnit(没有 plan 的旧任务为 None)
                "unit": (dict(t["unit"]) if isinstance(t.get("unit"), dict) else None),
                "session_title": t.get("session_title") or "",
                # 项目记忆携带记录(memory.md)
                "memory": t.get("memory") or {},
                "followups_queued": len(t.get("follow_ups_queued") or []),
                "follow_ups": [x.get("text") or "" for x in
                               (t.get("follow_ups_queued") or [])[:5]],
                # 实际生效的产品档位(2026-12-13): 任务卡显示「这单用了哪一档」
                "tiers": t.get("tiers") or [],
                "size_gate": t.get("size_gate") or "",
                # 等待用户处理/继续(2026-12-14): 任务生命周期 + 执行体回合归属
                "lifecycle": t.get("lifecycle") or "open",
                "active_agent": t.get("active_agent") or t.get("agent") or "",
                "agent_runs": [
                    {"agent": r.get("agent") or "",
                     "model": r.get("model") or "",
                     "started_ts": r.get("started_ts") or 0,
                     "ended_ts": r.get("ended_ts") or 0,
                     "outcome": r.get("outcome") or "",
                     "handoff_from": r.get("handoff_from") or ""}
                    for r in (t.get("agent_runs") or [])[-10:]
                    if isinstance(r, dict)],
                # 决策记录(2026-12-14): 这单经历过哪些分叉、各自怎么处置的
                "decisions": (t.get("decisions") or [])[-10:],
                # 等你选择时的候选项(卡上直接列出来, 回复序号即可)
                "fork_options": [str(o)[:80] for o in
                                 ((t.get("fork_pending") or {}).get("options") or [])][:6],
                # 任务级预算 / 定时续跑 / 分叉来源 / 已用积分
                "budget": t.get("budget") or {},
                "budget_blocked": t.get("budget_blocked") or "",
                "schedule": t.get("schedule") or {},
                "forked_from": t.get("forked_from") or None,
                "credits_used": _credits_used,
            })
        # task_queue 确认区(pending/confirm 状态的桥队列任务)
        if task_queue is not None:
            try:
                for q in task_queue.list_tasks():
                    if not isinstance(q, dict):
                        continue
                    st = q.get("status") or ""
                    if st in ("pending", "confirm"):
                        _is_confirm = (st == "confirm")
                        out.append({
                            "task_id": q.get("id") or "",
                            "prompt": (q.get("text") or "").strip(),
                            "reply": "", "status": st,
                            "agent": q.get("agent") or "",
                            "model": "", "ts": q.get("ts") or q.get("created_ts") or 0,
                            "fork_pending": False, "error_code": None,
                            "needs_action": _is_confirm,
                            "needs_action_kind": "confirm" if _is_confirm else "",
                            "needs_action_reason": (
                                (q.get("gate_note") or "任务需要你确认后执行")
                                if _is_confirm else ""),
                        })
            except Exception:
                pass
        return _j(True, tasks=out, state_rev=_state_rev, summary=bool(summary))
    except Exception as e:
        return _j(False, tasks=[], state_rev=0, summary=bool(summary),
                  message=str(e)[:160])


def task_report(task_id: str, fmt: str = "md") -> str:
    """本地生成单任务 Markdown/JSON 报告（不含令牌；路径做基础脱敏）。"""
    try:
        import task_state as ts
        import re as _re
        tid = str(task_id or "").strip()
        if not tid:
            return _j(False, message="缺少 task_id")
        t = ts.get_task(tid)
        if not t:
            return _j(False, message="任务不存在: %s" % tid)
        def _mask(s):
            s = str(s or "")
            return _re.sub(r"[A-Za-z]:\\Users\\[^\\\s]+", "~", s)
        base = Path(ts.STATE_FILE).parent.resolve() / "artifacts"
        full_reply = str(t.get("last_reply") or "")
        try:
            ra = t.get("reply_artifact") or {}
            rel = ra.get("path") if isinstance(ra, dict) else ra
            if rel:
                p = (Path(ts.STATE_FILE).parent / str(rel)).resolve()
                if (p == base or base in p.parents) and p.is_file():
                    full_reply = p.read_text(encoding="utf-8", errors="replace")
        except Exception:
            pass
        steps = []
        try:
            for i, turn in enumerate(t.get("turns_detail") or []):
                if not isinstance(turn, dict):
                    continue
                if turn.get("reply"):
                    steps.append("### Turn %d\n\n%s" % (i + 1, _mask(turn.get("reply"))[:4000]))
        except Exception:
            steps = []
        arts = [x for x in (t.get("reply_artifacts") or []) if isinstance(x, dict) and x.get("path")]
        created = float(t.get("created_ts") or t.get("updated_ts") or 0)
        lines = [
            "# Task Report · %s" % tid,
            "",
            "- Agent: %s" % (t.get("active_agent") or t.get("agent") or ""),
            "- Model: %s" % (t.get("model") or "-"),
            "- Status: %s" % (t.get("status") or ""),
            "- Created: %s" % (time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(created)) if created else "-"),
            "",
            "## Prompt",
            "",
            _mask(t.get("first_prompt") or "")[:4000],
            "",
            "## Result",
            "",
            _mask(full_reply),
        ]
        if t.get("error_code") or t.get("error_label"):
            lines += ["", "## Error", "", "- Code: %s" % (t.get("error_code") or ""),
                      "- Label: %s" % (t.get("error_label") or "")] 
        if steps:
            lines += ["", "## Turns", ""] + steps
        if arts:
            lines += ["", "## Artifacts", ""] + ["- Turn %s: %s (%s chars)" % (
                a.get("turn"), a.get("path"), a.get("chars")) for a in arts]
        report = "\n".join(lines).rstrip() + "\n"
        fmt_norm = str(fmt or "md").lower()
        if fmt_norm == "json":
            payload = {"task_id": tid, "agent": t.get("active_agent") or t.get("agent") or "",
                       "model": t.get("model") or "", "status": t.get("status") or "",
                       "prompt": _mask(t.get("first_prompt") or ""),
                       "reply": _mask(full_reply), "error_code": t.get("error_code"),
                       "artifacts": arts}
            return _j(True, task_id=tid, filename="task-%s.json" % tid,
                      mime="application/json; charset=utf-8",
                      text=json.dumps(payload, ensure_ascii=False, indent=2))
        safe = _re.sub(r"[^A-Za-z0-9._-]+", "_", tid)[:40] or "task"
        if fmt_norm == "html":
            import html as _html

            def _he(v):
                return _html.escape(_mask(v), quote=True)

            created_s = (time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(created))
                         if created else "-")
            turn_items = [x for x in (t.get("turns_detail") or [])
                          if isinstance(x, dict) and x.get("reply")]
            turns_n = t.get("turns")
            if not isinstance(turns_n, int) or turns_n < 0:
                turns_n = len(turn_items)
            h = [
                "<!DOCTYPE html>",
                '<html lang="zh-CN">',
                "<head>",
                '<meta charset="utf-8">',
                '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'">',
                '<meta name="viewport" content="width=device-width, initial-scale=1">',
                "<title>Task Report · %s</title>" % _he(tid),
                "<style>",
                "body{max-width:860px;margin:24px auto;padding:0 16px;color:#1f2328;background:#fff;font:14px/1.6 -apple-system,BlinkMacSystemFont,'Segoe UI','Microsoft YaHei',sans-serif;}",
                "h1{font-size:20px;margin:0 0 10px;}h2{font-size:15px;margin:18px 0 8px;padding-bottom:4px;border-bottom:1px solid #d0d7de;}h3{font-size:13px;margin:12px 0 6px;}",
                ".meta{font-size:12.5px;color:#57606a;}.meta div{margin:2px 0;}",
                ".pre{white-space:pre-wrap;word-break:break-word;margin:0;padding:10px 12px;border:1px solid #d0d7de;border-radius:6px;background:#f6f8fa;font-family:ui-monospace,Consolas,monospace;font-size:12.5px;}",
                ".err{margin-top:6px;padding:8px 10px;border-left:3px solid #cf222e;background:#fff8f8;}",
                "ul{margin:0;padding-left:20px;}li{margin:2px 0;font-size:12.5px;word-break:break-all;}",
                "</style>",
                "</head>",
                "<body>",
                "<h1>Task Report · %s</h1>" % _he(tid),
                '<div class="meta">',
                "<div>Task ID: %s</div>" % _he(tid),
                "<div>Agent: %s</div>" % _he(t.get("active_agent") or t.get("agent") or ""),
                "<div>Model: %s</div>" % _he(t.get("model") or "-"),
                "<div>Status: %s</div>" % _he(t.get("status") or ""),
                "<div>Created: %s</div>" % _he(created_s),
                "<div>Turns: %s</div>" % _he(str(turns_n)),
                "</div>",
                "<h2>Prompt</h2>",
                '<div class="pre">%s</div>' % _he(str(t.get("first_prompt") or "")[:4000]),
                "<h2>Result</h2>",
                '<div class="pre">%s</div>' % _he(full_reply),
            ]
            if t.get("error_code") or t.get("error_label") or t.get("error_hint"):
                h += [
                    "<h2>Error</h2>",
                    '<div class="err">',
                    "<div>Code: %s</div>" % _he(t.get("error_code") or ""),
                    "<div>Label: %s</div>" % _he(t.get("error_label") or ""),
                    "<div>Hint: %s</div>" % _he(t.get("error_hint") or ""),
                    "</div>",
                ]
            if turn_items:
                h.append("<h2>Turns</h2>")
                for i, turn in enumerate(turn_items):
                    h += ["<h3>Turn %d</h3>" % (i + 1),
                          '<div class="pre">%s</div>' % _he(str(turn.get("reply"))[:4000])]
            if arts:
                h.append("<h2>Artifacts</h2><ul>")
                for a in arts:
                    item = "Turn %s: %s (%s chars)" % (
                        a.get("turn"), a.get("path"), a.get("chars"))
                    h.append("<li>%s</li>" % _he(item))
                h.append("</ul>")
            h += ["</body>", "</html>", ""]
            return _j(True, task_id=tid,
                      filename="task-%s-report.html" % safe,
                      mime="text/html; charset=utf-8",
                      text="\n".join(h))
        return _j(True, task_id=tid, filename="task-%s-report.md" % safe,
                  mime="text/markdown; charset=utf-8", text=report)
    except Exception as e:
        return _j(False, message=str(e)[:160])


def task_artifact(task_id: str, turn=None) -> str:
    """KI-01: 读取超长回复落盘的全文工件(只允许 task_state 工件目录下文件)。

    2026-12-28: 支持按 turn 读取历史轮次；不传 turn 仍取最新工件（兼容旧调用）。
    """
    try:
        import task_state as ts
        tid = str(task_id or "").strip()
        if not tid:
            return _j(False, message="缺少 task_id")
        t = ts.get_task(tid)
        if not t:
            return _j(False, message="任务不存在: %s" % tid)
        ra = t.get("reply_artifact") or {}
        if turn not in (None, ""):
            try:
                want = int(turn)
            except (TypeError, ValueError):
                return _j(False, message="turn 参数必须是整数")
            found = None
            for item in (t.get("reply_artifacts") or []):
                if isinstance(item, dict) and item.get("path"):
                    try:
                        if int(item.get("turn") or 0) == want:
                            found = item
                            break
                    except (TypeError, ValueError):
                        continue
            if not found:
                return _j(False, message="该轮没有回复工件")
            ra = found
        if not isinstance(ra, dict) or not ra.get("path"):
            return _j(False, message="该任务没有回复工件(回复未超过摘要上限)")
        base = Path(ts.STATE_FILE).parent.resolve() / "artifacts"
        p = (Path(ts.STATE_FILE).parent / str(ra["path"])).resolve()
        if p != base and base not in p.parents:
            return _j(False, message="工件路径非法")
        if not p.is_file():
            return _j(False, message="工件文件不存在")
        text = p.read_text(encoding="utf-8", errors="replace")
        return _j(True, task_id=tid, turn=ra.get("turn"),
                  path=str(ra["path"]), chars=len(text), text=text)
    except Exception as e:
        return _j(False, message=str(e)[:160])


def programs_view(limit=50) -> str:
    """组织层 v1: Program 概览列表(只读)。"""
    try:
        import org_layer
        return _j(True, programs=org_layer.list_programs(limit))
    except Exception as e:
        return _j(False, programs=[], message=str(e)[:160])


def program_get(program_id: str) -> str:
    """组织层 v1: 单个 Program 详情(单元/证据/事件)。"""
    try:
        import org_layer
        p = org_layer.get_program(str(program_id or "").strip())
        if not p:
            return _j(False, message="program 不存在")
        return _j(True, program=p)
    except Exception as e:
        return _j(False, message=str(e)[:160])


def program_decide(payload: dict) -> str:
    """组织层 v1: L0 人工裁决 —— accept / rework / retry / cancel。"""
    try:
        import org_layer
        return _j(True, program=org_layer.human_decision(
            payload.get("program_id"), payload.get("unit_id"),
            payload.get("decision"), str(payload.get("note") or "")))
    except Exception as e:
        return _j(False, message=str(e)[:160])


def tasks_status() -> str:
    """D1b: POST /api/tasks/status(运行状态页数据源, 兼容旧 dashboard)。"""
    try:
        r = json.loads(tasks_view())
        return _j(True, tasks=r.get("tasks", []))
    except Exception as e:
        return _j(False, tasks=[], message=str(e)[:160])


def stats_brief(days: int = 1, now: float | None = None) -> str:
    """beta.4 M7: 三数字最小统计（成功率 / 平均耗时 / 失败原因 Top1）。

    纯本地按需从 task_state 快照计算：不扫描 sessions、不返回正文/路径/hint。
    口径：窗口按 created_ts；完成率分母只含 done+failed；平均耗时为
    finished 任务 max(0, updated_ts - created_ts) 的均值。
    """
    try:
        import task_state as ts
        try:
            dnum = int(days)
        except (TypeError, ValueError):
            dnum = 1
        dnum = max(1, min(30, dnum))
        now_ts = float(now if now is not None else time.time())
        win_start = now_ts - dnum * 86400.0
        if getattr(ts, "STATE_FILE", None) and Path(ts.STATE_FILE).parent == Path(DATA):
            data = ts.load_snapshot()
        else:
            sf = DATA / "task_state.json"
            data = json.loads(sf.read_text(encoding="utf-8-sig", errors="replace")) \
                if sf.exists() else {}
        tasks = data.get("tasks", {}) if isinstance(data, dict) else {}
        total = done = failed = 0
        dur_sum = 0.0
        dur_n = 0
        fail_counts: dict[str, int] = {}
        fail_labels: dict[str, str] = {}
        for t in tasks.values():
            if not isinstance(t, dict):
                continue
            try:
                created = float(t.get("created_ts") or t.get("updated_ts") or 0)
            except (TypeError, ValueError):
                created = 0.0
            if created < win_start:
                continue
            total += 1
            st = str(t.get("status") or "")
            if st == "done":
                done += 1
            elif st == "failed":
                failed += 1
            else:
                continue
            try:
                updated = float(t.get("updated_ts") or created)
            except (TypeError, ValueError):
                updated = created
            dur_sum += max(0.0, updated - created)
            dur_n += 1
            if st == "failed":
                err = t.get("error") if isinstance(t.get("error"), dict) else {}
                code = str(err.get("code") or "UNKNOWN").strip() or "UNKNOWN"
                fail_counts[code] = fail_counts.get(code, 0) + 1
                if code not in fail_labels:
                    lbl = str(err.get("label") or "").strip()
                    if not lbl:
                        try:
                            import agent_errors as _ae_sb
                            row = (_ae_sb.CODES or {}).get(code)
                            lbl = str(row[1]) if isinstance(row, (tuple, list)) and len(row) > 1 else ""
                        except Exception:
                            lbl = ""
                    fail_labels[code] = lbl or "未分类错误"
        finished = done + failed
        success_rate = round(done * 100.0 / finished, 1) if finished else None
        avg_wait = int(round(dur_sum / dur_n)) if dur_n else None
        failure_top = None
        if fail_counts:
            top_code = sorted(fail_counts.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
            failure_top = {
                "code": top_code,
                "label": fail_labels.get(top_code, "未分类错误"),
                "count": int(fail_counts[top_code]),
            }
        return _j(True, days=dnum, total=total, done=done, failed=failed,
                  finished=finished, success_rate=success_rate,
                  avg_wait_s=avg_wait, failure_top=failure_top,
                  generated_ts=now_ts)
    except Exception as e:
        return _j(False, message=str(e)[:160])


def insights_overview(days: int = 7) -> str:
    """beta.5 增补 #4: 本机趋势 + 失败 Top + 执行体健康/签到概览(只读聚合)。"""
    try:
        import task_state as ts
        try:
            dnum = int(days)
        except (TypeError, ValueError):
            dnum = 7
        dnum = max(1, min(90, dnum))
        now_ts = time.time()
        lt = time.localtime(now_ts)
        midnight = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday,
                                0, 0, 0, 0, 0, -1))
        start_ts = midnight - (dnum - 1) * 86400.0
        def _day(ts_val):
            try:
                return time.strftime("%Y-%m-%d", time.localtime(float(ts_val)))
            except Exception:
                return ""
        series = []
        buckets = {}
        for i in range(dnum):
            key = _day(start_ts + i * 86400.0)
            row = {"date": key[5:], "full_date": key, "total": 0, "done": 0,
                   "failed": 0, "credits": 0.0, "credit_n": 0}
            series.append(row)
            buckets[key] = row
        # 任务快照(与 stats_brief 同口径, 纯本机)
        sf = Path(DATA) / "task_state.json"
        if sf.exists():
            data = json.loads(sf.read_text(encoding="utf-8-sig", errors="replace"))
        elif getattr(ts, "STATE_FILE", None) and Path(ts.STATE_FILE).exists():
            data = json.loads(Path(ts.STATE_FILE).read_text(
                encoding="utf-8-sig", errors="replace"))
        else:
            data = {}
        tasks = data.get("tasks", {}) if isinstance(data, dict) else {}
        total = done = failed = 0
        fail_counts: dict[str, int] = {}
        fail_labels: dict[str, str] = {}
        per_agent: dict[str, dict] = {}
        for t in tasks.values():
            if not isinstance(t, dict):
                continue
            try:
                created = float(t.get("created_ts") or t.get("updated_ts") or 0)
            except (TypeError, ValueError):
                created = 0.0
            if created < start_ts:
                continue
            day = _day(created)
            b = buckets.get(day)
            st = str(t.get("status") or "")
            total += 1
            if b:
                b["total"] += 1
            ag = str(t.get("agent") or t.get("active_agent") or "?")
            pa = per_agent.setdefault(ag, {"tasks": 0, "done": 0, "failed": 0})
            pa["tasks"] += 1
            if st == "done":
                done += 1
                pa["done"] += 1
                if b:
                    b["done"] += 1
            elif st == "failed":
                failed += 1
                pa["failed"] += 1
                if b:
                    b["failed"] += 1
                err = t.get("error") if isinstance(t.get("error"), dict) else {}
                code = str(err.get("code") or "UNKNOWN").strip() or "UNKNOWN"
                fail_counts[code] = fail_counts.get(code, 0) + 1
                if code not in fail_labels:
                    lbl = str(err.get("label") or "").strip()
                    if not lbl:
                        try:
                            import agent_errors as _ae_io
                            rw = (_ae_io.CODES or {}).get(code)
                            lbl = str(rw[1]) if isinstance(rw, (tuple, list)) and len(rw) > 1 else ""
                        except Exception:
                            lbl = ""
                    fail_labels[code] = lbl or "未分类错误"
        # 消耗趋势(agent_observability 会话账本: 仅 usage.credit)
        try:
            import agent_observability as obs
            for r in obs._read_all():
                try:
                    rts = float(r.get("ts") or 0)
                except (TypeError, ValueError):
                    continue
                if rts < start_ts:
                    continue
                u = r.get("usage") or {}
                if u.get("kind") == "credit" and u.get("amount") is not None:
                    b = buckets.get(_day(rts))
                    if b:
                        b["credits"] = round(float(b["credits"]) + float(u.get("amount") or 0), 4)
                        b["credit_n"] += 1
        except Exception:
            pass
        try:
            import agent_observability as obs2
            us = obs2.usage_summary(dnum)
        except Exception:
            us = {"agents": [], "total": 0, "excluded_test": 0}
        usage_by = {str(a.get("agent") or "?"): a for a in (us.get("agents") or [])}
        health = {}
        try:
            import agent_errors as _ae2
            health = _ae2.summary()
        except Exception:
            health = {}
        wd_agents = {}
        try:
            import agent_watchdog as _wd
            wd_agents = (_wd.status().get("agents") or {})
        except Exception:
            wd_agents = {}
        old_fmt = False
        last_chk: dict[str, dict] = {}
        today_key = _day(now_ts)
        ck_total = ck_ok = ck_today = ck_today_ok = 0
        try:
            clog = json.loads((Path(DATA) / "checkin_log.json").read_text(
                encoding="utf-8", errors="replace"))
            if isinstance(clog, list):
                for e in clog:
                    if not isinstance(e, dict) or not e.get("agent"):
                        continue
                    try:
                        ets = float(e.get("ts") or 0)
                    except (TypeError, ValueError):
                        continue
                    if ets < start_ts:
                        continue
                    ck_total += 1
                    if e.get("ok") or e.get("already"):
                        ck_ok += 1
                    if _day(ets) == today_key:
                        ck_today += 1
                        if e.get("ok") or e.get("already"):
                            ck_today_ok += 1
                    prev = last_chk.get(str(e.get("agent")))
                    if not prev or ets >= float(prev.get("ts") or 0):
                        last_chk[str(e.get("agent"))] = e
        except Exception:
            pass
        names = set(per_agent) | set(usage_by) | set(health) | set(wd_agents) | set(last_chk)
        names.discard("?")
        agents_out = []
        for name in names:
            pa = per_agent.get(name) or {"tasks": 0, "done": 0, "failed": 0}
            fin = pa["done"] + pa["failed"]
            h = health.get(name) or {}
            w = wd_agents.get(name) or {}
            ck = last_chk.get(name) or {}
            ck_detail = ck.get("detail") if isinstance(ck.get("detail"), dict) else {}
            ck_row = None
            if ck:
                ck_row = {
                    "ts": ck.get("ts"), "ok": bool(ck.get("ok") or ck.get("already")),
                    "already": bool(ck.get("already")), "via": ck.get("via") or "",
                    "day": _day(ck.get("ts")),
                    "today": _day(ck.get("ts")) == today_key,
                    "note": str(ck_detail.get("note") or ck_detail.get("err")
                                or ck_detail.get("error") or "")[:120],
                }
            agents_out.append({
                "agent": name,
                "tasks": pa["tasks"], "done": pa["done"], "failed": pa["failed"],
                "success_rate": round(pa["done"] * 100.0 / fin, 1) if fin else None,
                "ok_rate": usage_by.get(name, {}).get("ok_rate"),
                "avg_seconds": usage_by.get(name, {}).get("avg_seconds"),
                "credits": usage_by.get(name, {}).get("credit_sum"),
                "credit_measured": bool(usage_by.get(name, {}).get("credit_measured")),
                "health_ok": h.get("ok"),
                "health_code": h.get("code") or "",
                "health_category": h.get("category") or "",
                "watchdog_state": w.get("state") or "",
                "watchdog_detail": str(w.get("detail") or "")[:120],
                "checkin": ck_row,
            })
        agents_out.sort(key=lambda x: (-(x.get("tasks") or 0), str(x.get("agent"))))
        fails = sorted(fail_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:5]
        try:
            import error_i18n as _e18n
            failure_top = [{"code": c, "label": fail_labels.get(c) or c,
                            "label_en": _e18n.label(c, "en", fail_labels.get(c) or c),
                            "count": int(n)} for c, n in fails]
        except Exception:
            failure_top = [{"code": c, "label": fail_labels.get(c) or c,
                            "count": int(n)} for c, n in fails]
        finished = done + failed
        return _j(
            True, days=dnum, generated_ts=now_ts,
            series=series,
            summary={
                "total": total, "done": done, "failed": failed,
                "finished": finished,
                "success_rate": round(done * 100.0 / finished, 1) if finished else None,
                "today": _day(now_ts) and buckets.get(today_key, {}).get("total", 0),
                "today_done": buckets.get(today_key, {}).get("done", 0),
            },
            failure_top=failure_top,
            agents=agents_out,
            checkins={
                "total": ck_total, "ok": ck_ok,
                "today_total": ck_today, "today_ok": ck_today_ok,
                "by_agent": [{"agent": a, "label": "",
                              "checkin": ck_row} for a, ck_row in sorted(last_chk.items())],
            },
        )
    except Exception as e:
        return _j(False, message=str(e)[:160])


def attention_view() -> str:
    """需要用户处理的事项(2026-12-14): 任务分叉/确认/权限失败 + 执行体异常。

    控制台全局横幅、任务中心「需处理」和托盘提醒共用这一个数据源。
    """
    try:
        now = time.time()
        # beta.4 M4/M5: 需处理事项只依赖轻量字段，走 summary 避免每次全量扫描/大字段
        data = json.loads(tasks_view(summary=True))
        all_rows = data.get("tasks", [])
        state_counts = {"working": 0, "needs_you": 0, "done": 0}
        for row in all_rows:
            st = str(row.get("attention_state") or "")
            if st not in state_counts:
                st = "needs_you" if row.get("needs_action") else (
                    "done" if str(row.get("status") or "") in ("done", "cancelled", "archived")
                    else "working")
            state_counts[st] += 1
        tasks = []
        for t in all_rows:
            if not t.get("needs_action"):
                continue
            code = t.get("error_code") or ""
            age = now - float(t.get("ts") or 0)
            # 权限/发送失败可能是旧噪声: 只看最近 2 小时; 明确等人/等确认不设上限
            if code == "SEND_FAIL" and age > 2 * 3600:
                continue
            _acts = t.get("error_actions") if isinstance(t.get("error_actions"), list) else []
            _primary = next((a for a in _acts if isinstance(a, dict) and a.get("primary")),
                            _acts[0] if _acts and isinstance(_acts[0], dict) else {})
            if not _primary and isinstance(t.get("error_action"), dict):
                _primary = t.get("error_action") or {}
            tasks.append({
                "task_id": t.get("task_id") or "",
                "title": (t.get("prompt") or t.get("task_id") or "")[:100],
                "agent": t.get("agent") or "",
                "status": t.get("status") or "",
                "kind": t.get("needs_action_kind") or "",
                "reason": (t.get("needs_action_reason") or "")[:200],
                "error_code": code or None,
                "error_label": t.get("error_label") or "",
                "error_hint": (t.get("error_hint") or "")[:200],
                "error_action": t.get("error_action") or {},
                "error_actions": _acts,
                "primary_action": _primary,
                "uncertain": bool(t.get("uncertain")),
                "waiting_user": bool(t.get("waiting_user")),
                "route_reason": (t.get("route_reason") or "")[:120],
                "attention_state": "needs_you",
                "ask": _attention_ask_from_row({
                    **t,
                    "needs_action_reason": t.get("needs_action_reason") or t.get("error_hint") or "",
                }),
                "ts": t.get("ts") or 0,
                "age_s": round(age, 1),
            })
        tasks.sort(key=lambda x: -(x.get("ts") or 0))
        agents = []
        try:
            import agent_watchdog
            # Needs-You 只收需要用户动作的执行体异常（登录/错误）；not_running/no_cdp
            # 属于待命状态，不算“需要你”，避免把未打开的应用都塞进提醒。
            agents = [a for a in (agent_watchdog.attention() or [])
                      if isinstance(a, dict)
                      and str(a.get("state") or "") in ("login", "error")]
        except Exception:
            agents = []
        needs_n = len(tasks) + len(agents)
        working_n = int(state_counts.get("working") or 0)
        done_n = int(state_counts.get("done") or 0)
        if needs_n:
            headline = "%d 项需要你处理" % needs_n
        elif working_n:
            headline = "%d 项进行中，暂无需要你处理的事项" % working_n
        else:
            headline = "暂无需要你处理的事项"
        digest = {
            "needs_you": needs_n,
            "working": working_n,
            "done": done_n,
            "headline": headline,
            "top": [{
                "task_id": x.get("task_id") or "",
                "title": x.get("title") or "",
                "kind": (x.get("ask") or {}).get("kind") or x.get("kind") or "",
                "reason": (x.get("ask") or {}).get("question") or x.get("reason") or "",
                "primary_action": (x.get("ask") or {}).get("primary_action") or {},
            } for x in tasks[:3]],
        }
        return _j(True, count=needs_n, tasks=tasks, agents=agents,
                  digest=digest, states=state_counts, generated_ts=now)
    except Exception as e:
        return _j(False, count=0, tasks=[], agents=[],
                  message=str(e)[:160])


def agent_ops_overview() -> str:
    """C4 操作员视图数据源(OpenMausBot 联系人卡模式, 2026-12-02)。

    在 agent_router.agents_overview(运行状态)之上补:
      latest_task  最近任务(prompt/状态/回复摘要/时间)
      health       健康账本(agent_errors: ok/错误码/时间)
      checkin      今日签到状态(checkin_log 最新一条)
      models       registry named 模型清单
    """
    try:
        import agent_router as ar
        base = ar.agents_overview()
        agents = base.get("agents", [])

        tasks = {}
        tf = DATA / "task_state.json"
        if tf.exists():
            try:
                d = json.loads(tf.read_text(encoding="utf-8-sig",
                                            errors="replace"))
                for tid, t in (d.get("tasks") or {}).items():
                    if not isinstance(t, dict):
                        continue
                    a = t.get("agent")
                    if not a:
                        continue
                    cur = tasks.get(a)
                    if not cur or (t.get("updated_ts") or 0) > cur.get("ts", 0):
                        tasks[a] = {"ts": t.get("updated_ts") or 0,
                                    "task_id": tid,
                                    "prompt": (t.get("first_prompt") or "")[:80],
                                    "reply": (t.get("last_reply") or "")[:100],
                                    "status": t.get("status") or ""}
            except Exception:
                pass

        health = {}
        hf = DATA / "agent_health.json"
        if hf.exists():
            try:
                health = json.loads(hf.read_text(encoding="utf-8",
                                                 errors="replace"))
            except Exception:
                health = {}

        checkin = {}
        cf = DATA / "checkin_log.json"
        if cf.exists():
            try:
                log = json.loads(cf.read_text(encoding="utf-8",
                                              errors="replace"))
                today = time.strftime("%Y-%m-%d")
                for e in log:
                    day = time.strftime("%Y-%m-%d",
                                        time.localtime(e.get("ts") or 0))
                    if day == today:
                        detail = e.get("detail") if isinstance(
                            e.get("detail"), dict) else {}
                        item = {
                            "ok": bool(e.get("ok")),
                            "already": bool(e.get("already")),
                            "via": e.get("via") or "",
                            "ts": float(e.get("ts") or 0),
                        }
                        # 记录奖励/积分/连续天数, 执行体卡片展示今日签到前后差异
                        for k in ("reward", "credit", "streak"):
                            val = e.get(k) if e.get(k) is not None else detail.get(k)
                            if isinstance(val, (int, float)):
                                item[k] = val
                            elif isinstance(val, str) and val.strip():
                                item[k] = val.strip()[:40]
                        err = detail.get("error") or e.get("error")
                        if err:
                            item["error"] = str(err)[:80]
                        err2 = detail.get("err") or e.get("err")
                        if err2:
                            item["err"] = str(err2)[:80]
                        code = detail.get("code") if detail.get("code") is not None else e.get("code")
                        if code is not None:
                            item["code"] = code
                        note = detail.get("note") or e.get("note")
                        if note:
                            item["note"] = str(note)[:120]
                        checkin[e.get("agent")] = item
            except Exception:
                pass

        try:
            reg = json.loads((ROOT / "scripts" / "agent_registry.json")
                             .read_text(encoding="utf-8-sig"))
            ragents = reg.get("agents", reg)
        except Exception:
            ragents = {}

        try:
            import agent_versions as _av
            _rtmap = (_av.runtime_snapshot(force=False).get("agents") or {})
        except Exception:
            _rtmap = {}
        try:
            import credit_profiles as _cp
        except Exception:
            _cp = None
        for a in agents:
            name = a.get("name")
            if _cp is not None:
                a["credit_profile"] = _cp.profile_for(name)
            a["latest_task"] = tasks.get(name)
            _rtrow = _rtmap.get(name)
            if isinstance(_rtrow, dict):
                a["version"] = str(_rtrow.get("version") or "")
                a["runtime"] = dict(_rtrow)
                if _rtrow.get("compat"):
                    a["compat"] = dict(_rtrow["compat"])
            h = health.get(name)
            if h:
                a["health"] = {"ok": h.get("ok"),
                               "code": (h.get("error") or {}).get("code")
                               if isinstance(h.get("error"), dict) else None,
                               "ts": h.get("ts")}
            c = checkin.get(name)
            if c:
                a["checkin"] = c
            rm = (ragents.get(name) or {}).get("models")
            if isinstance(rm, dict) and rm.get("named"):
                a["models"] = list(rm["named"].values())[:8]
            # 完整模型目录（含豆包工作/DSH/OpenCode 等动态/插件执行体）
            try:
                import model_catalog
                cat = model_catalog.catalog_for(name)
                if cat:
                    a["models"] = [m.get("id") for m in cat if m.get("id")]
                lim = model_catalog.agent_limits(name)
                if lim:
                    a["limits"] = lim
            except Exception:
                pass
        # 统一可用性口径(2026-12-17): 安装/未打开/CLI 可用/未安装/已停用
        try:
            import agent_roster
            rmap = {x["name"]: x for x in (agent_roster.snapshot().get("agents") or [])
                    if isinstance(x, dict) and x.get("name")}
            for a in agents:
                r = rmap.get(a.get("name"))
                if not r:
                    continue
                for k in ("kind", "supported", "catalog_status", "plugin",
                          "installed", "running", "phase", "label"):
                    if k in r:
                        a[k] = r[k]
        except Exception:
            pass
        return _j(True, agents=agents)
    except Exception as e:
        return _j(False, agents=[], message=str(e)[:160])


def agent_tier_run(agent: str, action: str = "read", model: str | None = None,
                   level: str | None = None, on: bool | None = None) -> str:
    """读/切产品档位(2026-12-13)。只对「驱动已实现」的能力开放, 不冒充支持。

    action: read = 读当前档位; context = 切上下文档位; thinking = 切思考强度;
            max = 开/关 Max(仅 Trae)
    切换类动作一律回读验证, 失败如实返回 err; 切高档会提高单轮积分消耗。
    """
    try:
        import agent_adapter
        a = (agent or "").lower()
        ad = agent_adapter.get_adapter(a)
        caps = ad.capabilities()
        ctl = caps.get("tier_controls") or {}
        if not ctl.get("read"):
            return _j(False, message="BotCabin 还不能读写 %s 的产品档位" % a)
        if action == "read":
            r = ad.driver.product_params(model)
            return _j(True, agent=a, action="read", result=r)
        if action == "max":
            if not (ctl.get("switch") or {}).get("max"):
                return _j(False, message="%s 没有可切的 Max 开关" % a)
            if on is None:
                return _j(False, message="max 动作需要 on=true/false")
            r = ad.driver.set_max_mode(bool(on), model)
            return _j(True, agent=a, action="max", result=r)
        if action in ("context", "thinking"):
            if not (ctl.get("switch") or {}).get(action):
                return _j(False, message="%s 不支持切 %s" % (a, action))
            if not level:
                return _j(False, message="%s 动作需要 level(目标档位)" % action)
            fn = ad.driver.select_context_tier if action == "context" \
                else ad.driver.select_thinking_level
            r = fn(level, model)
            return _j(True, agent=a, action=action, result=r)
        return _j(False, message="不认识的动作: %s" % action)
    except Exception as e:
        return _j(False, message=str(e)[:300])


def checkin_run(agent: str) -> str:
    """手动触发单执行体签到(console「签到」按钮, magpie 模式)。

    2026-12-12: 手动签到也要记台账 —— 之前只有定时任务写 checkin_log,
    用户点「签到」成功(或本来就已签)之后, 卡片仍显示上一次的失败。
    """
    def _log(name: str, result: dict) -> None:
        try:
            import recurring
            recurring._log_checkin(name, result)
            if isinstance(result, dict) and result.get("ok"):
                recurring.mark_checkin_done(name)
        except Exception:
            pass
        try:
            import agent_errors as _ae
            ok = bool(isinstance(result, dict) and result.get("ok"))
            err = ((result.get("error") or result.get("err") or result.get("note")
                    or "checkin ok") if isinstance(result, dict) else "checkin ok")
            _ae.record_health(name, ok, str(err), source="checkin")
        except Exception:
            pass

    try:
        if agent == "workbuddy":
            import workbuddy_api
            r = workbuddy_api.checkin()
            _log("workbuddy", r)
            return _j(True, agent="workbuddy", result=r)
        if agent == "doubao":
            import doubao_driver
            r = doubao_driver.checkin()
            _log("doubao", r)
            return _j(True, agent="doubao", result=r)
        if agent == "doubaowork":
            import doubaowork_driver
            r = doubaowork_driver.checkin()
            _log("doubaowork", r)
            return _j(True, agent="doubaowork", result=r)
        if agent == "trae":
            import trae_driver
            r = trae_driver.checkin()
            _log("trae", r)
            return _j(True, agent="trae", result=r)
        return _j(False, message="%s 无签到通道(codebuddy 无签到活动)"
                  % agent)
    except Exception as e:
        return _j(False, message=str(e)[:160])


def checkin_manual_mark(payload: dict) -> str:
    """用户确认已在应用内手动签到（不伪造奖励，只记状态并停止当日重试）。"""
    try:
        agent = str((payload or {}).get("agent") or "").strip().lower()
        import recurring
        r = recurring.manual_checkin_mark(agent)
        return _j(True, agent=agent, result=r)
    except Exception as e:
        return _j(False, message=str(e)[:160])


def template_library_list() -> str:
    """NF-07 统一模板库：只读本地列表与限制。"""
    try:
        import template_library as tl
        return _j(True, items=tl.list_templates(), limits=tl.limits(),
                  schema_version=tl.SCHEMA_VERSION)
    except Exception as e:
        import i18n_messages
        return _j(False, items=[], limits={}, schema_version=1,
                  message=i18n_messages.localize_message(str(e), lang='en'), message_zh=str(e)[:200])

def template_library_save(payload: dict) -> str:
    try:
        import template_library as tl
        item = tl.save_template(payload)
        return _j(True, item=item, items=tl.list_templates())
    except Exception as e:
        import i18n_messages
        return _j(False, message=i18n_messages.localize_message(str(e), lang='en'), message_zh=str(e)[:200])

def template_library_delete(payload: dict) -> str:
    try:
        import template_library as tl
        result = tl.delete_template(str((payload or {}).get("id") or ""))
        return _j(True, deleted=result["id"], items=tl.list_templates())
    except Exception as e:
        import i18n_messages
        return _j(False, message=i18n_messages.localize_message(str(e), lang='en'), message_zh=str(e)[:200])

def template_library_import(payload: dict) -> str:
    try:
        import template_library as tl
        if not isinstance(payload, dict):
            raise ValueError("导入参数必须是对象")
        items = tl.import_templates(payload.get("data"),
                                    overwrite=payload.get("overwrite", False))
        return _j(True, items=items, count=len(items), total=len(tl.list_templates()),
                  schema_version=tl.SCHEMA_VERSION)
    except Exception as e:
        import i18n_messages
        return _j(False, items=[], message=i18n_messages.localize_message(str(e), lang='en'), message_zh=str(e)[:200])

def template_library_export(template_id: str = "") -> str:
    try:
        import template_library as tl
        items = tl.export_templates(str(template_id or "").strip() or None)
        return _j(True, items=items, schema_version=tl.SCHEMA_VERSION)
    except Exception as e:
        import i18n_messages
        return _j(False, items=[], schema_version=1, message=i18n_messages.localize_message(str(e), lang='en'), message_zh=str(e)[:200])

def template_library_render(payload: dict) -> str:
    """NF-07 模板变量渲染预览：只返回渲染结果，不创建或派发任务。"""
    try:
        if not isinstance(payload, dict):
            raise ValueError("渲染参数必须是对象")
        template_id = payload.get("id")
        if not isinstance(template_id, str) or not template_id.strip():
            raise ValueError("缺少模板 ID")
        values = payload.get("values", {})
        if not isinstance(values, dict):
            raise ValueError("变量值必须是对象")
        import template_library as tl
        item = tl.render_template(template_id.strip(), values)
        return _j(True, item=item, rendered=item,
                  goal=item.get("goal", ""), steps=item.get("steps", []),
                  variables_used=item.get("variables_used", []))
    except Exception as e:
        import i18n_messages
        return _j(False, item=None, variables_used=[], message=i18n_messages.localize_message(str(e), lang='en'), message_zh=str(e)[:200])

def recurring_list_json() -> str:
    try:
        import recurring
        return _j(True, items=recurring.list_jobs())
    except Exception as e:
        return _j(False, items=[], message=str(e)[:160])


def recurring_toggle(payload: dict) -> str:
    try:
        jid = str((payload or {}).get("id") or "").strip()
        enabled = bool((payload or {}).get("enabled"))
        import recurring
        item = recurring.set_job_enabled(jid, enabled)
        return _j(True, item=item, items=recurring.list_jobs())
    except Exception as e:
        return _j(False, message=str(e)[:160])


def recurring_save(payload: dict) -> str:
    try:
        import recurring
        item = recurring.save_job(payload or {})
        return _j(True, item=item, items=recurring.list_jobs())
    except Exception as e:
        return _j(False, message=str(e)[:160])


def recurring_delete(payload: dict) -> str:
    try:
        jid = str((payload or {}).get("id") or "").strip()
        import recurring
        res = recurring.delete_job(jid)
        return _j(True, deleted=res.get("id"), items=recurring.list_jobs())
    except Exception as e:
        return _j(False, message=str(e)[:160])


def checkin_prefs_json() -> str:
    """每日自动签到的支持列表与当前开关(引导/执行体页/自动化页共用)。"""
    try:
        import recurring
        return _j(True, items=recurring.checkin_overview(),
                  policy=recurring.get_checkin_policy())
    except Exception as e:
        return _j(False, items=[], policy={}, message=str(e)[:160])


def checkin_prefs_set(payload: dict) -> str:
    """按勾选结果更新每日自动签到开关/修复策略；只接受支持的应用。"""
    if not isinstance(payload, dict):
        return _j(False, message="缺少签到设置")
    items = payload.get("items")
    policy = payload.get("policy")
    if not (isinstance(items, dict) and items) and not isinstance(policy, dict):
        return _j(False, message="缺少签到设置")
    try:
        import recurring
        opts = recurring.checkin_overview()
        if isinstance(items, dict) and items:
            opts = recurring.set_checkin_prefs(items)
        if isinstance(policy, dict):
            recurring.set_checkin_policy(policy)
        return _j(True, message="自动签到设置已保存", items=opts,
                  policy=recurring.get_checkin_policy())
    except Exception as e:
        return _j(False, message=str(e)[:160])


def usage_overview(days: int = 7) -> str:
    """C5 数据源: 近 N 天按执行体聚合(obs.usage_summary)。"""
    try:
        import agent_observability as obs
        per = obs.usage_summary(days)
        return _j(True, days=days, **per)
    except Exception as e:
        return _j(False, agents=[], message=str(e)[:120])


# ---------------- 补齐: 控制面/会话/插件/onboard (API gap audit) ----------------

def tasks_control(payload: dict) -> str:
    """stop/pause/resume 统一控制面。"""
    import agent_router as ar
    op = payload.get("op") or ""
    tid = payload.get("task_id") or ""
    if op == "stop_all":
        try:
            r = ar.stop_all_tasks()
            if not r.get("ok"):
                return _j(False, message=r.get("speak") or "停止没有生效")
            return _j(True, stopped=r.get("stopped") or [],
                      count=r.get("count") or 0,
                      queued_cleared=r.get("queued_cleared") or 0,
                      message=r.get("speak") or "已停止全部任务")
        except Exception as e:
            return _j(False, message=str(e)[:160])
    if not tid or op not in ("stop", "pause", "resume"):
        return _j(False, message="需要 op + task_id")
    try:
        if op == "stop":
            r = ar.stop_task(tid) or {}
            if not r.get("ok"):
                _kw = {"message": (r.get("speak") or "停止失败")[:120]}
                if r.get("code"):
                    _kw["code"] = r["code"]
                return _j(False, **_kw)
            return _j(True, stopped=True,
                      message=(r.get("speak") or "停止指令已发")[:120])
        elif op == "pause":
            r = ar.pause_task(tid) or {}
            if not r.get("ok"):
                _kw = {"message": (r.get("speak") or "暂停失败")[:120]}
                if r.get("code"):
                    _kw["code"] = r["code"]
                return _j(False, **_kw)
            return _j(True, message=(r.get("speak") or "已暂停")[:120])
        else:
            r = ar.resume_task(tid) or {}
            if not r.get("ok"):
                _kw = {"message": (r.get("speak") or "继续失败")[:120]}
                if r.get("code"):
                    _kw["code"] = r["code"]
                return _j(False, **_kw)
            return _j(True, message=(r.get("speak") or "已继续")[:120])
    except Exception as e:
        return _j(False, message=str(e)[:160])


def sessions_list(limit: int = 50) -> str:
    """最近会话列表(Home 页 + Usage 页)。

    v2.11(2026-12-05): 改为**新→旧**返回 —— 此前取 rows[-limit:] 为升序,
    Home 页按"新→旧"假设渲染, 列表首条实为最旧、spark 轴端点颠倒。"""
    import agent_observability as obs
    rows = obs._read_all()
    out = []
    newest = sorted(rows, key=lambda x: x.get("ts") or 0, reverse=True)[:limit]
    for r in newest:
        out.append({"task_id": r.get("task_id"), "agent": r.get("agent"),
                    "ts": r.get("ts"), "ok": r.get("ok"),
                    "reply": (r.get("reply") or "")[:100],
                    "seconds": r.get("seconds")})
    return _j(True, sessions=out, total=len(rows))


def agent_health() -> str:
    """执行体健康账本(GET /api/agent_health)。

    api.js 的 agentHealth 与旧 /dashboard 早有调用, 服务端一直无此路由
    (必 404 → 仪表盘永远"加载失败", 2026-12-05 审查实锤)。"""
    try:
        import agent_errors
        import error_i18n
        rows = agent_errors.summary()
        for row in (rows or {}).values():
            if isinstance(row, dict):
                code = str(row.get("code") or "")
                _c = getattr(agent_errors, "CODES", {}).get(code)
                row["label"] = _c[1] if isinstance(_c, (tuple, list)) and len(_c) > 1 else ""
                row["label_en"] = error_i18n.label(code, "en", row["label"])
                row["hint_en"] = error_i18n.hint(code, "en", "")
        return json.dumps({"ok": True, "agents": rows},
                          ensure_ascii=False)
    except Exception as e:
        return _j(False, message=str(e)[:160])


def install_verify() -> str:
    """安装自检(GET /api/install_verify): 文件/依赖/自启/服务/扫描/快捷方式。"""
    try:
        import verify_install
        checks = verify_install.run_checks(ROOT, wait_s=2.0)
        s = verify_install.summarize(checks)
        return _j(True, summary={"pass": s["pass"], "warn": s["warn"],
                                 "fail": s["fail"]}, checks=checks)
    except Exception as e:
        return _j(False, message=str(e)[:160])


def onboard_report() -> str:
    rp = DATA / "onboard_report.json"
    if rp.exists():
        d = json.loads(rp.read_text(encoding="utf-8"))
        return _j(True, **d)
    return _j(False, message="尚无验收报告")


def plugins_list() -> str:
    try:
        import agent_plugin
        # agent_plugin 没有 installed_plugins(); 插件清单 = plugins_detail()
        # builtin=**内置文件**注册表(非合并表) → 才能算出 builtin_conflict
        # (同名遮蔽告警); 此前传 None 恒 False, 传合并表又会把插件自己判成冲突。
        import agent_router
        try:
            builtin = json.loads(
                agent_router.REGISTRY_FILE.read_text(encoding="utf-8")) or {}
        except Exception:
            builtin = {}
        installed = agent_plugin.plugins_detail(builtin)
        # 首次运行发现(2026-12-05): 扫描缓存里的候选(未接入)一并返回,
        # 前端可"发现 N 个 → 一键导入"。
        avail, scan_ts = [], 0
        try:
            c = json.loads((DATA / "agent_scan_cache.json").read_text(
                encoding="utf-8"))
            scan_ts = c.get("ts") or 0
            names = {p["name"] for p in installed}
            avail = [x for x in (c.get("candidates") or [])
                     if x.get("name") not in names]
        except Exception:
            pass
        return _j(True, plugins=installed, available=avail,
                  scan_ts=scan_ts)
    except Exception as e:
        return _j(False, plugins=[], available=[], message=str(e)[:120])


def plugins_toggle(payload: dict) -> str:
    """插件启用开关(console 插件中心, 2026-12-04 补 POST 路由)。"""
    name = payload.get("name") or ""
    enabled = bool(payload.get("enabled"))
    if not name:
        return _j(False, message="需要 name")
    try:
        import agent_plugin
        r = agent_plugin.set_plugin_enabled(name, enabled)
        return json.dumps(r, ensure_ascii=False)
    except Exception as e:
        return _j(False, message=str(e)[:120])


def discovery_scan(save: bool = True) -> dict:
    """扫描本机已安装 AI 应用, 结果落缓存(首次运行"扫清本机有什么"数据源)。

    返回 {ok, candidates, builtin, found, ts}; 失败返回 ok=False 不抛。
    """
    try:
        import agent_scan
        r = agent_scan.scan_installed()
        cands = r.get("candidates", []) if isinstance(r, dict) else []
        builtin = r.get("builtin", []) if isinstance(r, dict) else []
        out = {"ok": True, "candidates": cands, "builtin": builtin,
               "found": len(cands), "ts": time.time()}
        if save:
            try:
                DATA.mkdir(parents=True, exist_ok=True)
                (DATA / "agent_scan_cache.json").write_text(
                    json.dumps(out, ensure_ascii=False, indent=1),
                    encoding="utf-8")
            except OSError:
                pass
        return out
    except Exception as e:
        return {"ok": False, "candidates": [], "builtin": [], "found": 0,
                "ts": time.time(), "message": str(e)[:160]}


def agent_catalog_json() -> str:
    """本机 Agent 支持表扫描结果(GET /api/agent-catalog)。"""
    try:
        import agent_catalog
        return agent_catalog.catalog_json()
    except Exception as e:
        return _j(False, installed=[], message=str(e)[:160])


def agent_catalog_refresh(payload: dict) -> str:
    """从官网刷新支持表(POST /api/agent-catalog/refresh, 仅元数据)。"""
    try:
        import agent_catalog
        r = agent_catalog.refresh_remote()
        if r.get("ok"):
            try:
                return agent_catalog.catalog_json()
            except Exception:
                pass
        return _j(bool(r.get("ok")), message=r.get("message") or "刷新失败",
                  installed=[], version=r.get("version"))
    except Exception as e:
        return _j(False, installed=[], message=str(e)[:160])


def plugins_scan(payload: dict) -> str:
    """扫描本机 AI 应用(agent_scan 应用发现, console 一键扫描)。

    v0.9.29: 结果写缓存 —— 首次运行/插件中心都能看到"发现哪些应用",
    不再扫完就丢(此前只弹一个数字)。"""
    try:
        extra = payload.get("extra_exes") or None
        if extra:
            import agent_scan
            r = agent_scan.scan_installed(extra)
            cands = r.get("candidates", []) if isinstance(r, dict) else []
            builtin = r.get("builtin", []) if isinstance(r, dict) else []
            out = {"ok": True, "candidates": cands, "builtin": builtin,
                   "found": len(cands), "ts": time.time()}
        else:
            out = discovery_scan(save=True)
        return _j(True, found=out.get("found", 0),
                  candidates=out.get("candidates", []),
                  builtin=out.get("builtin", []),
                  ts=out.get("ts"),
                  message="发现 %d 个候选" % out.get("found", 0))
    except Exception as e:
        return _j(False, found=0, message=str(e)[:120])


def plugins_import(payload: dict) -> str:
    """安装/覆盖插件 manifest。"""
    manifest = payload.get("manifest")
    if not manifest:
        return _j(False, message="需要 manifest")
    try:
        import agent_plugin
        r = agent_plugin.install_manifest(manifest,
                                          allow_overwrite=True)
        return json.dumps(r, ensure_ascii=False)
    except Exception as e:
        return _j(False, message=str(e)[:120])


def plugins_import_batch(payload: dict) -> str:
    """批量导入插件 manifest(api.js pluginImportBatch; 此前无路由 → 404)。"""
    manifests = payload.get("manifests") or []
    if not isinstance(manifests, list) or not manifests:
        return _j(False, message="需要 manifests(非空数组)")
    import agent_plugin
    results = []
    for i, m in enumerate(manifests):
        try:
            r = agent_plugin.install_manifest(m, allow_overwrite=True)
            results.append({"index": i, "ok": bool(r.get("ok")), "result": r})
        except Exception as e:
            results.append({"index": i, "ok": False, "error": str(e)[:160]})
    ok_n = sum(1 for r in results if r["ok"])
    return _j(ok_n > 0, imported=ok_n, total=len(manifests), results=results,
              message="成功 %d / %d" % (ok_n, len(manifests)))



# ---------------- NF-08 / NF-10 项目记忆与本地异常告警 -----------------------
_PM_LIMITS = {
    "per_project": 30,
    "global": 300,
    "title_max": 80,
    "content_max": 600,
}
_PM_BASE_DATA = Path(__file__).resolve().parent.parent / "data"
_PM_BLOCK_CODES = frozenset({
    "LOGIN_WALL", "LOGIN_REQUIRED", "LOGIN_INVALID", "LOGIN_EXPIRED",
    "CREDENTIALS_MISSING", "CREDENTIALS_INVALID", "ACCOUNT_RESTRICTED",
    "TOKEN_EXPIRED", "AUTH_FAILED", "UNAUTHORIZED", "QUOTA_EXHAUSTED",
})


def _pm_key_arg(payload: dict) -> str:
    if not isinstance(payload, dict):
        return ""
    return str(payload.get("project_key") or payload.get("project_root") or "").strip()


def project_memory_list(project_key="") -> str:
    try:
        import project_memory_store as pms
        pk = str(project_key or "").strip()
        items = pms.list_memories(pk) if pk else pms.list_memories(None)
        return _j(True, items=items, limits=dict(_PM_LIMITS))
    except Exception:
        return _j(False, items=[], limits=dict(_PM_LIMITS), message="项目记忆读取失败")


def project_memory_save(payload: dict) -> str:
    pk = _pm_key_arg(payload)
    if not pk or len(pk) > 260:
        return _j(False, item=None, items=[], message="project_key 必填且长度不超过 260")
    try:
        import project_memory_store as pms
        item = pms.save_memory(payload)
        return _j(True, item=item, items=pms.list_memories(item.get("project_key")))
    except ValueError as exc:
        msg = str(exc) if str(exc) in ("project_key 不能为空", "project_key 长度不能超过 260", "content 不能为空") else "记忆参数不合法"
        return _j(False, item=None, items=[], message=msg)
    except Exception:
        return _j(False, item=None, items=[], message="项目记忆保存失败")


def project_memory_delete(payload: dict) -> str:
    if not isinstance(payload, dict):
        return _j(False, deleted=False, message="请求体必须是对象")
    try:
        import project_memory_store as pms
        if payload.get("clear_project") is True:
            pk = _pm_key_arg(payload)
            if not pk or len(pk) > 260:
                return _j(False, deleted=0, message="project_key 必填且长度不超过 260")
            return _j(True, deleted=int(pms.clear_project(pk)))
        mid = str(payload.get("id") or payload.get("memory_id") or "").strip()
        if not mid:
            return _j(False, deleted=False, message="缺少记忆 id")
        return _j(True, deleted=bool(pms.delete_memory(mid)))
    except Exception:
        return _j(False, deleted=False, message="项目记忆删除失败")


def project_memory_context(payload: dict) -> str:
    pk = _pm_key_arg(payload)
    if not pk or len(pk) > 260:
        return _j(False, context="", chars=0, message="project_key 必填且长度不超过 260")
    try:
        raw_budget = (payload or {}).get("budget_chars", (payload or {}).get("budget", 1200))
        budget = int(raw_budget)
    except (TypeError, ValueError):
        budget = 1200
    budget = max(0, min(20000, budget))
    try:
        import project_memory_store as pms
        ctx = pms.build_context_block(pk, budget_chars=budget)
        return _j(True, context=ctx, chars=len(ctx))
    except Exception:
        return _j(False, context="", chars=0, message="项目上下文生成失败")


def _pm_safe_code(val) -> str:
    import re as _re
    s = str(val or "UNKNOWN").strip().upper()[:48]
    return s if _re.fullmatch(r"[A-Z0-9_]+", s or "") else "UNKNOWN"


def _pm_resolve_file(name: str, module=None, attr: str | None = None) -> Path:
    data_dir = Path(DATA)
    if data_dir != _PM_BASE_DATA:
        return data_dir / name
    if module is not None and attr:
        val = getattr(module, attr, None)
        if val:
            p = Path(val)
            if p != (_PM_BASE_DATA / name) and p.is_file():
                return p
    return data_dir / name


def _pm_local_json(name: str, module=None, attr: str | None = None):
    p = _pm_resolve_file(name, module, attr)
    try:
        if not p.is_file():
            return None
        return json.loads(p.read_text(encoding="utf-8-sig", errors="replace"))
    except Exception:
        return None


def _pm_checkin_streak_days(rows: list, now_ts: float) -> int:
    """按本地自然日计算当前连续失败天数（已签成功/已签到视为中断失败）。"""
    import datetime as _dt
    today = _dt.date.fromtimestamp(now_ts).toordinal()
    days_map: dict[int, list[bool]] = {}
    for r in rows:
        if not isinstance(r, dict):
            continue
        try:
            ts = float(r.get("ts") or 0)
        except (TypeError, ValueError):
            continue
        if ts <= 0 or ts > now_ts + 3600:
            continue
        d = _dt.date.fromtimestamp(ts).toordinal()
        rec = days_map.setdefault(d, [False, False])
        if r.get("ok") or r.get("already"):
            rec[0] = True
        else:
            rec[1] = True
    # 今天已签成功则连败已中断；今天无记录则允许从昨天往前追溯连续失败。
    if today in days_map and days_map[today][0]:
        return 0
    cur = today if (today in days_map and days_map[today][1] and not days_map[today][0]) else today - 1
    streak = 0
    while cur in days_map and days_map[cur][1] and not days_map[cur][0]:
        streak += 1
        cur -= 1
    return streak


def _evaluate_insights_alerts(health_data, code_counts: dict, total_fail: int,
                              checkin_rows: list, circuit_agents: set,
                              days: int = 7, now_ts: float | None = None) -> list[dict]:
    """纯阈值判定函数：输入仅聚合计数/状态码，输出静态文案告警。"""
    now_ts = float(now_ts if now_ts is not None else time.time())
    alerts: list[dict] = []
    total = max(int(total_fail or 0), sum(int(v) for v in (code_counts or {}).values()))
    # 占比分母以传入失败总数与错误码计数之和的较大者兜底（正常口径两者一致）。
    for code, n in sorted((code_counts or {}).items(), key=lambda kv: (-int(kv[1]), str(kv[0]))):
        cnt = int(n)
        if cnt >= 3 and total > 0 and (cnt / float(total)) >= 0.30:
            alerts.append({
                "code": _pm_safe_code(code),
                "severity": "warn",
                "title": "近窗口内同一错误码集中失败（≥3 次且占比 ≥30%）",
                "count": cnt,
                "action": "打开本地洞察查看失败码分布，按静态处理建议排查后重试。",
            })

    # 按签到执行体分组计算，避免 A 失败、B 成功或不同天被混在一起抵消。
    by_agent: dict[str, list] = {}
    for r in (checkin_rows or []):
        if isinstance(r, dict):
            by_agent.setdefault(str(r.get("agent") or "all"), []).append(r)
    max_streak = 0
    for rows in by_agent.values():
        max_streak = max(max_streak, _pm_checkin_streak_days(rows, now_ts))
    if max_streak >= 2:
        alerts.append({
            "code": "checkin_streak_fail",
            "severity": "warn",
            "title": "签到连续失败已达 2 天以上",
            "count": int(max_streak),
            "action": "检查签到执行体登录状态与定时窗口，再手动重试签到。",
        })

    blocked = set(circuit_agents or set())
    cutoff = now_ts - max(1, min(90, int(days or 7))) * 86400.0
    if isinstance(health_data, dict):
        for agent, ent in health_data.items():
            if not isinstance(ent, dict) or ent.get("ok") is not False:
                continue
            try:
                ts = float(ent.get("ts") or 0)
            except (TypeError, ValueError):
                ts = 0.0
            if ts and ts < cutoff:
                continue
            err = ent.get("error") if isinstance(ent.get("error"), dict) else {}
            code = str(err.get("code") or ent.get("code") or "").upper()
            state = str(ent.get("state") or "").lower()
            if (code in _PM_BLOCK_CODES or "LOGIN" in code or "CREDENTIAL" in code
                    or ent.get("circuit_open") or state in ("circuit_open", "blocked", "login")):
                blocked.add(str(agent))
    if blocked:
        alerts.append({
            "code": "agent_blocked",
            "severity": "error",
            "title": "执行体健康熔断或登录失效，需要处理",
            "count": len(blocked),
            "action": "前往执行体健康页重新登录或等待限流熔断恢复后再派发。",
        })
    return alerts


def insights_alerts(days: int = 7) -> str:
    """GET /api/insights/alerts：纯本地只读聚合计数，绝不返回任务/会话正文或路径。"""
    try:
        try:
            dnum = int(days)
        except (TypeError, ValueError):
            dnum = 7
        dnum = max(1, min(90, dnum))
        now_ts = time.time()
        cutoff = now_ts - dnum * 86400.0

        import agent_errors
        health_data = {}
        try:
            health_data = agent_errors.health() or {}
        except Exception:
            health_data = {}

        code_counts: dict[str, int] = {}
        failed_tasks = 0
        ts_mod = None
        try:
            import task_state as ts_mod
        except Exception:
            ts_mod = None
        task_obj = _pm_local_json("task_state.json", ts_mod, "STATE_FILE")
        tasks = task_obj.get("tasks", {}) if isinstance(task_obj, dict) else {}
        if isinstance(tasks, dict):
            task_iter = tasks.values()
        elif isinstance(tasks, list):
            task_iter = tasks
        else:
            task_iter = []
        for t in task_iter:
            if not isinstance(t, dict):
                continue
            if str(t.get("status") or "") != "failed":
                continue
            try:
                ts = float(t.get("updated_ts") or t.get("created_ts") or 0)
            except (TypeError, ValueError):
                ts = 0.0
            if ts and ts < cutoff:
                continue
            failed_tasks += 1
            err = t.get("error") if isinstance(t.get("error"), dict) else {}
            code = _pm_safe_code(err.get("code") or t.get("error_code"))
            code_counts[code] = code_counts.get(code, 0) + 1

        # task_state 无失败样本时，退到 sessions 的 ok=False 纯计数（不读 prompt/reply）。
        if failed_tasks == 0:
            sess_path = _pm_resolve_file("sessions.jsonl")
            try:
                cp_mod = None
                try:
                    import context_pack as cp_mod
                except Exception:
                    cp_mod = None
                if Path(DATA) == _PM_BASE_DATA and cp_mod is not None and getattr(cp_mod, "SESSIONS", None):
                    cand = Path(cp_mod.SESSIONS)
                    if cand != (_PM_BASE_DATA / "sessions.jsonl") and cand.is_file():
                        sess_path = cand
                if sess_path.is_file():
                    for line in sess_path.read_text(encoding="utf-8", errors="replace").splitlines():
                        if not line.strip():
                            continue
                        try:
                            r = json.loads(line)
                        except Exception:
                            continue
                        if not isinstance(r, dict) or r.get("ok") is not False:
                            continue
                        try:
                            ts = float(r.get("ts") or 0)
                        except (TypeError, ValueError):
                            ts = 0.0
                        if ts and ts < cutoff:
                            continue
                        err = r.get("error") if isinstance(r.get("error"), dict) else {}
                        code = _pm_safe_code(err.get("code") or r.get("error_code"))
                        code_counts[code] = code_counts.get(code, 0) + 1
            except Exception:
                pass

        # 再退到健康账本窗口内失败（便于 health() 直接驱动告警）。
        total_fail = failed_tasks or sum(code_counts.values())
        if total_fail == 0 and isinstance(health_data, dict):
            for ent in health_data.values():
                if not isinstance(ent, dict) or ent.get("ok") is not False:
                    continue
                try:
                    ts = float(ent.get("ts") or 0)
                except (TypeError, ValueError):
                    ts = 0.0
                if ts and ts < cutoff:
                    continue
                err = ent.get("error") if isinstance(ent.get("error"), dict) else {}
                code = _pm_safe_code(err.get("code") or ent.get("code"))
                code_counts[code] = code_counts.get(code, 0) + 1
                total_fail += 1

        ck_obj = None
        try:
            import local_insights as li
            ck_obj = _pm_local_json("checkin_log.json", li, "CHECKIN_FILE")
        except Exception:
            ck_obj = _pm_local_json("checkin_log.json")
        checkin_rows = ck_obj if isinstance(ck_obj, list) else []
        if checkin_rows:
            checkin_rows = [r for r in checkin_rows if isinstance(r, dict) and (
                not r.get("ts") or float(r.get("ts") or 0) >= cutoff - 86400.0)]

        circuit_agents = set()
        rc_mod = None
        try:
            import agent_errors as rc_mod
        except Exception:
            rc_mod = None
        rc_obj = _pm_local_json("rate_cooldown.json", rc_mod, "RATE_STATE_FILE")
        if isinstance(rc_obj, dict):
            for k, ent in rc_obj.items():
                if isinstance(ent, dict) and ent.get("circuit_open"):
                    circuit_agents.add(str(ent.get("agent") or k))

        alerts = _evaluate_insights_alerts(
            health_data, code_counts, total_fail, checkin_rows, circuit_agents,
            days=dnum, now_ts=now_ts)
        return _j(True, alerts=alerts)
    except Exception:
        return _j(False, alerts=[], message="本地异常告警聚合失败")


def plan_reassign_step(payload: dict) -> str:
    """POST /api/plans/reassign：只更换步骤执行体，由用户确认后再执行。"""
    if not isinstance(payload, dict):
        return _j(False, message="参数必须是对象")
    plan_id = str(payload.get("plan_id") or "").strip()
    step_id = str(payload.get("step_id") or "").strip()
    agent = str(payload.get("agent") or "").strip()
    if not plan_id or not step_id or not agent:
        return _j(False, message="plan_id、step_id、agent 不能为空")
    try:
        import task_planner
        res = task_planner.reassign_step(
            plan_id, step_id, agent, str(payload.get("note") or ""))
        plan = None
        if hasattr(task_planner, "get_plan"):
            gp = task_planner.get_plan(plan_id)
            if isinstance(gp, dict) and gp.get("ok"):
                plan = gp.get("plan")
        if plan is None:
            plan = res.get("step") or {}
        return _j(True, plan=plan, message="已更换执行体，确认后开始执行")
    except ValueError as e:
        return _j(False, message=str(e)[:200])
    except Exception as e:
        return _j(False, message=str(e)[:200])


# ---------------------------------------------------------------------------
# A2A-02 可选 A2A 远端执行体 Client 包装（仅追加，默认禁用，凭据只走环境变量）
# ---------------------------------------------------------------------------
def _a2a_client_mod():
    import a2a_client
    return a2a_client


def a2a_remotes_list() -> str:
    try:
        return _j(True, items=_a2a_client_mod().list_remotes())
    except Exception as e:
        return _j(False, items=[], message=str(e)[:200])


def a2a_remote_add(payload: dict) -> str:
    if not isinstance(payload, dict):
        return _j(False, message="参数必须是对象")
    try:
        item = _a2a_client_mod().add_remote(payload)
        return _j(True, item=item, remote=item)
    except Exception as e:
        return _j(False, message=str(e)[:200])


def a2a_remote_remove(payload: dict) -> str:
    if not isinstance(payload, dict):
        return _j(False, message="参数必须是对象")
    try:
        rid = str(payload.get("id") or payload.get("remote_id") or "").strip()
        res = _a2a_client_mod().remove_remote(rid)
        return _j(True, removed=rid, result=res)
    except Exception as e:
        return _j(False, message=str(e)[:200])


def a2a_remote_toggle(payload: dict) -> str:
    if not isinstance(payload, dict):
        return _j(False, message="参数必须是对象")
    try:
        rid = str(payload.get("id") or payload.get("remote_id") or "").strip()
        if not rid:
            raise ValueError("id 不能为空")
        item = _a2a_client_mod().set_remote_enabled(rid, bool(payload.get("enabled")))
        return _j(True, item=item, remote=item)
    except Exception as e:
        return _j(False, message=str(e)[:200])


def a2a_remote_send(payload: dict) -> str:
    if not isinstance(payload, dict):
        return _j(False, message="参数必须是对象")
    try:
        rid = str(payload.get("id") or payload.get("remote_id") or "").strip()
        text = payload.get("text")
        ctx = str(payload.get("context_id") or "").strip()
        mod = _a2a_client_mod()
        if ctx:
            res = mod.send_task(rid, text, context_id=ctx)
        else:
            res = mod.send_task(rid, text)
        return _j(bool(res.get("ok", True)),
                  **{k: v for k, v in res.items() if k != "ok"})
    except Exception as e:
        return _j(False, message=str(e)[:200])


# ---------------------------------------------------------------------------
# NF-04 本地项目/工作区包装（仅末尾追加；只读汇总任务快照，不上传路径/内容）
# ---------------------------------------------------------------------------
def _ws_mod():
    import workspaces
    return workspaces


def _ws_local_tasks() -> list:
    try:
        _ws_mod()
        try:
            import task_state
        except ImportError:
            import sys as _sys
            _sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
            import task_state
        rows = task_state.tasks_snapshot()
        return rows if isinstance(rows, list) else []
    except Exception:
        return []


def workspaces_list() -> str:
    try:
        mod = _ws_mod()
        tasks = _ws_local_tasks()
        items = []
        for it in mod.list_workspaces():
            row = dict(it)
            row["summary"] = mod.summarize_workspace(it.get("id"), tasks)
            items.append(row)
        return _j(True, items=items)
    except Exception as e:
        return _j(False, items=[], message=str(e)[:200])


def workspaces_save(payload: dict) -> str:
    if not isinstance(payload, dict):
        return _j(False, message="参数必须是对象")
    try:
        item = _ws_mod().save_workspace(payload)
        return _j(True, item=item)
    except ValueError as e:
        return _j(False, message=str(e)[:200])
    except Exception as e:
        return _j(False, message=str(e)[:200])


def workspaces_delete(payload: dict) -> str:
    if not isinstance(payload, dict):
        return _j(False, message="参数必须是对象")
    try:
        wid = str(payload.get("id") or payload.get("workspace_id") or "").strip()
        _ws_mod().delete_workspace(wid)
        return _j(True, id=wid, deleted=True)
    except ValueError as e:
        return _j(False, deleted=False, message=str(e)[:200])
    except Exception as e:
        return _j(False, deleted=False, message=str(e)[:200])


def workspaces_link(payload: dict) -> str:
    if not isinstance(payload, dict):
        return _j(False, message="参数必须是对象")
    try:
        tid = str(payload.get("task_id") or "").strip()
        wid = str(payload.get("workspace_id") or "").strip()
        _ws_mod().link_task(tid, wid)
        return _j(True, task_id=tid, workspace_id=wid)
    except ValueError as e:
        return _j(False, message=str(e)[:200])
    except Exception as e:
        return _j(False, message=str(e)[:200])


def workspaces_context(payload: dict) -> str:
    if not isinstance(payload, dict):
        return _j(False, context="", message="参数必须是对象")
    try:
        wid = str(payload.get("id") or payload.get("workspace_id") or "").strip()
        try:
            budget = int(payload.get("budget_chars", 800))
        except (TypeError, ValueError):
            budget = 800
        budget = max(1, min(20000, budget))
        ctx = _ws_mod().context_brief(wid, budget_chars=budget)
        return _j(True, context=ctx, chars=len(ctx))
    except ValueError as e:
        return _j(False, context="", message=str(e)[:200])
    except Exception as e:
        return _j(False, context="", message=str(e)[:200])
