# -*- coding: utf-8 -*-
"""smart_scheduler.py —— 统一动态多执行体调度评分引擎（2026-12-26）。

把仓库已有的本地实时信号拧成一颗可解释、确定性、fail-closed 的调度大脑：
  1. 额度与成本信号：quota_windows 本地缓存（非阻塞，绝不触发 CDP）+ 免费模型目录
     + 7 天免费占比 + 临期窗口「不用就浪费」加权；
  2. 质量与稳定性信号：data/sessions.jsonl 近 7 天贝叶斯平滑成功率（避免小样本误判）；
  3. 速度与并发余量：近 7 天 P50 耗时 + 当前是否空闲 + 是否免桌面锁（CLI/HTTP/纯 CDP）；
  4. 健康与硬熔断：agent_errors 账号阻塞/额度耗尽/429 熔断与半开探针 + 输入上限硬闸
     + local_only 隐私闸门 + 异构排除（exclude_agents）。

硬约束：
  - 永不覆盖用户显式指定的执行体或模型；
  - 决策耗时目标 <= 25ms（只读本地缓存/文件，不发网络请求、不碰 CDP/桌面）；
  - 无任何候选满足条件时严格 fail-closed（selected=None），绝不硬派。
"""
from __future__ import annotations

import json
import math
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
PREFS_FILE = DATA_DIR / "scheduler_prefs.json"
SESSIONS_FILE = DATA_DIR / "sessions.jsonl"

MAX_DECIDE_MS = 25.0
_SESSION_CACHE_TTL = 15.0

STRATEGIES: dict[str, dict[str, float]] = {
    "balanced": {
        "quality": 0.35,
        "speed": 0.20,
        "quota": 0.25,
        "health": 0.20,
    },
    "save_quota": {
        "quality": 0.25,
        "speed": 0.10,
        "quota": 0.50,
        "health": 0.15,
    },
    "fastest": {
        "quality": 0.25,
        "speed": 0.45,
        "quota": 0.10,
        "health": 0.20,
    },
    "best_quality": {
        "quality": 0.55,
        "speed": 0.10,
        "quota": 0.10,
        "health": 0.25,
    },
}

DEFAULT_STRATEGY = "balanced"

# 各执行体在不同任务类型上的能力先验分（0..100，无足够历史时作为温和基线）
_TASK_AFFINITY: dict[str, dict[str, float]] = {
    "code": {
        "codebuddy": 92, "trae": 90, "deepseek-harness": 90, "opencode": 89,
        "workbuddy": 84, "workbuddy-ai": 85, "qwenwork": 82, "doubao": 78,
        "doubaowork": 80,
    },
    "writing": {
        "workbuddy": 93, "workbuddy-ai": 93, "qwenwork": 91, "doubao": 90,
        "doubaowork": 92, "deepseek-harness": 86, "codebuddy": 83,
        "trae": 82, "opencode": 82,
    },
    "reasoning": {
        "workbuddy": 90, "workbuddy-ai": 91, "deepseek-harness": 92,
        "codebuddy": 88, "trae": 87, "qwenwork": 86, "opencode": 86,
        "doubao": 82, "doubaowork": 84,
    },
    "long_context": {
        "trae": 91, "doubao": 90, "workbuddy": 88, "workbuddy-ai": 88,
        "qwenwork": 88, "opencode": 87, "codebuddy": 86,
        "deepseek-harness": 86,
    },
    "general": {},
}

_FREE_HINTS = ("free", "flash", "lite", "免费", "标准")

_PREFS_LOCK = threading.Lock()
_SESS_CACHE_LOCK = threading.Lock()
_SESS_CACHE: dict[str, Any] = {"key": None, "ts": 0.0, "stats": {}}
_QSIG_LOCK = threading.Lock()
_QSIG_CACHE_LOCK = threading.Lock()
_QSIG_CACHE: dict[str, Any] = {"key": None, "ts": 0.0, "adj": {}}
_VALID_OUTCOMES = frozenset({"win", "loss", "tie", "approve", "revise"})
_OUTCOME_WEIGHTS = {
    "win": 3.0,
    "approve": 2.0,
    "tie": 0.2,
    "loss": -2.0,
    "revise": -2.5,
}


