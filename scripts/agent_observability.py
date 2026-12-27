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
# E7/A1: _read_all 进程内缓存（键 (path, mtime_ns, size)，只保留最新一份，
# 避免 sessions 追加后缓存堆积多份全量列表）；_READ_ALL_STATS 供测试/诊断观察命中与重读。
# E7/B 增量尾读：_READ_ALL_CACHE 保持原有 (key, rows_list) 二元组兼容；
# _READ_ALL_META 保存与当前缓存元组对象绑定的已提交字节游标 complete_end（最后一条
# 完整换行之后）、committed/trailing 行与 64B 边界指纹。外部把 _READ_ALL_CACHE 置 None
# 或替换时，meta 因身份校验（meta["cache"] is _READ_ALL_CACHE）自动失效。
# _READ_ALL_STATS：loads = 非纯命中的磁盘读取总次数（全量 full_loads + 增量 appends），
# 另计 tail_bytes / full_bytes 便于门禁直接断言增量只读新增字节。
_READ_ALL_CACHE: tuple | None = None
_READ_ALL_META: dict | None = None
_READ_ALL_STATS = {
    "hits": 0, "loads": 0,
    "full_loads": 0, "appends": 0,
    "full_bytes": 0, "tail_bytes": 0,
}

_TAIL_SIG_LEN = 64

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


def clear_read_cache() -> None:
    """清空 sessions 进程内读缓存与增量游标，立即释放列表/元数据引用（内存清理）。"""
    global _READ_ALL_CACHE, _READ_ALL_META
    with _lock:
        _READ_ALL_CACHE = None
        _READ_ALL_META = None


def _parse_session_lines(buf: bytes) -> list:
    """按字节切分 JSONL 行并解析（兼容 \\r\\n 与尾行无换行；坏行/坏 UTF-8 单行跳过）。"""
    out = []
    if not buf:
        return out
    for raw in buf.split(b"\n"):
        raw = raw.strip()
        if not raw:
            continue
        try:
            out.append(json.loads(raw.decode("utf-8")))
        except Exception:
            continue
    return out


def _read_all_full_locked(p: Path, st) -> list:
    """锁内全量读取并重建缓存/增量元数据（调用方已持有 _lock）。"""
    global _READ_ALL_CACHE, _READ_ALL_META
    try:
        with open(p, "rb") as f:
            data = f.read()
    except OSError:
        _READ_ALL_CACHE = None
        _READ_ALL_META = None
        return []
    # 以本次实际读到的字节长度记账，防止并发追加导致 key 游标与实际缓存偏移不一致
    actual_size = len(data)
    last_nl = data.rfind(b"\n")
    complete_end = (last_nl + 1) if last_nl >= 0 else 0
    committed = _parse_session_lines(data[:complete_end])
    trailing = _parse_session_lines(data[complete_end:])
    tail_sig = data[max(0, complete_end - _TAIL_SIG_LEN):complete_end]
    out = committed + trailing
    key = (str(p), st.st_mtime_ns, actual_size)
    entry = (key, out)
    _READ_ALL_CACHE = entry
    _READ_ALL_META = {
        "cache": entry,
        "key": key,
        "complete_end": complete_end,
        "committed": committed,
        "trailing": trailing,
        "tail_sig": tail_sig,
        "head_sig": data[:_TAIL_SIG_LEN],
        "dev": getattr(st, "st_dev", 0),
        "ino": getattr(st, "st_ino", 0),
    }
    _READ_ALL_STATS["loads"] += 1
    _READ_ALL_STATS["full_loads"] += 1
    _READ_ALL_STATS["full_bytes"] += actual_size
    return list(out)


def _read_all_tail_locked(p: Path, st, meta: dict):
    """锁内尝试增量尾读；非追加（边界指纹/inode 不符）返回 None 由调用方回退全量读。"""
    global _READ_ALL_CACHE, _READ_ALL_META
    complete_end = int(meta.get("complete_end") or 0)
    sig = meta.get("tail_sig") or b""
    head_sig = meta.get("head_sig") or b""
    try:
        with open(p, "rb") as f:
            if head_sig:
                f.seek(0)
                if f.read(len(head_sig)) != head_sig:
                    return None
            if sig:
                f.seek(max(0, complete_end - len(sig)))
                if f.read(len(sig)) != sig:
                    return None
            f.seek(complete_end)
            want = max(0, int(st.st_size) - complete_end)
            chunk = f.read(want)
    except OSError:
        return None
    last_nl = chunk.rfind(b"\n")
    if last_nl >= 0:
        complete_part = chunk[:last_nl + 1]
        trailing_part = chunk[last_nl + 1:]
        new_complete_end = complete_end + last_nl + 1
        combined = sig + chunk
        end_idx = len(sig) + last_nl + 1
        new_tail_sig = combined[max(0, end_idx - _TAIL_SIG_LEN):end_idx]
    else:
        complete_part = b""
        trailing_part = chunk
        new_complete_end = complete_end
        new_tail_sig = sig
    # chunk 从旧的 complete_end 起读，已包含旧未提交尾行 + 新增字节：
    # committed 只拼新完整行，trailing 用新尾段替换（不重拼旧 trailing，绝不重复/丢行）。
    committed = meta["committed"] + _parse_session_lines(complete_part)
    trailing = _parse_session_lines(trailing_part)
    out = committed + trailing
    actual_size = complete_end + len(chunk)
    key = (str(p), st.st_mtime_ns, actual_size)
    entry = (key, out)
    _READ_ALL_CACHE = entry
    _READ_ALL_META = {
        "cache": entry,
        "key": key,
        "complete_end": new_complete_end,
        "committed": committed,
        "trailing": trailing,
        "tail_sig": new_tail_sig,
        "head_sig": head_sig,
        "dev": getattr(st, "st_dev", 0),
        "ino": getattr(st, "st_ino", 0),
    }
    _READ_ALL_STATS["loads"] += 1
    _READ_ALL_STATS["appends"] += 1
    _READ_ALL_STATS["tail_bytes"] += len(chunk)
    return list(out)


