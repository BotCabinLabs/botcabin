# -*- coding: utf-8 -*-
"""local_insights.py —— beta.4 E4/B4-22 本地聚合统计与导出。

只读本机 task_state（按需快照）、checkin_log 和 client_events 汇总：
- 用法/成功率/失败 Top/耗时/模型来源/签到统计/事件计数；
- 只返回聚合计数与事件名，不含任务正文、回复、路径、令牌、模型原始 id；
- CSV 导出同样只有聚合计数，公式注入前缀做转义；不联网。
"""
from __future__ import annotations

import csv
import io
import json
import re
import time
from pathlib import Path

import client_events
import event_schema

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
TASK_STATE_FILE = DATA / "task_state.json"
CHECKIN_FILE = DATA / "checkin_log.json"
_MODEL_SOURCES = ("explicit", "auto", "auto_fallback", "unknown")


def _j(ok: bool, **kw) -> str:
    return json.dumps(dict({"ok": ok}, **kw), ensure_ascii=False)


def _load_tasks() -> dict:
    try:
        if TASK_STATE_FILE != DATA / "task_state.json":
            if not TASK_STATE_FILE.is_file():
                return {}
            obj = json.loads(TASK_STATE_FILE.read_text(
                encoding="utf-8-sig", errors="replace"))
        else:
            import task_state as ts
            if (getattr(ts, "STATE_FILE", None)
                    and Path(ts.STATE_FILE).parent == DATA):
                obj = ts.load_snapshot()
            elif TASK_STATE_FILE.is_file():
                obj = json.loads(TASK_STATE_FILE.read_text(
                    encoding="utf-8-sig", errors="replace"))
            else:
                obj = {}
    except Exception:
        return {}
    tasks = obj.get("tasks", {}) if isinstance(obj, dict) else {}
    return tasks if isinstance(tasks, dict) else {}


def _load_checkins() -> list:
    try:
        if not CHECKIN_FILE.is_file():
            return []
        obj = json.loads(CHECKIN_FILE.read_text(
            encoding="utf-8-sig", errors="replace"))
        return obj if isinstance(obj, list) else []
    except Exception:
        return []


def _num(v, default: float = 0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _fail_label(code: str) -> str:
    try:
        import agent_errors as ae
        row = (ae.CODES or {}).get(code)
        if isinstance(row, (tuple, list)) and len(row) > 1 and row[1]:
            return str(row[1])
    except Exception:
        pass
    return "未分类错误"


_FAM_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,23}$")


def _pair_key(a: str, b: str) -> str:
    return f"{a}:{b}" if (a and b) else (a or b)


