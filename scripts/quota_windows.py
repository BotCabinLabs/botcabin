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
import threading
import time
from datetime import datetime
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

# ---------------- QwenWork 原生额度（beta.4 E7 小切片） ----------------
# 现场回归结论(2026-12-24)：
#   · 剩余积分**必须 GUI 在运行**才能读（账户页要真实点击导航），关窗查不了；
#     运行能力（窗口/CDP 存活）不需要生成，可随时只读核实。
#   · 任务会话页打开时旧读取会失败（点不到头像入口）；生成中绝不能点界面。
#   · 因此：busy 门禁（CDP 判生成中→跳过）+ 成功 TTL 缓存 + 失败负缓存 +
#     过期缓存降级(stale=True)，让 /api/quota-windows 一次给出「数值+新鲜度」。
_QW_TTL_OK = 600.0        # 成功读数缓存 10 分钟
_QW_TTL_ERR = 120.0       # 失败负缓存 2 分钟，避免巡检反复点界面
_qw_cache: dict = {"at": 0.0, "acc": None, "err": "", "err_at": 0.0}
_qw_lock = threading.RLock()
# E7/C 异步单飞刷新：HTTP 调用线程（quota_windows/_qwenwork_native）绝不同步点 GUI。
# _qw_refresh_state["current"] 保存当前 epoch 的刷新票据 {"done": Event, "epoch": int}，
# 同一 epoch 内并发请求共享同一票据 → 单飞只触发一次 GUI 读取。
# _qwenwork_cache_reset 递增 epoch 并清票据；旧 epoch 的后台线程收尾时凭 epoch 校验
# 丢弃结果（不污染重置后的新缓存），且总会 set 自己的 done 事件唤醒等待者。
_qw_refresh_state: dict = {"epoch": 0, "current": None}


def _load_qw_driver():
    import qwenwork_gui_driver as qd
    return qd


def _qwenwork_cache_reset() -> None:
    with _qw_lock:
        _qw_cache.update(at=0.0, acc=None, err="", err_at=0.0)
        _qw_refresh_state["epoch"] += 1
        _qw_refresh_state["current"] = None


def _qwenwork_wait_idle(timeout: float = 5.0) -> bool:
    """等待当前 epoch 在飞的后台刷新结束（测试收尾/手动诊断用，有超时上限）。"""
    deadline = time.monotonic() + max(0.0, float(timeout))
    while True:
        with _qw_lock:
            t = _qw_refresh_state.get("current")
        if t is None or t["done"].is_set():
            return True
        rem = deadline - time.monotonic()
        if rem <= 0:
            return False
        t["done"].wait(timeout=min(rem, 0.2))


def _qw_stale_result(now: float, err: str, refreshing: bool = False):
    """返回上一次成功读数并标注 stale/last_error（不改负缓存时间，避免滑动过期）。"""
    if _qw_cache["acc"]:
        acc = dict(_qw_cache["acc"])
        acc["stale"] = True
        acc["freshness"] = "stale"
        acc["cache_age_s"] = round(now - _qw_cache["at"], 1)
        acc["last_error"] = err
        acc["refreshing"] = bool(refreshing)
        return acc
    return None


def _qw_fail_cached(now: float, err: str):
    _qw_cache["err"] = err
    _qw_cache["err_at"] = now
    return _qw_stale_result(now, err)


def _qw_placeholder_locked() -> dict:
    """缓存缺失且后台刷新进行中：返回带 refreshing=True 标记的轻量占位（无伪造数值）。"""
    return {
        "id": "qwenwork/gui", "provider": "qwenwork", "name": "QwenWork 积分",
        "plan": "", "user": "", "read_at": "",
        "windows": [],
        "source": "qwenwork_gui", "stale": True, "refreshing": True,
        "freshness": "unknown",
        "cache_age_s": None, "last_error": _qw_cache.get("err") or "",
    }


