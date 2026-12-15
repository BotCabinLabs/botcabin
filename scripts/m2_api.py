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

import json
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


def _j(ok: bool, **kw) -> str:
    return json.dumps(dict(ok=ok, **kw), ensure_ascii=False)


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
    """五执行体能力快照（2026-12-10，标准适配层）。"""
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
        elif name == "doubao":
            out[name] = {"named": {k.lower(): k for k in _DOUBAO_MODELS},
                         "source": "builtin"}
        else:
            out[name] = {"named": {}, "source": "none"}
    # M-8(2026-12-05): 模型能力目录 —— 每模型 上下文窗口/支持推理档/
    # 计费倍率/免费标记(magpie CN_MODELS schema 对齐, 数据全部实测)
    try:
        import model_catalog
        for name in list(out.keys()) + [a for a in model_catalog.CATALOGS
                                        if a not in out]:
            out[name] = out.get(name, {"named": {}, "source": "none"})
            out[name]["catalog"] = model_catalog.catalog_for(name)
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


# ---------------- D5 logs/tail ----------------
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
        # 入口级安全闸(2026-12-05): 控制台入口在受理前即拒(此前此处无闸,
        # 同一句话语音被拒而控制台直执行); 策略 core=系统级/资金级不可逆操作。
        try:
            import task_executor as _te
            _v, _n = _te.entry_gate(text, "console")
        except Exception:
            _v, _n = "pass", ""
        if _v == "deny":
            return _j(False, message="任务被安全闸拒绝:" + _n)
        tid = _new_task_id()
        # 立即登记(任务中心可见 pending), deliver 会接管状态机
        ts.create_task(tid, agent or "", text, model)
        ts.set_status(tid, "pending")
        ts.set_meta(tid, "source", "console")
        if effort:
            ts.set_meta(tid, "effort", effort)
        if skill:
            ts.set_meta(tid, "skill", skill)
        if mode:
            ts.set_meta(tid, "mode", mode)
        if attachments:
            ts.set_meta(tid, "attachments", attachments)
        # 注意: 这里不写 tiers_requested —— deliver 的 create_task 会重置任务记录,
        # 实际生效的档位由 deliver 写到 meta["tiers"](2026-12-13)
        th = threading.Thread(target=_dispatch_worker,
                              args=(tid, text, agent, model, effort,
                                    attachments, skill, mode),
                              kwargs={"context_tier": context_tier,
                                      "thinking_level": thinking_level,
                                      "max_mode": max_mode},
                              daemon=True)
        th.start()
        return _j(True, task_id=tid, status="pending",
                  agent=agent or "", effort=effort or "auto",
                  model=model or "auto", attachments=attachments,
                  skill=skill or "", mode=mode or "",
                  context_tier=context_tier or "", thinking_level=thinking_level or "",
                  max_mode=max_mode,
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
                     max_mode: bool | None = None) -> None:
    """后台执行派发(与 relay 任务线程同模式; 异常落任务态, 不抛出)。"""
    try:
        import agent_router as ar
        ar.deliver(tid, text, agent=agent, model_override=model, effort=effort,
                   source="console", attachments=attachments, skill=skill,
                   mode=mode, context_tier=context_tier,
                   thinking_level=thinking_level, max_mode=max_mode)
    except Exception as e:
        try:
            import task_state as ts
            ts.set_status(tid, "failed", "执行失败:%s" % str(e)[:140])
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
    for r in rows:
        w.writerow([r.get(c, "") for c in cols])
    return buf.getvalue()


# ---------------- D3 follow_up ----------------
def _continue_preflight(t: dict) -> str:
    """继续历史任务前检查可恢复会话; 返回拒绝原因(空串=可继续)。"""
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
    # WorkBuddy 靠会话标题定向; 标题为空时驱动会拒绝盲发
    if agent == "workbuddy" and not title:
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
        st = t.get("status")
        if st == "paused":
            return _j(False, code="TASK_PAUSED",
                      message="任务已暂停，请先恢复再继续。")
        agent_req = str(payload.get("agent") or "").strip()
        cur_agent = t.get("active_agent") or t.get("agent") or ""
        if agent_req and cur_agent and agent_req != cur_agent:
            return _j(False, code="USE_HANDOFF",
                      message="换执行体请走「接力」：需要确认把任务上下文发送给 %s。"
                              % agent_req)
        # 历史任务(已完成/失败/已停止)继续 = 同一任务追加回合(2026-12-14)
        waiting_turn = st in (ts.RUNNING, ts.DISPATCHING, ts.QUEUED)
        if st in (ts.DONE, ts.FAILED, ts.CANCELLED):
            why = _continue_preflight(t)
            if why:
                return _j(False, code="SESSION_LOST", message=why)
        n = ts.queue_follow_up(tid, text)
        if n is None or (isinstance(n, int) and n < 0):
            return _j(False, message="任务不存在, 无法入跟进队列: %s" % tid)
        if st in (ts.DONE, ts.FAILED, ts.CANCELLED):
            # 不在这里改状态: 续发 worker 现在会扫 done/failed, 等它真正发出时
            # 才由 _mark_waiting 置为执行中。若任务不是该执行体最新一单, 路由会
            # 自动降级为新任务, 原任务保持完成态(历史不被改写)。
            try:
                ts.set_meta(tid, "needs_action", None)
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