def _quality_signals_path() -> Path:
    return _safe_data_dir() / "quality_signals.jsonl"


def record_quality_signal(agent: str, *, task_type: str = "general",
                          outcome: str = "win", source: str = "compare") -> dict[str, Any]:
    """记录零正文质量反馈信号（仅存 agent + 任务类 + 胜负/审查结果，绝不存 prompt/回复原文）。"""
    ag = str(agent or "").strip().lower()
    oc = str(outcome or "").strip().lower()
    if not ag or oc not in _VALID_OUTCOMES:
        return {"ok": False, "code": "INVALID_SIGNAL"}
    tt = str(task_type or "general").strip().lower()
    if tt not in ("code", "writing", "reasoning", "long_context", "general"):
        tt = "general"
    src = str(source or "compare").strip().lower()[:24]
    rec = {
        "ts": round(time.time(), 3),
        "agent": ag,
        "task_type": tt,
        "outcome": oc,
        "source": src,
    }
    p = _quality_signals_path()
    with _QSIG_LOCK:
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            with p.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            # 控制文件上限 ~1000 行，超出截断保留最新 600 行
            if p.stat().st_size > 128 * 1024:
                lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
                if len(lines) > 1000:
                    tmp = p.with_suffix(".jsonl.tmp")
                    tmp.write_text("\n".join(lines[-600:]) + "\n", encoding="utf-8")
                    os.replace(tmp, p)
        except Exception:
            pass
    with _QSIG_CACHE_LOCK:
        _QSIG_CACHE["key"] = None
    return {"ok": True, "signal": rec}