def _qw_commit_fail_locked(ticket: dict, now: float, err: str) -> dict | None:
    with _qw_lock:
        if ticket["epoch"] == _qw_refresh_state["epoch"]:
            _qw_cache["err"] = err
            _qw_cache["err_at"] = now
        if _qw_cache["acc"]:
            return _qw_stale_result(now, err, refreshing=False)
        return None


def _qwenwork_do_refresh(ticket: dict) -> dict | None:
    """执行一次真实 GUI 额度刷新（只在后台 daemon 线程或显式 refresh_now 中运行）。

    完整保留原有门禁与缓存策略：
      - window_alive 检查 + 跨进程桌面锁非阻塞占用（desk_busy）；
      - 驱动 @_gui 锁内做 CDP busy fail-closed 探测（CDP 不可用/异常一律按忙跳过，绝不回退
        剪贴板 _running()），空闲才调用 qd.quota()（其自身亦带 @_gui，RLock 可重入）；
      - 成功 TTL 10min、失败负缓存 2min、过期旧值 stale/last_error/cache_age_s。
    """
    try:
        qd = _load_qw_driver()
    except Exception as e:
        return _qw_commit_fail_locked(ticket, time.time(),
                                      "driver_import_failed: %s" % str(e)[:80])
    try:
        if not qd.window_alive():
            return _qw_commit_fail_locked(ticket, time.time(), "gui_not_running")
    except Exception as e:
        return _qw_commit_fail_locked(
            ticket, time.time(), "window_probe_failed: %s" % str(e)[:80])
    # G4 P1: 必须拿跨进程桌面锁（不只是进程内 RLock），否则另一进程任务占桌时
    # 后台刷新会置前/点击 QwenWork，抢焦点或与任务串台。非阻塞拿不到即跳过。
    _desk = None
    _desk_held = False
    try:
        import desk_lock as _dl
        if not _dl.acquire("qwenwork-quota", timeout=0):
            return _qw_commit_fail_locked(ticket, time.time(), "desk_busy")
        _desk = _dl
        _desk_held = True
    except Exception:
        _desk = None
        _desk_held = False
    try:
        def _probe_and_quota():
            # busy 门禁采用 CDP 只读探测；探测不可用/失败按“忙/未知”处理（fail-closed）。
            try:
                if not qd.cdp_available():
                    return ("skip", "busy_unknown_cdp_unavailable")
                txt = qd._cdp_read_chat() or ""
                transient = getattr(qd, "_TRANSIENT", ()) or ()
                if any(x in str(txt) for x in transient):
                    return ("skip", "generating_busy")
            except Exception as e:
                return ("skip", "busy_probe_failed: %s" % str(e)[:80])
            try:
                return ("quota", qd.quota())
            except Exception as e:
                return ("quota", {"ok": False, "error": str(e)[:120]})

        # 真实驱动的 _gui 装饰器保证与发送/采集共用 _gui_lock 串行；假驱动未提供时直接执行
        # （假驱动的 quota() 若已带装饰器同样生效）。
        gui_deco = getattr(qd, "_gui", None)
        runner = gui_deco(_probe_and_quota) if callable(gui_deco) else _probe_and_quota
        try:
            kind, payload = runner()
        except Exception as e:
            kind, payload = "skip", "busy_probe_failed: %s" % str(e)[:80]
        if kind == "skip":
            return _qw_commit_fail_locked(ticket, time.time(), str(payload))
        d = payload
        if not isinstance(d, dict) or not d.get("ok"):
            reason = (d or {}).get("error") if isinstance(d, dict) else "bad_shape"
            return _qw_commit_fail_locked(
                ticket, time.time(), "gui_read_failed: %s" % str(reason)[:100])
        credits = d.get("credits")
        if (not isinstance(credits, (int, float))
                or isinstance(credits, bool)):
            # 页面打开但积分没解析出来 → 不能当新鲜成功缓存 10 分钟
            return _qw_commit_fail_locked(
                ticket, time.time(), "gui_read_failed: credits_unparsed")
        now_done = time.time()
        acc = {
            "id": "qwenwork/gui", "provider": "qwenwork", "name": "QwenWork 积分",
            "plan": str(d.get("plan") or ""), "user": "",
            "read_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "windows": [{
                "name": "积分余额(credits)",
                "display": ("剩余 %g" % credits),
                "amount": credits, "limit": None, "unit": "credits",
                "used_pct": None,
                "remaining": credits,
                "exhausted": bool(credits <= 0),
                "aside": False,
                "note": "GUI 实读；生成中自动跳过，成功读数缓存 10 分钟",
            }],
            "source": "qwenwork_gui", "stale": False, "cache_age_s": 0.0,
            "freshness": "fresh", "refreshing": False,
        }
        with _qw_lock:
            if ticket["epoch"] == _qw_refresh_state["epoch"]:
                _qw_cache.update(at=now_done, acc=acc, err="", err_at=0.0)
            else:
                # 刷新期间缓存被显式重置：不回写旧 epoch 结果
                return None
        return dict(acc)
    finally:
        if _desk_held and _desk is not None:
            try:
                _desk.release()
            except Exception:
                pass