def _handoff_worker(tid: str, agent: str, text: str) -> None:
    """后台执行接力; 失败由 handoff_task 自己落到任务状态/错误里。"""
    try:
        import agent_router as ar
        ar.handoff_task(tid, agent, text)
    except Exception as e:
        try:
            import task_state as ts
            ts.set_status(tid, ts.FAILED, "接力失败:%s" % str(e)[:240])
        except Exception:
            pass
    finally:
        with _handoff_lock:
            _handoff_inflight.discard(tid)
        try:
            import task_state as ts
            ts.set_meta(tid, "handoff_pending", None)
        except Exception:
            pass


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
        st = t.get("status")
        if st in (ts.RUNNING, ts.DISPATCHING, ts.QUEUED):
            return _j(False, code="TASK_RUNNING",
                      message="这一轮还在执行，等它结束后再接力（避免两边同时改同一份东西）。")
        if not bool(payload.get("confirm_context")):
            return _j(False, code="NEED_CONFIRM",
                      message="接力会把任务上下文发送给 %s，请先确认。" % agent)
        try:
            import agent_router as ar
            if ar.agent_busy(agent):
                return _j(False, code="BUSY",
                          message="执行器 %s 正在处理上一条任务，请稍后再接力。" % agent)
        except Exception:
            pass
        with _handoff_lock:
            if tid in _handoff_inflight:
                return _j(False, code="HANDOFF_INFLIGHT",
                          message="这个任务已经在接力中，等它开始执行。")
            _handoff_inflight.add(tid)
        try:
            ts.set_meta(tid, "handoff_pending", {"agent": agent, "ts": time.time()})
        except Exception:
            pass
        threading.Thread(target=_handoff_worker, args=(tid, agent, text),
                         daemon=True, name="handoff").start()
        return _j(True, accepted=True, agent=agent,
                  message="已开始接力给 %s" % agent)
    except Exception as e:
        return _j(False, message=str(e)[:160])


def close_task(payload: dict) -> str:
    try:
        import task_state as ts
        tid = str(payload.get("task_id") or "").strip()
        if not tid:
            return _j(False, message="缺少 task_id")
        if not ts.close_task(tid):
            return _j(False, message="任务不存在: %s" % tid)
        return _j(True, message="已归档")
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
        new_id = "rd-%s-%s" % (old_id.rsplit("-", 1)[-1][:8],
                               time.strftime("%m%d-%H%M%S"))
        r = ar.deliver(new_id, text, agent=agent,
                       source=(t.get("source") or "console"))
        return _j(True, new_task_id=new_id, agent=agent,
                  status=r.get("status"), message="已重派")
    except Exception as e:
        return _j(False, message=str(e)[:160])


# ---------------- D9 agents start/stop ----------------
_DRIVER_MODS = {"cdp": "cdp_driver", "cb": "codebuddy_driver",
                "trae": "trae_driver", "qoder": "qoder_driver",
                "doubao": "doubao_driver",
                "qwenwork": "qwenwork_gui_driver"}


def agent_start(name: str) -> str:
    try:
        import importlib
        reg = json.loads((ROOT / "scripts" / "agent_registry.json")
                         .read_text(encoding="utf-8"))
        agents = reg.get("agents", reg)
        r = agents.get(name)
        if not r:
            return _j(False, message="未知执行体: %s" % name)
        mod_name = _DRIVER_MODS.get(r.get("driver", ""))
        if not mod_name:
            return _j(False, message="驱动 %s 不支持启停" % r.get("driver"))
        mod = importlib.import_module(mod_name)
        if hasattr(mod, "ensure_doubao"):
            state = mod.ensure_doubao()
        elif hasattr(mod, "ensure_qwenwork"):
            state = mod.ensure_qwenwork()
        elif hasattr(mod, "ensure_trae"):
            state = mod.ensure_trae()
        elif hasattr(mod, "ensure_qoder"):
            state = mod.ensure_qoder()
        elif hasattr(mod, "ensure_cb"):
            state = mod.ensure_cb()
        elif hasattr(mod, "ensure_wb"):
            state = mod.ensure_wb()
        elif hasattr(mod, "ensure"):
            state = mod.ensure()
        else:
            return _j(False, message="驱动无 ensure 入口")
        return _j(True, state=str(state), message="%s 已就绪" % name)
    except Exception as e:
        return _j(False, message=str(e)[:160])


