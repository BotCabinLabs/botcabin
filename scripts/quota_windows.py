# -*- coding: utf-8 -*-
"""quota_windows.py —— 统一额度窗口数据源 v2(2026-12-04, 原生优先)。

设计原则(**不依赖安装 magpie**, 机制已融合进本项目):
  1) 原生通道(始终可用):
     - trae: CDP 读标题栏积分读数(trae_driver._CREDITS_JS 同源);
     - workbuddy/codebuddy/qoder/doubao: 暂无原生额度 API(roadmap M-2),
       只出签到/会话信息;
  2) 可选加速层: 本机若装了 magpie(~/.config/magpie/), 读取其已标准化的
     额度快照/按日流水/签到状态 —— 数据更全(多账号/多窗口), 但**缺席时
     全部优雅降级**, 主功能不受影响。每个账号带 source 字段标明来源。

统一窗口 schema(对齐 magpie, 原生层同样输出该 schema):
  {name, display: "6705.7 / 7200", used_pct, amount, limit, unit,
   resetsAt, runsOut, aside}

签到状态机(对齐 magpie plugin-checkin 语义, 原生映射):
  done=已签 | claimed=本次新签 | inactive=无活动资格 | failed=失败
"""
from __future__ import annotations

import json
import time
from pathlib import Path

HOME = Path.home()
MAGPIE_DIR = HOME / ".config" / "magpie"


def magpie_present() -> bool:
    """magpie 是否在本机(可选加速层开关, 绝不是必需依赖)。"""
    return (MAGPIE_DIR / "quotas.json").exists()


def _read_json(p: Path, fallback):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return fallback


def _window_norm(w: dict) -> dict:
    """magpie 窗口 → 我们的展示 schema(字段保持同名便于前端直用)。

    v2.11(2026-12-05 语义修正): display 是**已用/上限**(非余额), 补
    remaining(剩余)与 exhausted(耗尽) —— 此前 "7300/7300" 满格进度条实为
    额度耗尽, 前端极易读成余额满格。"""
    def _num(v):
        try:
            return float(v) if v is not None else None
        except (TypeError, ValueError):
            return None
    amount, limit = _num(w.get("amount")), _num(w.get("limit"))
    used_pct = round(float(w.get("used") or 0), 1)
    remaining = None
    if amount is not None and limit is not None:
        remaining = round(limit - amount, 2)
    out = {
        "name": w.get("name") or "Credits",
        "display": w.get("display")
        or f"{amount if amount is not None else 0:g} / {limit if limit is not None else 0:g}",
        "amount": amount,
        "limit": limit,
        "unit": w.get("unit") or "credits",
        "used_pct": used_pct,
        "remaining": remaining,
        "exhausted": bool(used_pct >= 100
                          or (remaining is not None and remaining <= 0)),
        "aside": bool(w.get("aside")),
    }
    for k in ("resetsAt", "runsOutAt"):
        if w.get(k):
            out[k] = w[k]
    if w.get("runsOut") is not None:
        out["runs_out_pct"] = round(float(w["runsOut"]), 1)
    return out


# ---------------- 原生通道(不依赖 magpie) ----------------

def _trae_native() -> dict | None:
    """Trae 原生额度: 主进程 IPC 只读积分状态(与签到同源, v2.11)。
    旧实现读顶栏积分芯片 —— 新版 Trae 已将其隐藏(aria-label 为空), 恒读不到。
    Trae 未运行/IPC 不可用 → None(调用方优雅降级)。"""
    try:
        import trae_driver as td
        if not (td.trae_running() and td.cdp_alive()):
            return None
        st = td.credits_status() or {}
        credits = st.get("credits")
        if credits is None:
            return None
        return {
            "id": "trae/native", "provider": "trae", "name": "Trae 积分",
            "plan": "Free", "user": "", "read_at":
                time.strftime("%Y-%m-%dT%H:%M:%S"),
            "windows": [{"name": "积分余额(credits)",
                         "display": f"剩余 {credits:g}",
                         "amount": credits, "limit": None,
                         "unit": "credits", "used_pct": None,
                         "remaining": credits,
                         "exhausted": credits <= 0,
                         "aside": False,
                         "note": "原生 IPC 读数为余额, 无上限字段"}],
            "checked_in": st.get("checked_in"),
        }
    except Exception:
        return None