def _event_details(win_start: float) -> dict:
    """只从本地事件文件聚合白名单枚举分布与首页/新建任务漏斗（纯计数）。"""
    enums = event_schema.ENUMS
    dispatch_results: dict[str, int] = {}
    route_modes: dict[str, int] = {}
    ui_errors: dict[str, int] = {}
    model_groups: dict[str, int] = {}
    model_families: dict[str, int] = {}
    task_actions: dict[str, int] = {}
    error_actions: dict[str, int] = {}
    thinking_levels: dict[str, int] = {}
    update_funnel: dict[str, int] = {}
    feedback_cats: dict[str, int] = {}
    funnel = {
        "home_views": 0,
        "dispatch_focus": 0,
        "model_picker_open": 0,
        "model_select": 0,
        "dispatch_submit": 0,
        "dispatch_created": 0,
        "dispatch_rejected": 0,
        "dispatch_failed": 0,
        "dispatch_cancelled": 0,
    }
    code_re = re.compile(r"^[A-Z][A-Z0-9_]{1,48}$")
    try:
        path = Path(client_events.EVENTS_FILE)
        if not path.is_file():
            return {}
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                row = json.loads(line)
            except Exception:
                continue
            if not isinstance(row, dict):
                continue
            if _num(row.get("ts") or 0) < win_start:
                continue
            ev = str(row.get("event") or "")
            if ev not in event_schema.EVENT_FIELDS:
                continue
            props = row.get("props") if isinstance(row.get("props"), dict) else {}
            if ev == "console_page_view":
                if str(props.get("kind") or "") == "home":
                    funnel["home_views"] += 1
            elif ev == "dispatch_focus":
                funnel["dispatch_focus"] += 1
            elif ev == "model_picker_open":
                funnel["model_picker_open"] += 1
            elif ev == "model_select":
                funnel["model_select"] += 1
                sg = str(props.get("source_group") or "")
                if sg in enums["source_group"]:
                    model_groups[sg] = model_groups.get(sg, 0) + 1
                fam = str(props.get("model_family") or "").strip().lower()
                if fam and _FAM_RE.match(fam):
                    model_families[fam] = model_families.get(fam, 0) + 1
            elif ev == "model_source_expand":
                sg = str(props.get("source_group") or "")
                if sg in enums["source_group"]:
                    model_groups[sg] = model_groups.get(sg, 0) + 1
            elif ev == "thinking_level_change":
                lv = str(props.get("level") or "")
                res = str(props.get("result") or "")
                if lv in enums["level"]:
                    k = _pair_key(lv, res if res in ("ok", "failed") else "")
                    thinking_levels[k] = thinking_levels.get(k, 0) + 1
            elif ev == "dispatch_submit":
                funnel["dispatch_submit"] += 1
                res = str(props.get("result") or "")
                if res in enums["result"]:
                    dispatch_results[res] = dispatch_results.get(res, 0) + 1
                if res == "created":
                    funnel["dispatch_created"] += 1
                elif res == "rejected":
                    funnel["dispatch_rejected"] += 1
                elif res == "failed":
                    funnel["dispatch_failed"] += 1
                elif res == "cancelled":
                    funnel["dispatch_cancelled"] += 1
                rm = str(props.get("route_mode") or "")
                if rm in enums["route_mode"]:
                    route_modes[rm] = route_modes.get(rm, 0) + 1
                fam = str(props.get("model_family") or "").strip().lower()
                if fam and _FAM_RE.match(fam):
                    model_families[fam] = model_families.get(fam, 0) + 1
            elif ev == "route_decision":
                fam = str(props.get("model_family") or "").strip().lower()
                if fam and _FAM_RE.match(fam):
                    model_families[fam] = model_families.get(fam, 0) + 1
            elif ev == "task_action":
                act = str(props.get("action") or "")
                res = str(props.get("result") or "")
                if act in enums["action"]:
                    k = _pair_key(act, res if res in ("ok", "failed", "cancelled") else "")
                    task_actions[k] = task_actions.get(k, 0) + 1
            elif ev == "ui_error":
                code = str(props.get("error_code") or "")
                if code_re.match(code):
                    ui_errors[code] = ui_errors.get(code, 0) + 1
            elif ev == "error_action_click":
                act = str(props.get("action") or "")
                res = str(props.get("result") or "")
                if act in enums["action"]:
                    k = _pair_key(act, res if res in ("ok", "failed", "cancelled") else "")
                    error_actions[k] = error_actions.get(k, 0) + 1
            elif ev == "update_check":
                ph = str(props.get("phase") or "")
                res = str(props.get("result") or "")
                if ph in enums["phase"]:
                    k = _pair_key(ph, res if res in ("ok", "failed", "cancelled") else "")
                    update_funnel[k] = update_funnel.get(k, 0) + 1
            elif ev == "feedback_submit":
                cat = str(props.get("category") or "")
                if cat in enums["category"]:
                    feedback_cats[cat] = feedback_cats.get(cat, 0) + 1
    except Exception:
        return {}
    def _arr(d: dict) -> list:
        return [{"key": k, "count": int(v)}
                for k, v in sorted(d.items(), key=lambda kv: (-kv[1], kv[0]))]
    return {
        "dispatch_funnel": funnel,
        "dispatch_results": _arr(dispatch_results),
        "route_modes": _arr(route_modes),
        "ui_errors": _arr(ui_errors),
        "model_groups": _arr(model_groups),
        "model_families": _arr(model_families),
        "task_actions": _arr(task_actions),
        "error_actions": _arr(error_actions),
        "thinking_levels": _arr(thinking_levels),
        "update_funnel": _arr(update_funnel),
        "feedback": _arr(feedback_cats),
    }