def _qw_refresh_thread_main(ticket: dict) -> None:
    try:
        _qwenwork_do_refresh(ticket)
    except Exception as e:
        with _qw_lock:
            if ticket["epoch"] == _qw_refresh_state["epoch"]:
                _qw_cache["err"] = "refresh_thread_error: %s" % str(e)[:80]
                _qw_cache["err_at"] = time.time()
    finally:
        ticket["done"].set()


def _qwenwork_native() -> dict | None:
    """QwenWork 剩余积分（非阻塞读取缓存 + 后台 daemon 单飞刷新）。

    - 未过期缓存：直接返回（stale=False，行为同原同步缓存命中）；
    - 失败负缓存 2min 内：不再触发刷新，有旧成功值返回 stale，无旧值返回 None；
    - 缓存缺失或过期：立即返回旧值（stale=True, refreshing=True）或带 refreshing=True
      的占位（windows=[]，不伪造读数），后台 daemon 线程单飞执行 GUI 实读。
    调用线程绝不执行 qd.quota()/GUI 点击。需同步等待一次刷新请用 refresh_now()。
    """
    ticket = None
    with _qw_lock:
        now = time.time()
        if _qw_cache["acc"] and now - _qw_cache["at"] < _QW_TTL_OK:
            acc = dict(_qw_cache["acc"])
            acc["stale"] = False
            acc["cache_age_s"] = round(now - _qw_cache["at"], 1)
            acc["refreshing"] = False
            return acc
        if _qw_cache["err"] and now - _qw_cache["err_at"] < _QW_TTL_ERR:
            # 负缓存期内不再点 GUI（有旧成功值则降级为 stale 返回）
            return _qw_stale_result(now, _qw_cache["err"], refreshing=False)
        cur = _qw_refresh_state.get("current")
        if not (cur is not None and not cur["done"].is_set()
                and cur.get("epoch") == _qw_refresh_state["epoch"]):
            ticket = {"done": threading.Event(), "epoch": _qw_refresh_state["epoch"]}
            _qw_refresh_state["current"] = ticket
        ret = (_qw_stale_result(now, _qw_cache["err"], refreshing=True)
               if _qw_cache["acc"] else _qw_placeholder_locked())
    if ticket is not None:
        try:
            threading.Thread(target=_qw_refresh_thread_main, args=(ticket,),
                             daemon=True, name="qw-quota-refresh").start()
        except Exception:
            ticket["done"].set()
    return ret