_NATIVES = {"trae": _trae_native}

# 原生无额度 API 的执行体(2026-12-04 用户定则: Qoder 本身无额度, 基础
# 功能正常即可, 不做额度 API —— M-2a 已从 roadmap 撤销; WB 原生额度
# M-2b 保留)。这些执行体不出额度卡, 只出签到/会话信息。
_NATIVE_TODO = ("codebuddy", "doubao")


def quota_windows() -> dict:
    """统一额度窗口 + 按日消耗 + 签到状态(原生优先, magpie 文件可选加速)。"""
    accounts = []
    sources_seen = []

    # 1) 原生通道
    for agent, fn in _NATIVES.items():
        acc = fn()
        if acc:
            acc["source"] = "native"
            accounts.append(acc)
            sources_seen.append("native")

    # 2) 可选加速层: magpie 数据文件(缺席则跳过, 不报错)
    if magpie_present():
        quotas = _read_json(MAGPIE_DIR / "quotas.json", {}) or {}
        daily = _read_json(MAGPIE_DIR / "credits-daily.json", {}) or {}
        for key, rec in quotas.items():
            q = rec.get("quota") or {}
            provider = q.get("provider") or key.split("/")[0]
            wins = [_window_norm(w) for w in (q.get("windows") or [])]
            acc = {
                "id": key,
                "provider": provider,
                "name": q.get("name") or key,
                "plan": q.get("plan") or "",
                "user": q.get("user") or "",
                "read_at": rec.get("at") or q.get("readAt") or "",
                "windows": wins,
                "source": "magpie_files",
            }
            # 按日消耗(credits-daily.json key 是 provider|user|window 三段
            # 式, quotas.json 是 provider/user —— 按前缀对齐)
            d = None
            prefix = f"{acc['provider']}|{acc['user']}|"
            for dk, dv in daily.items():
                if dk.startswith(prefix):
                    d = dv
                    break
            if isinstance(d, dict):
                days = d.get("days") or {}
                acc["daily"] = {"since": d.get("since"),
                                "last": d.get("last") or {},
                                "days": dict(sorted(days.items())[-14:])}
            # 原生与 magpie 同 provider 时不重复出卡(magpie 数据更全, 让位)
            if not any(a["provider"] == provider and a["source"] == "native"
                       for a in accounts):
                accounts.append(acc)
        sources_seen.append("magpie_files")

    # 3) 原生签到状态(读桥内 checkin_log, 永远可用)
    checkins = _native_checkins()

    # 4) magpie 签到记录作为补充(仅当 magpie 存在且桥内无该 provider 记录)
    if magpie_present():
        mc = _read_json(MAGPIE_DIR / "plugin-checkin.json", {}) or {}
        seen = {c["provider"] for c in checkins}
        for key, rec in mc.items():
            provider = key.split("|")[0]
            if provider in seen:
                continue
            checkins.append({
                "provider": provider,
                "day": rec.get("day") or "",
                "outcome": rec.get("outcome") or "",
                "credit": rec.get("credit"),
                "streak": rec.get("streak"),
                "msg": rec.get("msg") or "",
                "at": rec.get("at") or "",
                "source": "magpie_files",
            })

    return {"ok": True, "accounts": accounts, "checkins": checkins,
            "native_only": not magpie_present(),
            "sources": sources_seen, "scanned_at": int(time.time())}


DATA_DIR = Path(__file__).resolve().parent.parent / "data"