def data(days: int = 7, now: float | None = None) -> dict:
    """返回本地聚合统计（纯计数，不含正文/路径/令牌/模型原值）。"""
    try:
        dnum = int(days)
    except (TypeError, ValueError):
        dnum = 7
    dnum = max(1, min(90, dnum))
    now_ts = float(now if now is not None else time.time())
    win_start = now_ts - dnum * 86400.0

    total = done = failed = dur_n = 0
    dur_sum = 0.0
    fail_counts: dict[str, int] = {}
    agents: dict[str, int] = {}
    model_sources: dict[str, int] = {k: 0 for k in _MODEL_SOURCES}
    tasks = _load_tasks()
    for t in tasks.values():
        if not isinstance(t, dict):
            continue
        created = _num(t.get("created_ts") or t.get("updated_ts") or 0)
        if created < win_start:
            continue
        total += 1
        agent = str(t.get("agent") or "unknown").strip()[:40] or "unknown"
        agents[agent] = agents.get(agent, 0) + 1
        ms = str(t.get("model_source") or "unknown").strip()
        if ms not in _MODEL_SOURCES:
            ms = "unknown"
        model_sources[ms] = model_sources.get(ms, 0) + 1
        st = str(t.get("status") or "")
        if st == "done":
            done += 1
        elif st == "failed":
            failed += 1
        else:
            continue
        updated = _num(t.get("updated_ts") or created, created)
        dur_sum += max(0.0, updated - created)
        dur_n += 1
        if st == "failed":
            err = t.get("error") if isinstance(t.get("error"), dict) else {}
            code = str(err.get("code") or "UNKNOWN").strip()[:48] or "UNKNOWN"
            fail_counts[code] = fail_counts.get(code, 0) + 1
    finished = done + failed
    success_rate = round(done * 100.0 / finished, 1) if finished else None
    avg_wait = int(round(dur_sum / dur_n)) if dur_n else None
    failures = [
        {"code": code, "label": _fail_label(code), "count": int(n)}
        for code, n in sorted(fail_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    ]

    ck_total = ck_ok = ck_already = ck_failed = 0
    ck_by: dict[str, dict] = {}
    for e in _load_checkins():
        if not isinstance(e, dict):
            continue
        ts = _num(e.get("ts") or 0)
        if ts < win_start:
            continue
        agent = str(e.get("agent") or "unknown").strip()[:40] or "unknown"
        rec = ck_by.setdefault(agent, {
            "agent": agent, "total": 0, "ok": 0, "already": 0, "failed": 0})
        ck_total += 1
        rec["total"] += 1
        is_ok = bool(e.get("ok"))
        is_already = bool(e.get("already"))
        if is_ok:
            ck_ok += 1
            rec["ok"] += 1
        else:
            ck_failed += 1
            rec["failed"] += 1
        if is_already:
            ck_already += 1
            rec["already"] += 1

    event_counts: dict[str, int] = {}
    try:
        es = json.loads(client_events.summary(days=dnum, now=now_ts))
        if isinstance(es, dict) and es.get("ok"):
            raw = es.get("counts")
            if isinstance(raw, dict):
                event_counts = {str(k): int(v) for k, v in raw.items()
                                if str(k) and isinstance(v, (int, float))}
    except Exception:
        event_counts = {}

    return {
        "days": dnum,
        "generated_ts": now_ts,
        "privacy": "aggregated_only",
        "tasks": {
            "total": total, "done": done, "failed": failed,
            "finished": finished, "success_rate": success_rate,
            "avg_wait_s": avg_wait, "failures": failures,
        },
        "agents": [
            {"agent": k, "count": int(v)}
            for k, v in sorted(agents.items(), key=lambda kv: (-kv[1], kv[0]))
        ],
        "model_sources": [
            {"key": k, "count": int(model_sources.get(k, 0))}
            for k in _MODEL_SOURCES if model_sources.get(k)
        ],
        "checkins": {
            "total": ck_total, "ok": ck_ok, "already": ck_already,
            "failed": ck_failed,
            "by_agent": sorted(ck_by.values(), key=lambda r: r["agent"]),
        },
        "events": [
            {"key": k, "count": int(v)}
            for k, v in sorted(event_counts.items(),
                               key=lambda kv: (-kv[1], kv[0]))
        ],
        "event_details": _event_details(win_start),
    }


def build(days: int = 7, now: float | None = None) -> str:
    try:
        return _j(True, **data(days=days, now=now))
    except Exception as e:
        return _j(False, message=str(e)[:160])


def _cell(v) -> str:
    s = "" if v is None else str(v)
    # CSV 公式注入：= + - @ 以及以制表/回车/前导空白绕过的情况都加单引号前缀
    stripped = s.lstrip(" \t\r\n")
    if s[:1] in ("=", "+", "-", "@", "\t", "\r", "\n") or stripped[:1] in ("=", "+", "-", "@"):
        return "'" + s
    return s


def export_csv(days: int = 7, now: float | None = None) -> str:
    """聚合计数 CSV（无原始 payload/正文/路径/模型原值）。"""
    d = data(days=days, now=now)
    t = d["tasks"]
    rows: list[tuple] = [
        ("section", "key", "value"),
        ("summary", "window_days", d["days"]),
        ("summary", "tasks_total", t["total"]),
        ("summary", "tasks_done", t["done"]),
        ("summary", "tasks_failed", t["failed"]),
        ("summary", "success_rate_pct", t["success_rate"] if t["success_rate"] is not None else ""),
        ("summary", "avg_wait_seconds", t["avg_wait_s"] if t["avg_wait_s"] is not None else ""),
        ("summary", "checkin_total", d["checkins"]["total"]),
        ("summary", "checkin_ok", d["checkins"]["ok"]),
        ("summary", "checkin_already", d["checkins"]["already"]),
        ("summary", "checkin_failed", d["checkins"]["failed"]),
    ]
    for f in t["failures"]:
        rows.append(("failure", f["code"], f["count"]))
    for m in d["model_sources"]:
        rows.append(("model_source", m["key"], m["count"]))
    for a in d["agents"]:
        rows.append(("agent", a["agent"], a["count"]))
    for c in d["checkins"]["by_agent"]:
        rows.append(("checkin_agent", c["agent"], c["total"]))
    for e in d["events"]:
        rows.append(("event", e["key"], e["count"]))
    details = d.get("event_details") or {}
    funnel = details.get("dispatch_funnel") or {}
    for fk in ("home_views", "dispatch_focus", "model_picker_open",
               "model_select", "dispatch_submit", "dispatch_created",
               "dispatch_rejected", "dispatch_failed", "dispatch_cancelled"):
        if fk in funnel:
            rows.append(("dispatch_funnel", fk, int(funnel[fk] or 0)))
    for key, section in (("dispatch_results", "dispatch_result"),
                         ("route_modes", "route_mode"),
                         ("ui_errors", "ui_error"),
                         ("model_groups", "model_group"),
                         ("model_families", "model_family"),
                         ("task_actions", "task_action"),
                         ("error_actions", "error_action"),
                         ("thinking_levels", "thinking_level"),
                         ("update_funnel", "update_funnel"),
                         ("feedback", "feedback")):
        for item in details.get(key) or []:
            rows.append((section, item["key"], item["count"]))
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    for row in rows:
        w.writerow([_cell(x) for x in row])
    return buf.getvalue()
