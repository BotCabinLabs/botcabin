# -*- coding: utf-8 -*-
"""decisions.py —— 决策状态收集(2026-12-14)。

用户定位: "待处理/待确认"本身是一个状态收集过程 —— 后续要建专门的舱体
(决策舱)存这类信息, 再基于历史帮用户自动决策。本模块是它的数据底座:

  · record()             每次分叉决策落一条结构化记录(自动/命中偏好/用户/转人工)
  · note_user_answer()   用户对"待选择"的答复 → 记账 + 学习
  · learn()              只从**选择类**分叉学: 用户对同一张选择卡选过什么
  · remembered_choice()  同一张卡再来时, 给出用户上次的选法
  · stats()/recent()/prefs()/view()   控制台展示

边界(与 docs/CONFIRMATION-POLICY-2026-12-14.md 一致):
  · 确认类(删除/覆盖/…)不学习自动放行, 永远只走白名单规则;
  · 学习只在用户的选择没有相互矛盾时生效(有分歧 → 不猜, 继续问);
  · 账本只在本机(data/decisions.jsonl), 不进遥测。
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
LOG_FILE = DATA_DIR / "decisions.jsonl"
PREFS_FILE = DATA_DIR / "decision_prefs.json"
MAX_BYTES = 2 * 1024 * 1024
MAX_PREFS = 300

KIND_LABEL = {"asking_choice": "选择", "asking_confirmation": "确认",
              "asking_clarification": "澄清", "awaiting_input": "等待",
              "permission": "客户端权限"}
DECISION_LABEL = {"auto": "规则自动", "learned": "按你的习惯自动",
                  "user": "你处理的", "deferred": "转给你"}

_lock = threading.RLock()

_PATH_RE = re.compile(
    r"[A-Za-z]:[\\/][^\s,，;；\"'》」]+|(?<![\w./])[~/][\w./\\-]+")
_NUM_RE = re.compile(r"\d+")


def norm_text(s: str) -> str:
    """归一化: 路径→<path>, 数字→#, 去空白/标点, 小写。

    把"同一类问题"折叠到同一个键: 「是否覆盖 C:/x/a.txt」与
    「是否覆盖 D:/y/b.txt」算同一类确认; 统计与学习都按类, 不按具体路径。
    """
    s = (s or "").lower()
    s = _PATH_RE.sub("<path>", s)
    s = _NUM_RE.sub("#", s)
    s = re.sub(r"[\s\W_]+", "", s)
    return s[:160]


def decision_key(agent: str, fork: dict) -> str:
    """一张"卡"的键: 执行体 + 类型 + 归一化问句 + 归一化选项集。"""
    fork = fork or {}
    opts = [norm_text(o) for o in (fork.get("options") or [])]
    raw = "|".join([agent or "*", fork.get("state") or "",
                    norm_text(fork.get("question") or ""), "|".join(opts)])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _read_lines() -> list[dict]:
    out: list[dict] = []
    try:
        with open(LOG_FILE, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except Exception:
                    continue
    except OSError:
        return []
    return out


def record(task_id: str = "", agent: str = "", fork: dict | None = None,
           decision: str = "", answer: str = "", rule: str = "",
           outcome: str = "", model: str | None = None,
           reason: str = "", extra: dict | None = None) -> dict | None:
    """一条决策入账(JSONL 追加写), 并在任务上镜像(任务详情可回放)。

    decision: auto(规则自动) | learned(命中用户历史选择) | user(用户处理) |
              deferred(自动答不了, 转给用户)
    """
    fork = fork or {}
    rec = {
        "ts": time.time(), "task_id": task_id or "", "agent": agent or "",
        "kind": fork.get("state") or "",
        "kind_label": KIND_LABEL.get(fork.get("state"), fork.get("state") or ""),
        "question": (fork.get("question") or "")[:200],
        "options": [str(o)[:80] for o in (fork.get("options") or [])][:6],
        "key": decision_key(agent, fork) if fork.get("state") else "",
        "decision": decision, "decision_label": DECISION_LABEL.get(decision, decision),
        "answer": (answer or "")[:300], "rule": rule or "",
        "outcome": outcome or "", "model": model or "",
        "reason": (reason or "")[:200],
    }
    if extra:
        rec.update(extra)
    with _lock:
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            if LOG_FILE.exists() and LOG_FILE.stat().st_size > MAX_BYTES:
                LOG_FILE.replace(LOG_FILE.with_name(LOG_FILE.name + ".1"))
            with open(LOG_FILE, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except Exception:
            pass
        try:
            import task_state
            t = task_state.get_task(task_id) if task_id else None
            if t is not None:
                lst = list(t.get("decisions") or [])
                lst.append({k: rec[k] for k in (
                    "ts", "kind", "kind_label", "question", "decision",
                    "decision_label", "answer", "rule", "outcome", "reason")})
                task_state.set_meta(task_id, "decisions", lst[-20:])
        except Exception:
            pass
    return rec


def match_choice(options: list, text: str) -> str | None:
    """用户答复对应哪个选项: 序号(2 / 选 2 / 第 2 个)或选项原文出现在答复里。

    多个选项同时命中时取最长的那条(更具体的优先)。对不上返回 None。
    """
    raw_opts = [str(o).strip() for o in (options or []) if str(o).strip()]
    t = (text or "").strip()
    if not raw_opts or not t:
        return None

    def _strip_num(s: str) -> str:
        return re.sub(r"^\s*\d{1,2}\s*[.、)）]\s*", "", s).strip()

    # 去重(防止 ["1. A", "A", "2. B", "B"] 导致序号偏移)
    opts: list[str] = []
    seen: set[str] = set()
    for o in raw_opts:
        k = _strip_num(o).lower()
        if k and k not in seen:
            seen.add(k)
            opts.append(o)
    if not opts:
        return None

    m = re.fullmatch(
        r"(?:选|选择|用|要|第)?\s*(\d{1,2})\s*(?:号|个|项)?\s*[。.．!！]?",
        t.strip())
    if m:
        idx = int(m.group(1))
        # 优先匹配自带显式编号前缀的选项(如 "2. 写入占位文本")
        for o in opts:
            pm = re.match(r"^\s*(\d{1,2})\s*[.、)）]", o)
            if pm and int(pm.group(1)) == idx:
                return o
        if 1 <= idx <= len(opts):
            return opts[idx - 1]
    nt = norm_text(t)
    best = ""
    for o in opts:
        n = norm_text(o)
        is_cjk1 = len(n) == 1 and "\u4e00" <= n <= "\u9fff"
        if (len(n) >= 2 or is_cjk1) and n in nt and len(o) > len(best):
            best = o
    return best or None


# ---------------- 学习: 只学选择类 ----------------

def _load_prefs() -> dict:
    try:
        return json.loads(PREFS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_prefs(prefs: dict) -> None:
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        if len(prefs) > MAX_PREFS:
            keep = sorted(prefs.items(),
                          key=lambda kv: kv[1].get("last_ts", 0),
                          reverse=True)[:MAX_PREFS]
            prefs = dict(keep)
        PREFS_FILE.write_text(json.dumps(prefs, ensure_ascii=False, indent=1),
                              encoding="utf-8")
    except Exception:
        pass


def learn(agent: str, fork: dict, choice: str, task_id: str = "") -> dict | None:
    """把"用户这次选了 X"记到这张卡上。返回该卡的偏好条目。"""
    if not choice:
        return None
    with _lock:
        prefs = _load_prefs()
        key = decision_key(agent, fork)
        e = prefs.get(key) or {
            "agent": agent or "", "kind": (fork or {}).get("state") or "",
            "kind_label": KIND_LABEL.get((fork or {}).get("state"), ""),
            "question": ((fork or {}).get("question") or "")[:200],
            "options": [str(o)[:80] for o in ((fork or {}).get("options") or [])][:6],
            "choices": {}, "first_ts": time.time(), "count": 0}
        e["choices"][choice[:80]] = int(e["choices"].get(choice[:80], 0)) + 1
        e["count"] = int(e.get("count", 0)) + 1
        e["last_ts"] = time.time()
        e["last_task"] = task_id or ""
        prefs[key] = e
        _save_prefs(prefs)
        return e


def _entry_choice(entry: dict) -> str | None:
    """偏好条目 → 该选哪个选项。有分歧(并列最高)就不给, 交回用户。"""
    choices = entry.get("choices") or {}
    if not choices:
        return None
    ranked = sorted(choices.items(), key=lambda kv: (-int(kv[1]), kv[0]))
    if len(ranked) > 1 and int(ranked[0][1]) == int(ranked[1][1]):
        return None
    return ranked[0][0]


def remembered_choice(agent: str, fork: dict) -> str | None:
    """同一张选择卡再来时, 返回用户上次的选法(必须是当前选项之一)。"""
    if not agent or not fork or fork.get("state") != "asking_choice":
        return None
    with _lock:
        entry = _load_prefs().get(decision_key(agent, fork))
    choice = _entry_choice(entry) if entry else None
    if not choice:
        return None
    cur = [str(o) for o in (fork.get("options") or [])]
    n = norm_text(choice)
    for o in cur:
        if norm_text(o) == n:
            return o
    return None


def forget(key: str) -> bool:
    """忘记一条学习到的偏好(控制台可操作)。"""
    with _lock:
        prefs = _load_prefs()
        if key not in prefs:
            return False
        prefs.pop(key, None)
        _save_prefs(prefs)
        return True


def note_user_answer(task_id: str, agent: str, pending: dict | None,
                     text: str, model: str | None = None) -> dict | None:
    """用户答复了一条"待选择/待确认": 记账; 选择类同时学习。"""
    pending = pending or {}
    fork = {"state": pending.get("state") or "",
            "question": pending.get("question") or "",
            "options": pending.get("options") or []}
    choice = (match_choice(fork["options"], text)
              if fork["state"] == "asking_choice" else None)
    rec = record(task_id, agent, fork, "user", answer=text,
                 rule="matched_option" if choice else "", model=model)
    if choice:
        learn(agent, fork, choice, task_id)
    return rec


# ---------------- 展示 ----------------

def recent(limit: int = 50) -> list[dict]:
    """最近 decision 记录, 新的在前。"""
    rows = _read_lines()[-max(1, min(int(limit), 2000)):]
    rows.reverse()
    return rows


def prefs() -> list[dict]:
    """已学到的偏好(下次自动照此选择), 最近用到的在前。"""
    try:
        raw = json.loads(PREFS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return []
    out = []
    for key, e in raw.items():
        if not isinstance(e, dict):
            continue
        out.append({"key": key, "agent": e.get("agent", ""),
                    "kind_label": e.get("kind_label", ""),
                    "question": e.get("question", ""),
                    "options": e.get("options", []),
                    "choice": _entry_choice(e) or "(有分歧, 继续问你)",
                    "counts": e.get("choices", {}), "count": e.get("count", 0),
                    "last_ts": e.get("last_ts", 0)})
    out.sort(key=lambda r: r.get("last_ts", 0), reverse=True)
    return out


def stats(days: float = 7.0) -> dict:
    """近 N 天决策统计: 按处置方式/类型/执行体 + 反复出现最多的问题。"""
    since = time.time() - max(0.0, float(days)) * 86400
    rows = [r for r in _read_lines() if float(r.get("ts") or 0) >= since]
    by = {"auto": 0, "learned": 0, "user": 0, "deferred": 0}
    kinds: dict = {}
    agents: dict = {}
    questions: dict = {}
    for r in rows:
        d = str(r.get("decision") or "")
        by[d] = by.get(d, 0) + 1
        kl = str(r.get("kind_label") or r.get("kind") or "")
        kinds[kl] = kinds.get(kl, 0) + 1
        ag = str(r.get("agent") or "")
        agents[ag] = agents.get(ag, 0) + 1
        if d == "deferred":
            qk = (r.get("agent") or "") + "·" + norm_text(r.get("question") or "")
            q = questions.setdefault(qk, {"agent": r.get("agent") or "",
                                          "question": r.get("question") or "",
                                          "count": 0})
            q["count"] += 1
    top = sorted(questions.values(), key=lambda q: -q["count"])[:5]
    auto_rate = 0.0
    decided = by["auto"] + by["learned"] + by["deferred"]
    if decided:
        auto_rate = round(100.0 * (by["auto"] + by["learned"]) / decided, 1)
    return {"total": len(rows), "by_decision": by, "by_kind": kinds,
            "by_agent": agents, "top_deferred": top,
            "auto_rate": auto_rate, "days": days}


def view(limit: int = 50, days: float = 7.0) -> dict:
    return {"ok": True, "stats": stats(days), "items": recent(limit),
            "prefs": prefs()}