def _native_checkins() -> list[dict]:
    """桥内 checkin_log.json → 统一 outcome 状态机(纯原生, 零外部依赖)。
    实际结构: list[entry], entry={agent, ts, ok, already, via, detail}。
    outcome 映射(对齐 magpie 语义):
      ok+already → done | ok → claimed | 无资格/inactive → inactive | 其他 → failed
    """
    data_dir = DATA_DIR
    f = data_dir / "checkin_log.json"
    try:
        entries = json.loads(f.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return []
    if not isinstance(entries, list):
        return []
    # 每个 agent 取最新一条(按 ts)
    latest: dict[str, dict] = {}
    for e in entries:
        if isinstance(e, dict) and e.get("agent"):
            a = e["agent"]
            if a not in latest or (e.get("ts") or 0) > (latest[a].get("ts") or 0):
                latest[a] = e
    today = time.strftime("%Y-%m-%d")
    out = []
    for agent, e in latest.items():
        # ts → day(本地时区)
        ts = e.get("ts")
        day = time.strftime("%Y-%m-%d",
                            time.localtime(ts)) if isinstance(ts, (int, float)) else ""
        det = e.get("detail") if isinstance(e.get("detail"), dict) else {}
        rec = {**e, **{k: v for k, v in det.items() if v is not None}}
        out.append({
            "provider": agent,
            "day": day,
            "outcome": _map_outcome(rec, day == today),
            "credit": rec.get("reward") or rec.get("credit"),
            "streak": rec.get("streak"),
            "msg": str(rec.get("err") or rec.get("note") or "")[:80],
            "at": ts or "",
            "via": e.get("via") or "",
            "source": "native",
        })
    return out


def _map_outcome(rec: dict, is_today: bool) -> str:
    """桥内签到记录 → done|claimed|inactive|failed(统一语义)。"""
    if rec.get("ok"):
        return "done" if rec.get("already") else "claimed"
    err = str(rec.get("err") or "").lower()
    if "inactive" in err or "no_plan" in err or "无资格" in err:
        return "inactive"
    if not is_today and rec.get("day"):
        return "stale"  # 非今日记录, 供前端区分
    return "failed"


def usage_by_agent(days: int = 7) -> dict:
    """usage.jsonl 按 agent 聚合近 N 天(magpie 逐请求流水)。"""
    f = MAGPIE_DIR / "usage.jsonl"
    if not f.exists():
        return {"ok": False, "message": "no usage.jsonl"}
    cutoff = time.time() - days * 86400
    agg: dict[str, dict] = {}
    size = f.stat().st_size
    # 大文件只读尾部(最近 2MB 覆盖数天流水)
    with open(f, encoding="utf-8", errors="replace") as fh:
        if size > 2 * 1024 * 1024:
            fh.seek(size - 2 * 1024 * 1024)
            fh.readline()  # 丢掉半行
        for line in fh:
            try:
                j = json.loads(line)
            except Exception:
                continue
            t = j.get("t") or ""
            # ISO → epoch(v2.11: 尊重时区偏移, 见 agent_sessions._iso_epoch)
            try:
                from agent_sessions import _iso_epoch
                ts = _iso_epoch(t)
            except Exception:
                ts = None
            if ts is None:
                continue
            if ts < cutoff:
                continue
            a = agg.setdefault(j.get("agent") or "?", {
                "calls": 0, "in": 0, "out": 0, "cache_read": 0,
                "reasoning": 0, "ms": 0})
            a["calls"] += 1
            a["in"] += int(j.get("in") or 0)
            a["out"] += int(j.get("out") or 0)
            a["cache_read"] += int(j.get("cache_read") or 0)
            a["reasoning"] += int(j.get("reasoning") or 0)
            a["ms"] += int(j.get("ms") or 0)
    for a in agg.values():
        a["avg_ms"] = int(a["ms"] / a["calls"]) if a["calls"] else 0
        del a["ms"]
    return {"ok": True, "days": days, "agents": agg}


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    r = quota_windows()
    for acc in r["accounts"]:
        print(f"== {acc['provider']} {acc['user']} ({acc['plan']})")
        for w in acc["windows"]:
            print(f"   {w['name']}: {w['display']} ({w['used_pct']}%)"
                  f"{' [展示位]' if w['aside'] else ''}")
        if acc.get("daily"):
            print(f"   日均流水: {list(acc['daily']['days'].items())[-3:]}")
    for c in r["checkins"]:
        print(f"签到 {c['provider']}: {c['outcome']} day={c['day']}"
              f" credit={c['credit']} streak={c['streak']}")
