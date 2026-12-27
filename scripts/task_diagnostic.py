# -*- coding: utf-8 -*-
"""beta.4 M3 (B4-02/10): 失败任务诊断摘要（本地生成、脱敏、可复制）。

只输出排障所需的最小字段：产品版本、状态/阶段、错误码/人话原因、执行体、
是否指定模型（不回显模型原值）、耗时、轮次、最近事件脱敏摘要。
绝不包含任务 prompt/reply、附件、完整日志、绝对路径、令牌/cookie/密钥。
"""
from __future__ import annotations

import os
import re
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_SKILL_FILE = ROOT / "SKILL.md"

_WIN_PATH_RE = re.compile(r"(?:[A-Za-z]:\\|\\\\)[^\s\"'<>|]+")
_POSIX_PATH_RE = re.compile(r"(?<![\w:/])/(?:[\w.@-]+/)+[\w.@-]+")
_SECRET_PATTERNS = (
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}"), "<token>"),
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"),
     "<jwt>"),
    (re.compile(r"\bBearer\s+[A-Za-z0-9._\-]+", re.I), "Bearer <token>"),
    (re.compile(r"(?i)\bauthorization\s*[:=]\s*(?:basic|bearer)?\s*\S+"),
     "Authorization=<redacted>"),
    (re.compile(r"(?i)\bcookie\s*[:=]\s*[^\r\n]+"), "cookie=<redacted>"),
    (re.compile(r"(?i)\b(api[_-]?key|access[_-]?token|refresh[_-]?token|"
                r"id[_-]?token|token|auth|cookie|session|password|passwd|secret)\b\s*"
                r"[:=]\s*[^\s,;\"']+"), r"\1=<redacted>"),
)
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def scrub_text(text, limit: int = 240) -> str:
    """去掉路径/令牌/cookie/JWT/邮箱等敏感值后截断。"""
    s = str(text or "")
    if not s:
        return ""
    for pat, repl in _SECRET_PATTERNS:
        s = pat.sub(repl, s)
    s = _WIN_PATH_RE.sub("<path>", s)
    s = _POSIX_PATH_RE.sub("<path>", s)
    s = _EMAIL_RE.sub("<email>", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s[: max(0, int(limit))]


_VERSION_CACHE = {"ts": 0.0, "value": ""}


def _version() -> str:
    now = time.time()
    if _VERSION_CACHE["value"] and now - _VERSION_CACHE["ts"] < 30.0:
        return _VERSION_CACHE["value"]
    v = ""
    try:
        t = _SKILL_FILE.read_text(encoding="utf-8", errors="replace")
        m = re.search(r"^version:\s*([0-9A-Za-z._-]+)\s*$", t, re.M)
        if m:
            v = m.group(1)
    except Exception:
        pass
    _VERSION_CACHE["ts"] = now
    _VERSION_CACHE["value"] = v
    return v


def _model_tokens(task: dict) -> list[str]:
    out = []
    def _add(v):
        s = str(v or "").strip()
        if len(s) >= 2 and s not in out:
            out.append(s)
    _add(task.get("model"))
    for run in task.get("agent_runs") or []:
        if isinstance(run, dict):
            _add(run.get("model"))
    fb = task.get("model_fallback")
    if isinstance(fb, dict):
        _add(fb.get("from"))
        _add(fb.get("to"))
    return sorted(out, key=len, reverse=True)


def _strip_models(s: str, models: list[str]) -> str:
    for m in models:
        if m:
            s = s.replace(m, "<model>")
    return s


def _agent_label(agent: str) -> str:
    try:
        import model_catalog
        lbl = (getattr(model_catalog, "AGENT_LABELS", None) or {}).get(agent)
        if lbl:
            return str(lbl)
    except Exception:
        pass
    return str(agent or "")


def _has_model(task: dict) -> bool:
    if str(task.get("model") or "").strip():
        return True
    for run in task.get("agent_runs") or []:
        if isinstance(run, dict) and str(run.get("model") or "").strip():
            return True
    return False


def diagnostic_summary(task: dict, *, now: float | None = None) -> dict:
    """从单条 task_state 记录生成脱敏诊断摘要（纯函数、离线可测）。"""
    t = task if isinstance(task, dict) else {}
    err = t.get("error") if isinstance(t.get("error"), dict) else {}
    tr = t.get("turn_result") if isinstance(t.get("turn_result"), dict) else {}
    fps = t.get("fork_pending") if isinstance(t.get("fork_pending"), dict) else {}
    now_ts = time.time() if now is None else float(now)
    created = float(t.get("created_ts") or t.get("updated_ts") or 0)
    status = str(t.get("status") or "")
    terminal = status in ("done", "failed", "cancelled", "awaiting_input", "paused")
    end = float(t.get("updated_ts") or now_ts) if terminal else now_ts
    elapsed = max(0.0, end - created) if created else 0.0
    models = _model_tokens(t)
    # 事件 detail 是用户正文/模型名的主要泄漏面（status 事件写 last_reply、
    # phase/model 事件写 agent·模型名）：只保留安全类别的短 detail，且统一脱敏。
    _safe_detail_kinds = {"accepted", "budget", "schedule", "version"}
    event_tail = []
    for ev in list(t.get("events") or [])[-5:]:
        if not isinstance(ev, dict):
            continue
        kind = str(ev.get("kind") or "")[:24]
        label = _strip_models(scrub_text(ev.get("label"), 80), models)
        detail = ""
        if kind in _safe_detail_kinds:
            detail = _strip_models(scrub_text(ev.get("detail"), 120), models)
        event_tail.append({"kind": kind, "label": label, "detail": detail})
    code = str(err.get("code") or t.get("error_code")
               or tr.get("error_code") or "").upper()
    label = _strip_models(scrub_text(err.get("label") or "", 80), models)
    hint = _strip_models(scrub_text(
        err.get("hint") or tr.get("reason")
        or t.get("needs_action_reason") or "", 240), models)
    if not label and code:
        try:
            import agent_errors
            cat, lb, h = agent_errors.CODES.get(code, ("framework", code, ""))
            label = lb
            if not hint:
                hint = scrub_text(h, 240)
        except Exception:
            pass
    model_present = _has_model(t)
    source_label = str(t.get("model_source_label") or "").strip()
    if not source_label:
        source_label = "已指定（模型原名已隐藏）" if model_present else "自动路由/未指定"
    source_label = _strip_models(scrub_text(source_label, 60), models)
    out = {
        "version": _version(),
        "task_id": str(t.get("task_id") or ""),
        "status": status,
        "phase": str(t.get("phase") or ""),
        "error_code": code,
        "error_label": scrub_text(label, 80),
        "error_hint": hint,
        "agent": _agent_label(str(t.get("active_agent") or t.get("agent") or "")),
        "model_present": model_present,
        "model_source_label": scrub_text(source_label, 60),
        "elapsed_seconds": round(elapsed, 1),
        "turns": int(t.get("turns") or 0),
        "event_tail": event_tail,
        "generated_ts": now_ts,
    }
    return out


def diagnostic_text(task: dict, *, now: float | None = None) -> str:
    """生成可复制的纯文本诊断摘要（≤1200 字，脱敏）。"""
    d = diagnostic_summary(task, now=now)
    lines = [
        "BotCabin 诊断摘要",
        "版本: %s" % (d["version"] or "unknown"),
        "任务: %s" % d["task_id"],
        "状态: %s / %s" % (d["status"] or "-", d["phase"] or "-"),
        "错误: %s%s" % (
            d["error_code"] or "无",
            (" · " + d["error_label"]) if d["error_label"] else ""),
    ]
    if d["error_hint"]:
        lines.append("原因: %s" % d["error_hint"])
    lines.append("执行体: %s" % (d["agent"] or "-"))
    lines.append("模型: %s" % d["model_source_label"])
    lines.append("耗时: %.1fs · 轮次: %d" % (d["elapsed_seconds"], d["turns"]))
    if d["event_tail"]:
        lines.append("最近事件:")
        for ev in d["event_tail"]:
            dtx = (" - " + ev["detail"]) if ev["detail"] else ""
            lines.append("  [%s] %s%s" % (ev["kind"] or "-", ev["label"], dtx))
    text = "\n".join(lines)
    return text[:1200]