def agent_stop(name: str) -> str:
    try:
        import importlib
        reg = json.loads((ROOT / "scripts" / "agent_registry.json")
                         .read_text(encoding="utf-8"))
        agents = reg.get("agents", reg)
        r = agents.get(name)
        if not r:
            return _j(False, message="未知执行体: %s" % name)
        mod_name = _DRIVER_MODS.get(r.get("driver", ""))
        if not mod_name:
            return _j(False, message="驱动 %s 不支持" % r.get("driver"))
        mod = importlib.import_module(mod_name)
        if hasattr(mod, "stop"):
            ok = mod.stop()
            return _j(True, stopped=bool(ok),
                      message="停止指令已发(%s)" % ("生效" if ok else "无运行回合"))
        return _j(False, message="驱动无 stop 入口")
    except Exception as e:
        return _j(False, message=str(e)[:160])


def tasks_view() -> str:
    """D1: GET /api/tasks 合并视图(console Tasks.vue 契约字段)。
    task_state 为主 + task_queue 确认区合并; fork_pending 从 meta 读。"""
    try:
        import task_state as ts
        try:
            import task_queue
        except Exception:
            task_queue = None
        data = json.loads((DATA / "task_state.json").read_text(
            encoding="utf-8", errors="replace")) if (DATA / "task_state.json") \
            .exists() else {}
        tasks = data.get("tasks", {}) if isinstance(data, dict) else {}
        chains = data.get("chains", {}) if isinstance(data, dict) else {}
        out = []
        for tid, t in tasks.items():
            if not isinstance(t, dict):
                continue
            meta = t.get("meta") or {}
            _err = t.get("error") if isinstance(t.get("error"), dict) else {}
            _cid = t.get("chain_id") or ""
            _ch = chains.get(_cid) if _cid else None
            _fork = meta.get("fork_pending") or {}
            _na = t.get("needs_action") or {}
            _need_kind = _na.get("kind") or (
                "choice" if _fork else
                ("confirm" if _err.get("code") == "CONFIRM_REQUIRED" else
                 ("permission" if _err.get("code") == "SEND_FAIL" else
                  ("info" if _err.get("code") == "MISSING_INFO" else ""))))
            _need_reason = (_na.get("reason") or _fork.get("question")
                            or _err.get("hint") or "")
            out.append({
                "task_id": tid,
                "prompt": (t.get("first_prompt") or "").strip(),
                "reply": (t.get("last_reply") or "").strip(),
                "status": t.get("status") or "",
                # 运行态(2026-12-14): 当前阶段 + 过程事件时间线
                "phase": t.get("phase") or "",
                "events": (t.get("events") or [])[-20:],
                "agent": t.get("agent") or "",
                "model": t.get("model") or "",
                "effort": t.get("effort") or "",
                "created_ts": t.get("created_ts") or t.get("updated_ts") or 0,
                "ts": t.get("updated_ts") or t.get("created_ts") or 0,
                "fork_pending": bool(meta.get("fork_pending")),
                # 需要用户处理(控制台横幅/任务中心「需处理」)
                "needs_action": bool(_na) or (t.get("status") == "awaiting_input")
                                 or bool(_need_kind),
                "needs_action_kind": _need_kind,
                "needs_action_reason": _need_reason[:200],
                "error_code": _err.get("code"),
                # 错误的人话标签/处理指引(登录墙/模型失效/额度不足等)
                "error_label": _err.get("label") or "",
                "error_hint": _err.get("hint") or "",
                # v2.8 补同步: 多轮历史/链/会话柄/跟进队列(此前未同步)
                "turns": int(t.get("turns") or 0),
                "turns_detail": (t.get("turns_detail") or [])[:20],
                "chain_id": _cid,
                # 任务链 = 累积任务记忆的骨架(同链多轮/多任务)
                "chain": ({
                    "chain_id": _ch.get("chain_id") or _cid,
                    "title": _ch.get("title") or "",
                    "turns": len(_ch.get("members") or []),
                    "status": _ch.get("status") or "",
                } if isinstance(_ch, dict) else None),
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
            })
        # task_queue 确认区(pending/confirm 状态的桥队列任务)
        if task_queue is not None:
            try:
                for q in task_queue.list_tasks():
                    if not isinstance(q, dict):
                        continue
                    st = q.get("status") or ""
                    if st in ("pending", "confirm"):
                        out.append({
                            "task_id": q.get("id") or "",
                            "prompt": (q.get("text") or "").strip(),
                            "reply": "", "status": st,
                            "agent": q.get("agent") or "",
                            "model": "", "ts": q.get("created_ts") or 0,
                            "fork_pending": False, "error_code": None,
                            "needs_action": True,
                            "needs_action_kind": "confirm",
                            "needs_action_reason": q.get("gate_note")
                                                     or "任务需要你确认后执行",
                        })
            except Exception:
                pass
        return _j(True, tasks=out)
    except Exception as e:
        return _j(False, tasks=[], message=str(e)[:160])