def _load_quality_adjustments(days: int = 30, now: float | None = None) -> dict[str, dict[str, Any]]:
    """汇总近 N 天零正文质量信号，返回每个执行体的温和调分 (-10..+12)。"""
    now_ts = float(now if now is not None else time.time())
    p = _quality_signals_path()
    try:
        st = p.stat()
        key = (str(p), st.st_mtime_ns, st.st_size, int(days), int(now_ts // 60))
    except OSError:
        return {}
    t_mono = time.monotonic()
    with _QSIG_CACHE_LOCK:
        if _QSIG_CACHE["key"] == key and (t_mono - _QSIG_CACHE["ts"]) < _SESSION_CACHE_TTL:
            return _QSIG_CACHE["adj"]

    cutoff = now_ts - max(1, int(days)) * 86400
    raw: dict[str, dict[str, int]] = {}
    try:
        with p.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    r = json.loads(line)
                except Exception:
                    continue
                if not isinstance(r, dict):
                    continue
                if float(r.get("ts") or 0) < cutoff:
                    continue
                ag = str(r.get("agent") or "").strip().lower()
                oc = str(r.get("outcome") or "").strip().lower()
                if not ag or oc not in _OUTCOME_WEIGHTS:
                    continue
                b = raw.setdefault(ag, {"score": 0.0, "wins": 0, "losses": 0, "approves": 0, "revises": 0})
                b["score"] = b["score"] + _OUTCOME_WEIGHTS[oc]
                if oc == "win":
                    b["wins"] += 1
                elif oc == "loss":
                    b["losses"] += 1
                elif oc == "approve":
                    b["approves"] += 1
                elif oc == "revise":
                    b["revises"] += 1
    except Exception:
        return {}

    out: dict[str, dict[str, Any]] = {}
    for ag, b in raw.items():
        # 温和阻尼上限 [-10, +12]，避免偶然胜负颠覆长期稳定性
        adj = max(-10.0, min(12.0, float(b["score"])))
        out[ag] = {
            "delta": round(adj, 2),
            "wins": b["wins"],
            "losses": b["losses"],
            "approves": b["approves"],
            "revises": b["revises"],
        }
    with _QSIG_CACHE_LOCK:
        _QSIG_CACHE["key"] = key
        _QSIG_CACHE["ts"] = t_mono
        _QSIG_CACHE["adj"] = out
    return out


def _safe_data_dir() -> Path:
    try:
        import task_queue
        return Path(task_queue.DATA_DIR)
    except Exception:
        return DATA_DIR


def _prefs_path() -> Path:
    return _safe_data_dir() / "scheduler_prefs.json"


def _sessions_path() -> Path:
    return _safe_data_dir() / "sessions.jsonl"


def normalize_strategy(raw: str | None) -> str:
    s = str(raw or "").strip().lower().replace("-", "_")
    return s if s in STRATEGIES else DEFAULT_STRATEGY


def get_prefs() -> dict[str, Any]:
    p = _prefs_path()
    try:
        if p.is_file():
            d = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                return {
                    "default_strategy": normalize_strategy(d.get("default_strategy")),
                    "auto_route": bool(d.get("auto_route", False)),
                }
    except Exception:
        pass
    return {"default_strategy": DEFAULT_STRATEGY, "auto_route": False}


def set_prefs(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    p = _prefs_path()
    with _PREFS_LOCK:
        cur = get_prefs()
        if isinstance(payload, dict):
            if "default_strategy" in payload and payload["default_strategy"] is not None:
                s = str(payload["default_strategy"]).strip().lower().replace("-", "_")
                if s not in STRATEGIES:
                    return {
                        "ok": False,
                        "code": "INVALID_STRATEGY",
                        "message": "未知调度策略，可选：balanced / save_quota / fastest / best_quality",
                    }
                cur["default_strategy"] = s
            if "auto_route" in payload and payload["auto_route"] is not None:
                cur["auto_route"] = bool(payload["auto_route"])
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, p)
        except Exception as e:
            return {"ok": False, "code": "WRITE_FAILED", "message": str(e)[:120]}
    return {"ok": True, "prefs": cur}


def infer_task_type(text: str, explicit: str | None = None) -> str:
    if explicit:
        e = str(explicit).strip().lower()
        if e in ("code", "writing", "reasoning", "long_context", "general"):
            return e
    t = (text or "").strip()
    if len(t) >= 40000:
        return "long_context"
    low = t.lower()
    code_kw = (
        "代码", "重构", "修复", "bug", "报错", "函数", "单测", "测试", "git",
        "diff", "python", "typescript", "javascript", "vue", "react", "sql",
        "api", "编译", "脚本", "接口", "仓库", "refactor", "debug", "pytest",
    )
    writing_kw = (
        "写一篇", "周报", "汇报", "方案", "邮件", "文案", "总结", "润色",
        "翻译", "公告", "合同", "通知", "纪要", "ppt", "draft", "summary",
    )
    reason_kw = (
        "推理", "分析", "对比", "架构", "权衡", "评审", "审计", "排查",
        "证明", "规划", "根因", "compare", "review", "architect", "audit",
    )
    if any(k in low for k in code_kw):
        return "code"
    if any(k in low for k in writing_kw):
        return "writing"
    if any(k in low for k in reason_kw):
        return "reasoning"
    return "general"


def _load_session_stats(days: int = 7, now: float | None = None) -> dict[str, dict[str, Any]]:
    """读取近 N 天 sessions.jsonl 按执行体汇总真实成功率、P50 耗时与免费占比（带 mtime 缓存）。"""
    now_ts = float(now if now is not None else time.time())
    p = _sessions_path()
    try:
        st = p.stat()
        key = (str(p), st.st_mtime_ns, st.st_size, int(days), int(now_ts // 60))
    except OSError:
        return {}
    t_mono = time.monotonic()
    with _SESS_CACHE_LOCK:
        if _SESS_CACHE["key"] == key and (t_mono - _SESS_CACHE["ts"]) < _SESSION_CACHE_TTL:
            return _SESS_CACHE["stats"]

    cutoff = now_ts - max(1, int(days)) * 86400
    buckets: dict[str, dict[str, Any]] = {}
    try:
        with p.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                if not isinstance(rec, dict):
                    continue
                ag = str(rec.get("agent") or "").strip().lower()
                if not ag:
                    continue
                ts = rec.get("ts")
                if isinstance(ts, (int, float)) and ts > 0:
                    if ts < cutoff:
                        continue
                elif isinstance(ts, str) and ts:
                    try:
                        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
                        if dt.tzinfo is None:
                            dt = dt.replace(tzinfo=timezone.utc)
                        if dt.timestamp() < cutoff:
                            continue
                    except Exception:
                        pass
                b = buckets.setdefault(ag, {"total": 0, "ok": 0, "free": 0, "secs": []})
                b["total"] += 1
                if rec.get("ok"):
                    b["ok"] += 1
                if rec.get("free"):
                    b["free"] += 1
                sec = rec.get("seconds")
                if isinstance(sec, (int, float)) and 0 < sec < 3600:
                    b["secs"].append(float(sec))
    except Exception:
        return {}

    out: dict[str, dict[str, Any]] = {}
    for ag, b in buckets.items():
        secs = sorted(b["secs"])
        p50 = secs[len(secs) // 2] if secs else None
        tot = int(b["total"])
        ok_n = int(b["ok"])
        out[ag] = {
            "total": tot,
            "ok": ok_n,
            "raw_success_rate": round(ok_n / tot, 4) if tot else None,
            "free_ratio": round(b["free"] / tot, 4) if tot else 0.0,
            "p50_seconds": round(p50, 1) if p50 is not None else None,
        }

    with _SESS_CACHE_LOCK:
        _SESS_CACHE["key"] = key
        _SESS_CACHE["ts"] = t_mono
        _SESS_CACHE["stats"] = out
    return out


def _parse_iso_ts(val: Any) -> float | None:
    if isinstance(val, (int, float)) and val > 0:
        return float(val)
    if not isinstance(val, str) or not val.strip():
        return None
    s = val.strip()
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        return None


def _cached_quota_map(accounts: list[dict] | None = None) -> dict[str, dict[str, Any]]:
    """整理每个执行体的本地缓存额度摘要（绝不触发任何 CDP/桌面刷新）。"""
    accs = accounts
    if accs is None:
        accs = []
        # 只读 magpie 本地静态 JSON（毫秒级、零网络、零 CDP）
        try:
            import quota_windows as _qw
            p = _qw.MAGPIE_DIR / "quotas.json"
            if p.is_file():
                raw = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(raw, list):
                    accs = [_qw._account_norm(x) for x in raw if isinstance(x, dict)]
                elif isinstance(raw, dict) and isinstance(raw.get("accounts"), list):
                    accs = [_qw._account_norm(x) for x in raw["accounts"] if isinstance(x, dict)]
        except Exception:
            accs = []
        # 读 QwenWork 纯内存缓存（不触发后台线程）
        try:
            import quota_windows as _qw
            with _qw._qw_lock:
                if _qw._qw_cache.get("acc"):
                    accs.append(dict(_qw._qw_cache["acc"]))
        except Exception:
            pass

    by_agent: dict[str, dict[str, Any]] = {}
    now_ts = time.time()
    for acc in accs or []:
        if not isinstance(acc, dict):
            continue
        prov = str(acc.get("provider") or acc.get("id") or "").strip().lower()
        if not prov:
            continue
        ag = prov.split("/")[0]
        if ag in ("workbuddy-ai", "workbuddy ai"):
            ag = "workbuddy-ai"
        elif ag in ("qwenworkcn", "qoderwork"):
            ag = "qwenwork"
        wins = acc.get("windows") or []
        exhausted = False
        min_rem_pct: float | None = None
        expiring_soon = False
        for w in wins:
            if not isinstance(w, dict):
                continue
            if w.get("exhausted"):
                exhausted = True
            up = w.get("used_pct")
            if isinstance(up, (int, float)):
                rem = max(0.0, 100.0 - float(up))
                min_rem_pct = rem if min_rem_pct is None else min(min_rem_pct, rem)
                # 4 小时内即将重置且尚有 >= 10% 未用余额 → 临期优先消耗加权
                if rem >= 10.0:
                    reset_ts = _parse_iso_ts(w.get("resetsAt") or w.get("runsOutAt"))
                    if reset_ts is not None and 0 < (reset_ts - now_ts) <= 4 * 3600:
                        expiring_soon = True
            elif isinstance(w.get("remaining"), (int, float)):
                if float(w["remaining"]) <= 0:
                    exhausted = True
                else:
                    min_rem_pct = 70.0 if min_rem_pct is None else min(min_rem_pct, 70.0)
        cur = by_agent.get(ag)
        if cur is None:
            by_agent[ag] = {
                "exhausted": exhausted,
                "remaining_pct": round(min_rem_pct, 1) if min_rem_pct is not None else None,
                "expiring_soon": expiring_soon,
            }
        else:
            cur["exhausted"] = bool(cur["exhausted"] and exhausted)
            if min_rem_pct is not None:
                cur["remaining_pct"] = (
                    max(cur["remaining_pct"], min_rem_pct)
                    if cur["remaining_pct"] is not None else round(min_rem_pct, 1)
                )
            cur["expiring_soon"] = bool(cur["expiring_soon"] or expiring_soon)
    return by_agent


def _has_free_model(agent: str, reg_entry: dict) -> bool:
    models = reg_entry.get("models") or {}
    named = models.get("named") or {}
    tiers = models.get("tiers") or {}
    cands = list(named.values()) + list(tiers.get("simple") or [])
    for m in cands:
        low = str(m or "").lower()
        if any(h in low for h in _FREE_HINTS):
            return True
    if agent in ("opencode", "deepseek-harness"):
        return False
    return False


def _is_lock_free(agent: str, reg_entry: dict) -> bool:
    try:
        import agent_router as _ar
        return not _ar._needs_desk_lock(agent)
    except Exception:
        drv = str(reg_entry.get("driver") or "").lower()
        return drv in ("cli", "openai_compat", "opencode", "module:opencode_driver",
                       "module:dsh_driver")


def _is_busy(agent: str) -> bool:
    try:
        import agent_router as _ar
        return bool(_ar._busy.get(agent))
    except Exception:
        return False


def _check_hard_blocks(agent: str, model: str = "", force: bool = False) -> dict | None:
    """检查账号阻塞 / 额度耗尽 / 429 熔断状态；返回 None 表示健康放行，否则返回拒绝原因。"""
    if force:
        return None
    try:
        import agent_errors as _ae
    except Exception:
        return None
    try:
        blk = _ae.known_block(agent, ttl_s=600.0)
    except Exception:
        blk = None
    if blk:
        code = str(blk.get("code") or "AGENT_BLOCKED")
        if code == "QUOTA_EXHAUSTED":
            return {"code": "QUOTA_EXHAUSTED", "label": blk.get("label") or code,
                    "reason": f"额度耗尽({blk.get('hint') or '可切免费档或等待重置'})"}
        return {"code": code, "label": blk.get("label") or code,
                "reason": f"账号阻塞({code})"}
    try:
        cd = _ae.rate_cooldown(agent, model)
    except Exception:
        cd = None
    if cd:
        rem = float(cd.get("remaining_s") or 0.0)
        state = str(cd.get("state") or "open")
        if state == "open" or rem > 0:
            return {"code": "RATE_LIMITED", "label": "429 冷却中",
                    "reason": f"429 限流冷却中(剩余 {int(math.ceil(rem))}s)"}
    return None


def rank_agents(
    text: str = "",
    *,
    strategy: str | None = None,
    task_type: str | None = None,
    candidates: list[str] | None = None,
    exclude_agents: list[str] | set[str] | None = None,
    local_only: bool = False,
    force: bool = False,
    registry: dict[str, dict] | None = None,
    session_stats: dict[str, dict] | None = None,
    quota_map: dict[str, dict] | None = None,
    busy_map: dict[str, bool] | None = None,
    blocked_map: dict[str, dict] | None = None,
) -> dict[str, Any]:
    """对全部候选执行体做多信号动态打分与 fail-closed 筛选，返回可解释排名结果。"""
    t0 = time.monotonic()
    strat = normalize_strategy(strategy or get_prefs().get("default_strategy"))
    weights = STRATEGIES[strat]
    inferred_type = infer_task_type(text, explicit=task_type)
    prompt_len = len(text or "")

    if registry is None:
        try:
            import agent_router as _ar
            registry = _ar._registry()
        except Exception:
            registry = {}
    if session_stats is None:
        session_stats = _load_session_stats(days=7)
    if quota_map is None:
        quota_map = _cached_quota_map()
    q_signals = _load_quality_adjustments(days=30)

    local_only_set: set[str] = {"ollama", "local-llama", "local-script"}
    try:
        import privacy_firewall as _pf
        if getattr(_pf, "LOCAL_ONLY_AGENTS", None):
            local_only_set = set(_pf.LOCAL_ONLY_AGENTS)
    except Exception:
        pass

    excl = {str(x).strip().lower() for x in (exclude_agents or []) if str(x).strip()}
    cand_list = [str(a).strip().lower() for a in candidates] if candidates is not None else list(registry.keys())

    ranked: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    seen: set[str] = set()

    for ag in cand_list:
        if not ag or ag in seen:
            continue
        seen.add(ag)
        reg = registry.get(ag)
        if not isinstance(reg, dict) or not reg.get("enabled"):
            rejected.append({"agent": ag, "code": "DISABLED", "reason": "未启用或未注册"})
            continue
        if ag in excl:
            rejected.append({"agent": ag, "code": "EXCLUDED", "reason": "已被调用方排除（如异构复核避开原执行体）"})
            continue
        if local_only and ag not in local_only_set:
            rejected.append({"agent": ag, "code": "LOCAL_ONLY_BLOCKED", "reason": "仅本地模式禁止外发云端执行体"})
            continue
        # 输入长度硬闸
        lim = reg.get("limits") or {}
        cap = lim.get("input_chars")
        if lim.get("input_chars_kind") == "hard_cap" and isinstance(cap, (int, float)) and prompt_len > cap:
            rejected.append({
                "agent": ag, "code": "INPUT_TOO_LONG",
                "reason": f"输入 {prompt_len} 字超过上限 {int(cap)} 字",
            })
            continue
        # 健康 / 429 / 额度耗尽检查
        has_free = _has_free_model(ag, reg)
        blk = (blocked_map or {}).get(ag) if blocked_map is not None else _check_hard_blocks(ag, force=force)
        if blk:
            if blk.get("code") == "QUOTA_EXHAUSTED" and has_free:
                # 有免费档时仍可参与（扣分，不直接淘汰）
                pass
            else:
                rejected.append({"agent": ag, "code": blk.get("code") or "BLOCKED",
                                 "reason": blk.get("reason") or "当前处于阻塞态"})
                continue

        q_info = quota_map.get(ag) or {}
        q_exhausted = bool(q_info.get("exhausted"))
        if q_exhausted and not has_free and not force:
            rejected.append({"agent": ag, "code": "QUOTA_EXHAUSTED", "reason": "本地额度窗口已用尽且无免费档"})
            continue

        # 1) 质量分（贝叶斯平滑 7 天成功率 + 任务亲和温和加权）
        st = session_stats.get(ag) or {}
        tot = int(st.get("total") or 0)
        ok_n = int(st.get("ok") or 0)
        # 先验均值 0.85，等效样本量 4（防止 1/1 偶然成功虚高，也让新接入执行体有合理起步分）
        bayes_rate = (ok_n + 4.0 * 0.85) / (tot + 4.0)
        aff = _TASK_AFFINITY.get(inferred_type, {}).get(ag, 85.0) / 100.0
        # 样本越多越信真实成功率，样本少时温和参考任务亲和度
        w_hist = min(0.85, tot / (tot + 8.0)) if tot > 0 else 0.0
        qsig = q_signals.get(ag) or {}
        q_delta = float(qsig.get("delta") or 0.0)
        quality_val = max(
            0.0,
            min(100.0, (w_hist * bayes_rate + (1.0 - w_hist) * (0.65 * bayes_rate + 0.35 * aff)) * 100.0 + q_delta),
        )

        # 2) 速度与并发余量分
        p50 = st.get("p50_seconds")
        if isinstance(p50, (int, float)) and p50 > 0:
            latency_val = 100.0 / (1.0 + (float(p50) / 45.0))
        else:
            latency_val = 62.0 if _is_lock_free(ag, reg) else 55.0
        lock_free = _is_lock_free(ag, reg)
        is_busy = bool(busy_map.get(ag)) if busy_map is not None else _is_busy(ag)
        concurrency_adj = (12.0 if lock_free else 0.0) + (-18.0 if is_busy else 8.0)
        speed_val = max(0.0, min(100.0, latency_val * 0.78 + 22.0 * 0.5 + concurrency_adj))

        # 3) 额度与成本智能分
        rem_pct = q_info.get("remaining_pct")
        expiring_soon = bool(q_info.get("expiring_soon"))
        free_ratio = float(st.get("free_ratio") or 0.0)
        if has_free:
            quota_val = 86.0
            if q_exhausted:
                quota_val = 66.0  # 付费耗尽但仍有免费档
        elif isinstance(rem_pct, (int, float)):
            quota_val = max(10.0, min(100.0, float(rem_pct)))
        else:
            quota_val = min(92.0, 62.0 + free_ratio * 30.0)
        if expiring_soon and not q_exhausted:
            # 4 小时内即将重置的剩余额度，在省额度与均衡模式下显著加权，减少浪费
            quota_val = min(100.0, quota_val + (20.0 if strat == "save_quota" else 10.0))
        if blk and blk.get("code") == "QUOTA_EXHAUSTED" and has_free:
            quota_val = min(quota_val, 58.0)

        # 4) 健康与就绪分
        health_val = 100.0
        if blk and blk.get("code") == "QUOTA_EXHAUSTED":
            health_val -= 30.0
        if is_busy:
            health_val -= 25.0
        if not lock_free:
            health_val -= 6.0  # 桌面 GUI 略高摩擦
        try:
            import agent_versions as _av
            comp = _av.compat_for(ag)
            if comp.get("state") not in (None, "tested", "missing", ""):
                health_val -= 8.0
        except Exception:
            pass
        health_val = max(0.0, min(100.0, health_val))

        total_score = round(
            weights["quality"] * quality_val
            + weights["speed"] * speed_val
            + weights["quota"] * quota_val
            + weights["health"] * health_val,
            2,
        )

        reasons: list[str] = []
        if tot > 0:
            reasons.append(f"近7天成功率 {int(round((ok_n / tot) * 100))}%({tot}单)")
        if p50 is not None:
            reasons.append(f"P50 {p50:.0f}s")
        if lock_free:
            reasons.append("免桌面锁可并发")
        if has_free:
            reasons.append("含免费档")
        elif isinstance(rem_pct, (int, float)):
            reasons.append(f"剩余额度 {rem_pct:.0f}%")
        if expiring_soon:
            reasons.append("额度4h内重置·优先消耗")
        if is_busy:
            reasons.append("当前忙碌")
        if inferred_type != "general" and aff >= 0.9:
            reasons.append(f"适配{inferred_type}任务")
        if q_delta >= 2.0:
            reasons.append(f"近期采纳/审查 +{q_delta:.0f}")
        elif q_delta <= -2.0:
            reasons.append(f"近期退回/落选 {q_delta:.0f}")

        ranked.append({
            "agent": ag,
            "score": total_score,
            "breakdown": {
                "quality": round(quality_val, 1),
                "speed": round(speed_val, 1),
                "quota": round(quota_val, 1),
                "health": round(health_val, 1),
            },
            "meta": {
                "busy": is_busy,
                "lock_free": lock_free,
                "has_free": has_free,
                "expiring_soon": expiring_soon,
                "samples_7d": tot,
                "p50_seconds": p50,
                "driver": str(reg.get("driver") or ""),
            },
            "reasons": reasons[:5],
        })

    # 确定性排序：总分降序 → 空闲优先 → 免锁优先 → 名称字典序
    ranked.sort(key=lambda x: (
        -x["score"],
        1 if x["meta"]["busy"] else 0,
        0 if x["meta"]["lock_free"] else 1,
        x["agent"],
    ))

    elapsed_ms = round((time.monotonic() - t0) * 1000.0, 3)
    if not ranked:
        return {
            "ok": False,
            "selected": None,
            "strategy": strat,
            "task_type": inferred_type,
            "ranked": [],
            "rejected": rejected,
            "decision_ms": elapsed_ms,
            "budget_ok": elapsed_ms <= MAX_DECIDE_MS,
            "fail_closed": True,
            "reason": "no_healthy_candidate",
        }

    top = ranked[0]
    return {
        "ok": True,
        "selected": top["agent"],
        "score": top["score"],
        "reasons": top["reasons"],
        "strategy": strat,
        "task_type": inferred_type,
        "ranked": ranked,
        "rejected": rejected,
        "decision_ms": elapsed_ms,
        "budget_ok": elapsed_ms <= MAX_DECIDE_MS,
        "fail_closed": False,
        "reason": f"smart_scheduler:{strat}:{top['agent']}({top['score']})",
    }


def pick_agent(
    text: str = "",
    *,
    strategy: str | None = None,
    task_type: str | None = None,
    exclude_agents: list[str] | set[str] | None = None,
    local_only: bool = False,
    force: bool = False,
) -> dict[str, Any]:
    """便捷入口：为自动路由场景选出最优健康执行体（fail-closed）。"""
    return rank_agents(
        text,
        strategy=strategy,
        task_type=task_type,
        exclude_agents=exclude_agents,
        local_only=local_only,
        force=force,
    )


def plan_route(
    text: str = "",
    *,
    strategy: str | None = None,
    task_type: str | None = None,
    local_only: bool = False,
) -> dict[str, Any]:
    """输出主选 + 有序备选链 + 人类可读的中文推荐/规避解释（供控制台调度预览用）。"""
    res = rank_agents(text, strategy=strategy, task_type=task_type, local_only=local_only)
    if not res.get("ok"):
        return {
            **res,
            "fallback_chain": [],
            "explanation": "当前没有满足健康、额度或长度条件的可用执行体。",
        }
    ranked = res.get("ranked") or []
    top = ranked[0]
    backups = [
        {"agent": x["agent"], "score": x["score"], "reasons": x["reasons"][:3]}
        for x in ranked[1:4]
    ]
    top_why = " · ".join(top.get("reasons") or ["综合评分最高"])
    rej_notes = [
        f"{r['agent']}({r['reason']})"
        for r in (res.get("rejected") or [])[:3]
        if r.get("code") in ("RATE_LIMITED", "QUOTA_EXHAUSTED", "LOCAL_ONLY_BLOCKED", "INPUT_TOO_LONG")
    ]
    explanation = f"首选 {top['agent']}（{top['score']} 分：{top_why}）"
    if backups:
        explanation += "；备选：" + " → ".join(b["agent"] for b in backups)
    if rej_notes:
        explanation += "；已避开：" + "、".join(rej_notes)
    return {
        **res,
        "fallback_chain": backups,
        "explanation": explanation,
    }
