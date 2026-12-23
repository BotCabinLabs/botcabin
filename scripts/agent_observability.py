# -*- coding: utf-8 -*-
"""agent_observability.py —— 执行体会话与用量观测(v1,2026-11-26)。

能力:
  record_session()   每单投递后落一条结构化记录(agent/模型/复杂度/成败/耗时/
                     提问/回答/用量标记),追加写 data/sessions.jsonl;
  list_sessions()    按 agent 过滤的最近会话(含完整问答内容);
  usage_summary()    按 agent/模型聚合: 单量/成功率/平均耗时/免费次数/消耗合计;
  session_detail()   按任务号取单条。

边界(诚实声明):
  - 「会话内容」= 经桥投递的任务文本 + 执行体回复文本(≤8KB),不是应用内
    完整聊天历史(那在各应用自己的库里,需要逐应用适配才能全量读出);
  - 「用量」= 页面可见的消耗标记(豆包「消耗 X.XX/免费」)+模型档位倍率;
    应用账户级余额/额度不在此(需要逐应用读自己的用量页)。
  - 数据只落本机 data/,配置页仅本机可访问(local guard)。
"""
from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SESSIONS_FILE = ROOT / "data" / "sessions.jsonl"
_lock = threading.Lock()

_PROMPT_MAX = 2000
_REPLY_MAX = 8000
# 已知档位倍率(与 router/_MODEL_TIERS 同源认知;近似成本,非账单)
_TIER_MULT = {
    "Hy4 flash": 0.0, "GLM-5.3-Flash": 0.08, "MiniMax-M3.1-Flash": 0.08,
    "DeepSeek-V4.1-Flash": 0.11, "Step-5-Preview": 0.33,
    "DeepSeek-V4-Pro": 0.51, "GLM-5.3": 0.69, "Kimi-K3.1-Pro": 0.97,
}


def parse_cost(reply_text: str, model: str | None = None) -> dict:
    """从回复文本解析用量标记;无标记时回退模型倍率近似。"""
    t = reply_text or ""
    m = re.search(r"\u6d88\u8017\s*([0-9]+(?:\.[0-9]+)?)", t)
    if m:
        return {"kind": "credit", "amount": float(m.group(1)), "free": False}
    if re.search(r"\u514d\u8d39", t):
        return {"kind": "free", "amount": 0.0, "free": True}
    mult = _TIER_MULT.get(model or "", None)
    if mult is not None:
        return {"kind": "tier", "amount": mult, "free": mult == 0.0}
    return {"kind": "unknown", "amount": None, "free": None}