def refresh_now(timeout: float = 15.0) -> dict | None:
    """强制/等待一次 QwenWork 额度刷新并同步返回结果（测试/手动触发用）。

    - 当前 epoch 已有在飞刷新：单飞等待该次刷新完成（不重复触发第二次 GUI 读取）；
    - 无在飞刷新：在调用线程立即执行一次刷新（绕过 TTL/负缓存以支持手动强制刷新），
      但仍完整执行窗口/桌面锁/@_gui/CDP busy fail-closed 门禁与 TTL/负缓存写入。
    返回最新缓存读数（成功 stale=False），失败时返回 stale 旧值（无旧值则 None）。
    """
    try:
        tmo = max(0.0, float(timeout))
    except (TypeError, ValueError):
        tmo = 15.0
    run_here = False
    with _qw_lock:
        cur = _qw_refresh_state.get("current")
        if (cur is not None and not cur["done"].is_set()
                and cur.get("epoch") == _qw_refresh_state["epoch"]):
            ticket = cur
        else:
            ticket = {"done": threading.Event(), "epoch": _qw_refresh_state["epoch"]}
            _qw_refresh_state["current"] = ticket
            run_here = True
    if run_here:
        try:
            return _qwenwork_do_refresh(ticket)
        finally:
            ticket["done"].set()
    ticket["done"].wait(timeout=tmo)
    with _qw_lock:
        now = time.time()
        refreshing = not ticket["done"].is_set()
        if _qw_cache["acc"]:
            if now - _qw_cache["at"] < _QW_TTL_OK and not refreshing:
                acc = dict(_qw_cache["acc"])
                acc["stale"] = False
                acc["cache_age_s"] = round(now - _qw_cache["at"], 1)
                acc["refreshing"] = False
                return acc
            return _qw_stale_result(now, _qw_cache["err"], refreshing=refreshing)
        return None


_NATIVES["qwenwork"] = _qwenwork_native

# 原生无额度 API 的执行体(2026-12-04 用户定则: Qoder 本身无额度, 基础
# 功能正常即可, 不做额度 API —— M-2a 已从 roadmap 撤销; WB 原生额度
# M-2b 保留)。这些执行体不出额度卡, 只出签到/会话信息。
_NATIVE_TODO = ("codebuddy", "doubao")


_QUOTA_STALE_S = 6 * 3600.0


def _quota_age_since(read_at, now: float | None = None) -> float | None:
    """ISO/本地时间字符串 → 距 now 的秒数；解析失败返回 None（新鲜度未知）。"""
    try:
        s = str(read_at or "").strip()
        if not s:
            return None
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        return max(0.0, float(now if now is not None else time.time())
                   - dt.timestamp())
    except Exception:
        return None


def _annotate_freshness(acc: dict, now: float | None = None) -> dict:
    """给配额卡补 cache_age_s/stale/freshness；不覆盖原生通道已给的新鲜度，但始终补 freshness。"""
    if "stale" not in acc or "cache_age_s" not in acc:
        age = _quota_age_since(acc.get("read_at"), now)
        acc["cache_age_s"] = round(age, 1) if age is not None else None
        acc["stale"] = True if age is None else age > _QUOTA_STALE_S
    age = acc.get("cache_age_s")
    acc["freshness"] = ("fresh" if not acc.get("stale") else
                        ("stale" if age is not None else "unknown"))
    return acc


def quota_windows() -> dict:
    """统一额度窗口 + 按日消耗 + 签到状态(原生优先, magpie 文件可选加速)。

    每个账户带 read_at/cache_age_s/stale/freshness：不把旧快照当实时值。
    """
    now_ts = time.time()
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
            _annotate_freshness(acc, now_ts)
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

    # 2.5) 统一补充新鲜度（原生通道未自带时）
    for a in accounts:
        _annotate_freshness(a, now_ts)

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
            "sources": sources_seen, "stale_after_s": _QUOTA_STALE_S,
            "scanned_at": int(time.time())}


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
            "msg": str(rec.get("error") or rec.get("err")
                       or rec.get("note") or "")[:80],
            "at": ts or "",
            "via": e.get("via") or "",
            "source": "native",
        })
    return out


def _map_outcome(rec: dict, is_today: bool) -> str:
    """桥内签到记录 → done|claimed|inactive|failed|stale(统一语义)。"""
    if rec.get("ok"):
        return "done" if rec.get("already") else "claimed"
    err = str(rec.get("error") or rec.get("err") or "").lower()
    if "inactive" in err or "no_plan" in err or "无资格" in err:
        return "inactive"
    if not is_today:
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