def tasks_status() -> str:
    """D1b: POST /api/tasks/status(运行状态页数据源, 兼容旧 dashboard)。"""
    try:
        r = json.loads(tasks_view())
        return _j(True, tasks=r.get("tasks", []))
    except Exception as e:
        return _j(False, tasks=[], message=str(e)[:160])


def attention_view() -> str:
    """需要用户处理的事项(2026-12-14): 任务分叉/确认/权限失败 + 执行体异常。

    控制台全局横幅、任务中心「需处理」和托盘提醒共用这一个数据源。
    """
    try:
        now = time.time()
        data = json.loads(tasks_view())
        tasks = []
        for t in data.get("tasks", []):
            if not t.get("needs_action"):
                continue
            code = t.get("error_code") or ""
            age = now - float(t.get("ts") or 0)
            # 权限/发送失败可能是旧噪声: 只看最近 2 小时; 明确等人/等确认不设上限
            if code == "SEND_FAIL" and age > 2 * 3600:
                continue
            tasks.append({
                "task_id": t.get("task_id") or "",
                "title": (t.get("prompt") or t.get("task_id") or "")[:100],
                "agent": t.get("agent") or "",
                "status": t.get("status") or "",
                "kind": t.get("needs_action_kind") or "",
                "reason": (t.get("needs_action_reason") or "")[:200],
                "error_code": code or None,
                "ts": t.get("ts") or 0,
                "age_s": round(age, 1),
            })
        tasks.sort(key=lambda x: -(x.get("ts") or 0))
        agents = []
        try:
            import agent_watchdog
            agents = agent_watchdog.attention() or []
        except Exception:
            agents = []
        return _j(True, count=len(tasks) + len(agents),
                  tasks=tasks, agents=agents, generated_ts=now)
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
                d = json.loads(tf.read_text(encoding="utf-8",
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
                        checkin[e.get("agent")] = {
                            "ok": e.get("ok"), "already": e.get("already"),
                            "via": e.get("via") or ""}
            except Exception:
                pass

        try:
            reg = json.loads((ROOT / "scripts" / "agent_registry.json")
                             .read_text(encoding="utf-8"))
            ragents = reg.get("agents", reg)
        except Exception:
            ragents = {}

        for a in agents:
            name = a.get("name")
            a["latest_task"] = tasks.get(name)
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
            # 输入上限与实测上下文边界(2026-12-13): 执行体卡片「能发多长」的数据源
            try:
                import model_catalog
                lim = model_catalog.agent_limits(name)
                if lim:
                    a["limits"] = lim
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
        except Exception:
            pass

    try:
        if agent in ("workbuddy", "doubaox"):
            agent = "workbuddy" if agent == "doubaox" else agent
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
        if agent == "trae":
            import trae_driver
            r = trae_driver.checkin()
            _log("trae", r)
            return _j(True, agent="trae", result=r)
        return _j(False, message="%s 无签到通道(qoder/codebuddy 无签到活动)"
                  % agent)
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
    if not tid or op not in ("stop", "pause", "resume"):
        return _j(False, message="需要 op + task_id")
    try:
        if op == "stop":
            r = ar.stop_task(tid)
            return _j(True, stopped=bool(r.get("ok")),
                      message=(r.get("speak") or "停止指令已发")[:120])
        elif op == "pause":
            ar.pause_task(tid)
            return _j(True, message="已暂停")
        else:
            ar.resume_task(tid)
            return _j(True, message="已继续")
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
        return json.dumps({"ok": True, "agents": agent_errors.summary()},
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