def _read_all() -> list:
    """读取全部会话记录；(path, mtime_ns, size) 未变时命中进程内缓存。

    beta.4 E7/B：同路径、同一文件（inode/dev 未变）且 size 增大时，先校验已提交区
    末尾 64B 指纹确认前缀未被改写（确为追加），只从 complete_end 游标读取新增字节；
    未换行的半行不推进 complete_end，下次补齐换行后自动重读该尾段，坏尾行/半行
    不污染已提交缓存。文件截断/变小/等长改写/替换/指纹不符一律回退全量读。
    读写同用进程内 _lock 串行，并发安全。

    返回列表浅拷贝，调用方排序/增删列表不会污染缓存；元素 dict 共享，
    调用方不应原地改元素（list_sessions/session_detail 返回元素拷贝）。
    """
    global _READ_ALL_CACHE, _READ_ALL_META
    p = Path(SESSIONS_FILE)
    try:
        st = p.stat()
    except OSError:
        # 文件已删除：释放缓存引用，避免内存长期持有陈旧全量数据
        with _lock:
            _READ_ALL_CACHE = None
            _READ_ALL_META = None
        return []
    key = (str(p), st.st_mtime_ns, st.st_size)
    with _lock:
        ent = _READ_ALL_CACHE
        if ent is not None and ent[0] == key:
            _READ_ALL_STATS["hits"] += 1
            return list(ent[1])
        meta = _READ_ALL_META
        if (meta is not None and ent is not None
                and meta.get("cache") is ent):
            prev_key = meta.get("key") or ()
            ino = getattr(st, "st_ino", 0) or 0
            m_ino = meta.get("ino") or 0
            same_inode = (not ino or not m_ino) or (ino == m_ino)
            same_dev = (getattr(st, "st_dev", 0) == meta.get("dev", 0))
            if (len(prev_key) == 3 and prev_key[0] == str(p)
                    and int(st.st_size) > int(prev_key[2])
                    and 0 <= int(meta.get("complete_end") or 0) <= int(prev_key[2])
                    and same_inode and same_dev):
                tail_res = _read_all_tail_locked(p, st, meta)
                if tail_res is not None:
                    return tail_res
        return _read_all_full_locked(p, st)


def list_sessions(agent: str | None = None, limit: int = 50,
                  with_content: bool = True) -> list:
    rows = _read_all()
    if agent:
        rows = [r for r in rows if r.get("agent") == agent]
    rows.sort(key=lambda r: r.get("ts", 0), reverse=True)
    rows = rows[: max(1, min(int(limit), 200))]
    rows = [dict(r) for r in rows]
    if not with_content:
        for r in rows:
            r.pop("prompt", None)
            r.pop("reply", None)
    return rows


def append_turn(task_id: str, prompt: str, reply: str, seconds: float,
                agent: str | None = None, kind: str = "",
                compare_group: str = "", model: str | None = None) -> dict | None:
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
    if model:
        rec_model = model
    elif agent and agent != base.get("agent"):
        # 跨执行体回合（如 compare 目标不支持继承模型）不能误记成主执行体的模型
        rec_model = None
    else:
        rec_model = base.get("model")
    rec = {
        "ts": time.time(),
        "task_id": task_id,
        "agent": agent or base.get("agent"),
        "complexity": base.get("complexity") or "",
        "model": rec_model,
        "turn": turn_no + 1,
        "ok": bool(reply),
        "seconds": round(seconds, 2),
        "prompt": (prompt or "")[:_PROMPT_MAX],
        "reply": (reply or "")[:_REPLY_MAX],
        "usage": parse_cost(reply or "", rec_model),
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
            return dict(r)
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