def record_session(task_id: str, agent: str, text: str, result: dict,
                   seconds: float, complexity: str = "", model: str | None = None,
                   title: str = "", turn: int | None = None,
                   kind: str = "", compare_group: str = "") -> dict:
    """投递完成后记录一条会话(问答内容+用量)。失败静默(不影响主流程)。"""
    rec = {
        "ts": time.time(),
        "task_id": task_id,
        "agent": agent,
        "complexity": complexity,
        "model": model,
        "ok": bool(result.get("ok")),
        "seconds": round(seconds, 2),
        "prompt": (text or "")[:_PROMPT_MAX],
        "reply": (result.get("speak") or "")[:_REPLY_MAX],
        "error": (result.get("speak") or "")[:200] if not result.get("ok") else "",
        "usage": parse_cost(result.get("speak") or "", model),
        "title": (title or "")[:120],
    }
    if kind:
        rec["kind"] = kind
    if compare_group:
        rec["compare_group"] = compare_group
    if turn is not None:
        try:
            rec["turn"] = int(turn)
        except Exception:
            pass
    try:
        SESSIONS_FILE.parent.mkdir(parents=True, exist_ok=True)
        with _lock:
            with open(SESSIONS_FILE, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass
    return rec


def _read_all() -> list:
    try:
        out = []
        with open(SESSIONS_FILE, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except Exception:
                    continue
        return out
    except OSError:
        return []


def list_sessions(agent: str | None = None, limit: int = 50,
                  with_content: bool = True) -> list:
    rows = _read_all()
    if agent:
        rows = [r for r in rows if r.get("agent") == agent]
    rows.sort(key=lambda r: r.get("ts", 0), reverse=True)
    rows = rows[: max(1, min(int(limit), 200))]
    if not with_content:
        for r in rows:
            r.pop("prompt", None)
            r.pop("reply", None)
    return rows


def append_turn(task_id: str, prompt: str, reply: str, seconds: float,
                agent: str | None = None, kind: str = "",
                compare_group: str = "") -> dict | None:
    """Run-to-Done 跟进(v1.1.0):向既有任务追加一回合。

    落一条新记录(turn=k+1),沿用**最近一回合**的 agent/model/complexity;
    跨执行体接力后, 最近一回合才是当前执行体(旧实现取第一条, 会把接力后
    的回合记回上一个执行体)。session_detail 取最后一条 = 最新回合。"""
    first = None
    last = None
    turn_no = 1
    for r in _read_all():
        if r.get("task_id") == task_id:
            first = first or r
            last = r
            turn_no = max(turn_no, int(r.get("turn") or 1))
    if not first:
        return None
    base = last or first
    rec = {
        "ts": time.time(),
        "task_id": task_id,
        "agent": agent or base.get("agent"),
        "complexity": base.get("complexity") or "",
        "model": base.get("model"),
        "turn": turn_no + 1,
        "ok": bool(reply),
        "seconds": round(seconds, 2),
        "prompt": (prompt or "")[:_PROMPT_MAX],
        "reply": (reply or "")[:_REPLY_MAX],
        "usage": parse_cost(reply or "", base.get("model")),
    }
    if kind:
        rec["kind"] = kind
    if compare_group:
        rec["compare_group"] = compare_group
    try:
        with _lock:
            with open(SESSIONS_FILE, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass
    return rec


def latest_ok_by_agent() -> dict:
    """每个执行体最近一次成功投递/回合的时间戳(健康账本自愈的证据源, 2026-12-20)。

    测试流量(agent 名命中 _TEST_AGENT_RE)不算证据。
    """
    out: dict = {}
    for r in _read_all():
        if not r.get("ok"):
            continue
        a = str(r.get("agent") or "")
        if not a or _TEST_AGENT_RE.search(a):
            continue
        t = float(r.get("ts") or 0)
        if t > out.get(a, 0.0):
            out[a] = t
    return out


def session_detail(task_id: str) -> dict | None:
    for r in reversed(_read_all()):
        if r.get("task_id") == task_id:
            return r
    return None


def task_turns(task_id: str) -> list:
    """该任务的全部回合(按时间升序; 含 prompt/reply/agent/model/usage)。"""
    rows = [r for r in _read_all() if r.get("task_id") == task_id]
    rows.sort(key=lambda r: (r.get("ts") or 0, r.get("turn") or 0))
    out = []
    for i, r in enumerate(rows, 1):
        out.append({
            "turn": int(r.get("turn") or i),
            "prompt": r.get("prompt") or "",
            "reply": r.get("reply") or "",
            "agent": r.get("agent") or "",
            "model": r.get("model") or "",
            "ts": r.get("ts") or 0,
            "usage": r.get("usage") or {},
        })
    return out


def task_credits_used(task_id: str) -> float:
    """该任务已计量消耗的积分合计(仅 kind=credit, 未知不计为 0 消耗)。"""
    total = 0.0
    for r in _read_all():
        if r.get("task_id") != task_id:
            continue
        u = r.get("usage") or {}
        if u.get("kind") == "credit" and u.get("amount") is not None:
            try:
                total += float(u["amount"])
            except Exception:
                pass
    return round(total, 4)


_TEST_AGENT_RE = re.compile(r"^(fu-|a6-|a6b-|test|verify|sm-|mock|calib)",
                            re.I)


def usage_summary(days: float = 7.0, include_test: bool = False) -> dict:
    """按 agent 聚合: 单量/成功率/平均耗时/模型分布/免费次数/消耗合计。

    v2.11(2026-12-05 口径修正):
      ① 默认剔除测试/校准流量 —— run_cases/A6 校准以 fu-a6-*/a6-* 作 agent
         名落账(全为失败), 此前混入统计把总成功率拉到 42%(真实执行体
         84-100%); 剔除量以 excluded_test 如实上报, 不静默丢。
      ② 消耗给出可信度: credit_n=已计量单数, credit_unknown=未计量单数
         (Trae/Qoder/CB 回复不含用量, 此前显示 0.00 是"未知"冒充"零消耗")。
    """
    since = time.time() - max(0.0, days) * 86400
    rows = [r for r in _read_all() if r.get("ts", 0) >= since]
    per: dict = {}
    excluded = 0
    for r in rows:
        a = r.get("agent") or "?"
        # run_cases 的真机用例以真实执行体名 + case-<agent>-cN 任务 id 落账,
        # 同属测试流量(非用户任务)
        if not include_test and (_TEST_AGENT_RE.search(a)
                                 or str(r.get("task_id") or "").startswith(
                                     ("case-", "calib-", "sm-"))):
            excluded += 1
            continue
        d = per.setdefault(a, {
            "agent": a, "tasks": 0, "ok": 0, "fail": 0, "seconds_sum": 0.0,
            "free": 0, "credit_sum": 0.0, "credit_n": 0, "models": {},
        })
        d["tasks"] += 1
        d["ok" if r.get("ok") else "fail"] += 1
        d["seconds_sum"] += r.get("seconds", 0) or 0
        u = r.get("usage") or {}
        if u.get("free") is True:
            d["free"] += 1
        if u.get("kind") == "credit" and u.get("amount") is not None:
            d["credit_sum"] += u["amount"]
            d["credit_n"] += 1
        mm = r.get("model") or "(未切档)"
        d["models"][mm] = d["models"].get(mm, 0) + 1
    for d in per.values():
        n = d["tasks"]
        d["ok_rate"] = round(d["ok"] / n, 3) if n else 0
        d["avg_seconds"] = round(d["seconds_sum"] / n, 1) if n else 0
        d["credit_unknown"] = n - d["credit_n"]
        d["credit_measured"] = d["credit_n"] > 0
        d.pop("seconds_sum")
    agents = sorted(per.values(), key=lambda d: -d["tasks"])
    return {
        "window_days": days,
        "total": len(rows) - excluded,
        "excluded_test": excluded,
        "agents": agents,
        "generated_ts": time.time(),
    }
