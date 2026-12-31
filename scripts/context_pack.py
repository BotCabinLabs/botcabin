# -*- coding: utf-8 -*-
"""context_pack.py —— 换执行器/续做时的结构化上下文注入(FR-C07, v1.2)。

格式(T3 Code ContextHandoff 对齐, WB 原型已验证):
  delta  = 目标执行器上次参与以来的增量(执行器轮流参与同链时)
  full   = 全量摘要(全新执行器接管时)

注入位置: 续发/接力消息头部, 总长 ≤2000 字(防占满上下文)。
"""
import json
from pathlib import Path

SESSIONS = Path(__file__).resolve().parent.parent / "data" / "sessions.jsonl"
MAX_ITEMS = 5
INJECT_LIMIT = 2000


def _load_sessions(agent: str | None = None, limit: int = 20) -> list[dict]:
    rows = []
    try:
        for line in SESSIONS.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except Exception:
                continue
            if agent and r.get("agent") != agent:
                continue
            rows.append(r)
    except OSError:
        return []
    rows.sort(key=lambda r: r.get("ts", 0))
    return rows[-limit:]


def _compress(s: str, n: int) -> str:
    s = " ".join((s or "").split())
    return s[:n] + ("…" if len(s) > n else "")


def build(agent: str, strategy: str = "full", limit: int = MAX_ITEMS) -> str:
    """生成结构化上下文摘要。strategy: full(全量) | delta(增量)。"""
    rows = _load_sessions(None, limit=80)
    if not rows:
        return ""
    if strategy == "delta":
        last_ts = 0
        for r in rows:
            if r.get("agent") == agent:
                last_ts = max(last_ts, r.get("ts", 0))
        rows = ([r for r in rows if r.get("ts", 0) > last_ts]
                if last_ts else rows[-limit:])
    rows = rows[-limit:]
    if not rows:
        return ""
    lines = ["Conversation delta since last participation."]
    for i, r in enumerate(rows, 1):
        lines.append(f"- [{i}] User: {_compress(r.get('prompt'), 80)}")
        lines.append(f"      Assistant({r.get('agent')}/{r.get('model')}): "
                     f"{_compress(r.get('reply'), 80)} "
                     f"[{'ok' if r.get('ok') else 'fail'}]")
    last = rows[-1]
    outcome = sum(1 for r in rows if r.get("ok"))
    lines.append(f"- Handoff: 近 {len(rows)} 单 {outcome} 成; 最新任务 "
                 f"{last.get('task_id')} ({last.get('agent')}); 请从这里继续。")
    pack = "\n".join(lines)
    return pack[:INJECT_LIMIT]


def inject(pack: str, message: str) -> str:
    """把 pack 注入续发/接力消息头部(空 pack 直接返回原消息)。"""
    if not pack:
        return message
    return "[上下文交接]\n" + pack + "\n[/上下文交接]\n\n" + message


def build_project_pack(project_key, message: str = "", budget_chars: int = 1200) -> str:
    """拼接 NF-08 项目记忆上下文块；任何失败均返回空串，不影响现有交接行为。"""
    try:
        import project_memory_store
        return project_memory_store.build_context_block(project_key, budget_chars=budget_chars)
    except Exception:
        return ""
